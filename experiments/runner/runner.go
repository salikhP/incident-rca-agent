// Package runner проводит эксперименты по контракту Testbed v0:
// reset -> ready -> collector -> warmup -> сбой -> снятие -> recovery -> ground truth.
package runner

import (
	"context"
	"encoding/json"
	"fmt"
	"io"
	"os"
	"path/filepath"
	"time"

	"github.com/salikhP/incident-rca-agent/experiments/scenario"
)

type Runner struct {
	Cfg   *Config
	Stand *Stand
	Log   io.Writer
	// Scale сжимает время (только для тестов): 1.0 = настоящие секунды.
	Scale float64
	// SkipReset: не сбрасывать стенд (демо на уже поднятом стенде).
	SkipReset bool
	// Label: разметка evidence_records после сбора данных (nil = не размечать).
	Label func(rawDir string, gt *scenario.GroundTruth) error
}

func New(cfg *Config, log io.Writer) *Runner {
	return &Runner{Cfg: cfg, Stand: NewStand(cfg, ExecRunner), Log: log, Scale: 1, Label: scenario.LabelEvidence}
}

func (r *Runner) sec(n int) time.Duration {
	return time.Duration(float64(n) * float64(time.Second) * r.Scale)
}

func (r *Runner) logf(format string, a ...any) {
	fmt.Fprintf(r.Log, "%s  %s\n", time.Now().Format("15:04:05"), fmt.Sprintf(format, a...))
}

// RunSummary: служебный отчёт об эксперименте (runs/<EXP>.json).
type RunSummary struct {
	MetricEvidenceRecords int                              `json:"metric_evidence_records"`
	ScenarioFingerprint   string                           `json:"scenario_fingerprint"`
	ServicePhases         map[string]map[string]PhaseStats `json:"service_phases,omitempty"`
	CascadeRequests       int                              `json:"cascade_requests"`
	ExperimentID          string                           `json:"experiment_id"`
	Split                 string                           `json:"split"`
	Service               string                           `json:"root_cause_service"`
	FaultType             string                           `json:"fault_type"`
	Status                string                           `json:"status"` // ok | failed
	Error                 string                           `json:"error,omitempty"`
	Note                  string                           `json:"note,omitempty"` // oom_killed, expired_before_delete
	GroundTruth           string                           `json:"ground_truth,omitempty"`
	Phases                map[string]PhaseStats            `json:"phases,omitempty"`
	Dropped               int64                            `json:"dropped_requests"`
	// GatewayDegraded: на gateway в фазе сбоя ошибок или задержки заметно больше,
	// чем в warmup. Для каскада ожидается true, иначе каскад надо перепроверить.
	GatewayDegraded bool   `json:"gateway_degraded"`
	EvidenceRecords int    `json:"evidence_records"`
	EvidenceError   string `json:"evidence_error,omitempty"`
}

func degraded(w, f PhaseStats) bool {
	return f.ErrorRate >= w.ErrorRate+0.05 || (w.P95Ms > 0 && f.P95Ms >= 2*w.P95Ms && f.P95Ms-w.P95Ms >= 50)
}

func sleepCtx(ctx context.Context, d time.Duration) error {
	t := time.NewTimer(d)
	defer t.Stop()
	select {
	case <-ctx.Done():
		return ctx.Err()
	case <-t.C:
		return nil
	}
}

func hash(s string) int64 {
	var h int64 = 1469598103934665603
	for _, c := range s {
		h = (h ^ int64(c)) * 1099511628211
	}
	return h
}

// RunOne проводит один эксперимент. Ground truth пишется, только если всё прошло.
func (r *Runner) RunOne(ctx context.Context, e scenario.Experiment) (sum RunSummary) {
	ctx, cancelRun := context.WithCancelCause(ctx)
	defer cancelRun(nil)
	sum = RunSummary{ExperimentID: e.ID, Split: e.Split, Service: e.Fault.Service, FaultType: e.Fault.Type, Status: "failed"}
	sum.ScenarioFingerprint = scenarioFingerprint(e)
	defer func() {
		if err := r.writeSummary(sum); err != nil {
			sum.Status = "failed"
			sum.Error = fmt.Sprintf("write run summary: %v", err)
			_ = os.Remove(filepath.Join(r.Cfg.Output.GroundTruthDir, e.ID+".json"))
			r.logf("%s: %s", e.ID, sum.Error)
		}
	}()
	fail := func(err error) RunSummary {
		if cause := context.Cause(ctx); cause != nil {
			err = cause
		}
		sum.Error = err.Error()
		r.logf("%s: ОШИБКА: %v", e.ID, err)
		return sum
	}
	if err := os.Remove(filepath.Join(r.Cfg.Output.GroundTruthDir, e.ID+".json")); err != nil && !os.IsNotExist(err) {
		return fail(err)
	}
	d := e.Duration
	r.logf("%s [%s] %s в %s %v, rps=%g, фазы %d/%d/%d с",
		e.ID, e.Split, e.Fault.Type, e.Fault.Service, e.Fault.Params, e.Load.RPS, d.Warmup, d.Fault, d.Recovery)

	// 1. reset и ожидание /health/ready на всех 4.
	if !r.SkipReset {
		if err := r.Stand.Reset(ctx); err != nil {
			return fail(err)
		}
	}
	every := time.Duration(float64(time.Second) * r.Scale)
	if err := r.Stand.WaitReady(ctx, r.sec(r.Cfg.Stand.ReadyTimeoutS), every); err != nil {
		return fail(err)
	}

	// 2. Collector и нагрузка.
	stopCollector, err := r.startCollector(ctx, e.ID, cancelRun)
	if err != nil {
		return fail(err)
	}
	collectorStopped := false
	var collectorErr error
	finishCollector := func() {
		if !collectorStopped {
			collectorStopped = true
			collectorErr = stopCollector()
		}
	}
	defer finishCollector()
	lg := &LoadGen{BaseURL: r.Cfg.Stand.Services["gateway"], Cfg: r.Cfg.Load, RPS: e.Load.RPS, Seed: hash(e.ID)}
	loadCtx, stopLoad := context.WithCancel(ctx)
	loadDone := make(chan struct{})
	warmupStart := time.Now()
	go func() { lg.Run(loadCtx); close(loadDone) }()
	finishLoad := func() { stopLoad(); <-loadDone }
	defer finishLoad()

	// 3. Warmup.
	if err := sleepCtx(ctx, r.sec(d.Warmup)); err != nil {
		return fail(err)
	}

	// 4. Сбой. Начало = started_at из ответа Fault API (для crash — момент docker kill).
	faultDur := r.sec(d.Fault)
	act, err := r.Stand.Inject(ctx, e.ID, e.Fault.Service, e.Fault.Type, e.Fault.Params, faultDur)
	if err != nil {
		return fail(fmt.Errorf("включение сбоя: %w", err))
	}
	r.logf("%s: сбой включён", e.ID)
	sleepErr := sleepCtx(ctx, faultDur-time.Since(act.StartedAt))
	cctx, cancel := context.WithTimeout(context.Background(), 60*time.Second)
	cr, clearErr := r.Stand.Clear(cctx, act) // снимаем сбой даже при Ctrl+C
	cancel()
	sum.Note = cr.Note
	if sleepErr != nil {
		return fail(sleepErr)
	}
	if clearErr != nil {
		return fail(fmt.Errorf("снятие сбоя: %w", clearErr))
	}
	r.logf("%s: сбой снят%s", e.ID, map[bool]string{true: " (" + cr.Note + ")", false: ""}[cr.Note != ""])

	// 5. Recovery.
	if err := r.Stand.WaitReady(ctx, r.sec(r.Cfg.Stand.ReadyTimeoutS), every); err != nil {
		return fail(err)
	}
	if err := sleepCtx(ctx, r.sec(d.Recovery)); err != nil {
		return fail(err)
	}
	recoveryEnd := time.Now()
	finishLoad()
	if len(r.Cfg.Collector.Cmd) > 0 {
		_ = sleepCtx(ctx, r.sec(r.Cfg.Collector.TailS))
	}
	finishCollector()
	if collectorErr != nil {
		return fail(collectorErr)
	}
	if err := ctx.Err(); err != nil {
		return fail(err)
	}
	if r.Cfg.Collector.RequireReport {
		if err := r.validateCollector(e.ID); err != nil {
			return fail(err)
		}
	}

	// 6. Ground truth с фактическими временами (+ эталонные доказательства, если есть логи).
	gt := scenario.NewGroundTruth(e, warmupStart, act.StartedAt, cr.EndedAt, recoveryEnd)
	if r.Label != nil && r.Cfg.Output.RawDir != "" {
		if err := r.Label(r.Cfg.Output.RawDir, &gt); err != nil {
			sum.EvidenceError = err.Error()
			r.logf("%s: разметка доказательств: %v", e.ID, err)
			if r.Cfg.Collector.RequireReport {
				return fail(err)
			}
		}
		sum.EvidenceRecords = len(gt.EvidenceRecords)
		sum.MetricEvidenceRecords = len(gt.MetricEvidence)
	}
	res, dropped := lg.Results()
	w := Summarize(res, warmupStart, act.StartedAt)
	f := Summarize(res, act.StartedAt, cr.EndedAt)
	sum.Phases = map[string]PhaseStats{"warmup": w, "fault": f, "recovery": Summarize(res, cr.EndedAt, recoveryEnd.Add(time.Minute))}
	sum.Dropped = dropped
	sum.GatewayDegraded = degraded(w, f)
	if r.Cfg.Collector.RequireReport {
		if sum.Note != "" {
			return fail(fmt.Errorf("fault lifecycle uncertain: %s", sum.Note))
		}
		if sum.Dropped > 0 {
			return fail(fmt.Errorf("dropped requests: %d", sum.Dropped))
		}
		if w.Requests == 0 || w.ErrorRate > 0.01 {
			return fail(fmt.Errorf("unhealthy warmup: %+v", w))
		}
		if (gt.FaultType == "cpu_hog" || gt.FaultType == "memory_leak") && len(gt.MetricEvidence) == 0 {
			return fail(fmt.Errorf("resource fault requires metric evidence"))
		}
		if err := r.validateIncident(&gt, &sum); err != nil {
			return fail(err)
		}
	}
	path, err := gt.Write(r.Cfg.Output.GroundTruthDir)
	if err != nil {
		return fail(err)
	}
	sum.Status, sum.GroundTruth = "ok", path
	r.logf("%s: готово, gateway: ошибки %.0f%% -> %.0f%%, p95 %.0f -> %.0f мс, доказательств %d",
		e.ID, 100*w.ErrorRate, 100*f.ErrorRate, w.P95Ms, f.P95Ms, sum.EvidenceRecords)
	if e.Split == "cascade" && !sum.GatewayDegraded {
		r.logf("%s: ВНИМАНИЕ: каскад, но gateway почти не пострадал, проверь параметры сбоя", e.ID)
	}
	return sum
}

func (r *Runner) writeSummary(s RunSummary) error {
	if r.Cfg.Output.RunsDir == "" {
		return nil
	}
	if err := os.MkdirAll(r.Cfg.Output.RunsDir, 0o755); err != nil {
		return err
	}
	b, err := json.MarshalIndent(s, "", "  ")
	if err != nil {
		return err
	}
	path := filepath.Join(r.Cfg.Output.RunsDir, s.ExperimentID+".json")
	if err := os.WriteFile(path+".tmp", b, 0o644); err != nil {
		return err
	}
	return os.Rename(path+".tmp", path)
}

// Options для прогона набора.
type Options struct {
	Only   map[string]bool // пусто = все
	Resume bool            // пропускать эксперименты, у которых уже есть ground truth
}

// RunAll проводит эксперименты по порядку. Возвращает число успешных и упавших.
func (r *Runner) RunAll(ctx context.Context, exps []scenario.Experiment, opt Options) (ok, failed int, err error) {
	var todo []scenario.Experiment
	for _, e := range exps {
		if len(opt.Only) > 0 && !opt.Only[e.ID] {
			continue
		}
		if opt.Resume {
			if r.completed(e) {
				continue
			}
		}
		todo = append(todo, e)
	}
	r.logf("к запуску %d экспериментов", len(todo))
	for i, e := range todo {
		if ctx.Err() != nil {
			return ok, failed, ctx.Err()
		}
		r.logf("--- %d/%d", i+1, len(todo))
		if r.RunOne(ctx, e).Status == "ok" {
			ok++
		} else {
			failed++
		}
		if i < len(todo)-1 {
			_ = sleepCtx(ctx, r.sec(r.Cfg.PauseBetweenS))
		}
	}
	return ok, failed, ctx.Err()
}
