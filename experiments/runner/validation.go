package runner

import (
	"bufio"
	"crypto/sha256"
	"encoding/json"
	"fmt"
	"github.com/salikhP/incident-rca-agent/experiments/scenario"
	"os"
	"path/filepath"
	"reflect"
	"time"
)

type rawLog struct {
	ID        string  `json:"record_id"`
	Exp       string  `json:"experiment_id"`
	TS        string  `json:"ts"`
	Service   string  `json:"service"`
	Event     string  `json:"event"`
	RequestID string  `json:"request_id"`
	Target    string  `json:"target"`
	Outcome   string  `json:"outcome"`
	Status    int     `json:"status"`
	Latency   float64 `json:"latency_ms"`
}

func (r *Runner) validateIncident(gt *scenario.GroundTruth, sum *RunSummary) error {
	f, err := os.Open(filepath.Join(r.Cfg.Output.RawDir, gt.ExperimentID, "logs.jsonl"))
	if err != nil {
		return err
	}
	defer f.Close()
	fs, _ := time.Parse(time.RFC3339Nano, gt.FaultStart)
	fe, _ := time.Parse(time.RFC3339Nano, gt.FaultEnd)
	ws, _ := time.Parse(time.RFC3339Nano, gt.WarmupStart)
	re, _ := time.Parse(time.RFC3339Nano, gt.RecoveryEnd)
	rows := map[string][]Result{}
	rootCalls, gatewayCalls := map[string]bool{}, map[string]bool{}
	sc := bufio.NewScanner(f)
	sc.Buffer(make([]byte, 64*1024), 1<<20)
	seen := map[string]bool{}
	for sc.Scan() {
		var l rawLog
		if err := json.Unmarshal(sc.Bytes(), &l); err != nil {
			return err
		}
		if l.Exp != gt.ExperimentID || l.ID == "" || seen[l.ID] {
			return fmt.Errorf("foreign or duplicate log: %s", l.ID)
		}
		seen[l.ID] = true
		ts, err := time.Parse(time.RFC3339Nano, l.TS)
		if err != nil {
			return err
		}
		if ts.Before(ws.Add(-time.Second)) || ts.After(re.Add(10*time.Second)) {
			return fmt.Errorf("log outside collection window: %s", l.ID)
		}
		if l.Event == "http_request" {
			rows[l.Service] = append(rows[l.Service], Result{At: ts, Status: l.Status, LatencyMs: l.Latency})
		}
		if !ts.Before(fs) && !ts.After(fe.Add(5*time.Second)) && l.Event == "upstream_call" && l.RequestID != "" && (l.Outcome != "ok" || l.Latency >= 50) {
			if l.Service == "orders" && l.Target == gt.RootCauseService {
				rootCalls[l.RequestID] = true
			}
			if l.Service == "gateway" && l.Target == "orders" {
				gatewayCalls[l.RequestID] = true
			}
		}
	}
	if err := sc.Err(); err != nil {
		return err
	}
	gt.AffectedServices = []string{}
	sum.ServicePhases = map[string]map[string]PhaseStats{}
	for _, svc := range scenario.Services {
		w := Summarize(rows[svc], ws, fs)
		fl := Summarize(rows[svc], fs, fe.Add(5*time.Second))
		rec := Summarize(rows[svc], fe.Add(5*time.Second), re)
		sum.ServicePhases[svc] = map[string]PhaseStats{"warmup": w, "fault": fl, "recovery": rec}
		if w.Requests == 0 || w.ErrorRate > 0.01 {
			return fmt.Errorf("unhealthy %s warmup: %+v", svc, w)
		}
		if svc != gt.RootCauseService && degraded(w, fl) {
			gt.AffectedServices = append(gt.AffectedServices, svc)
		}
	}
	if gt.Split == "cascade" {
		var chain int
		for id := range rootCalls {
			if gatewayCalls[id] {
				chain++
			}
		}
		sum.CascadeRequests = chain
		orders := sum.ServicePhases["orders"]
		if !sum.GatewayDegraded || !degraded(orders["warmup"], orders["fault"]) || chain == 0 {
			return fmt.Errorf("unconfirmed cascade: gateway=%v, orders=%v, correlated chains=%d", sum.GatewayDegraded, degraded(orders["warmup"], orders["fault"]), chain)
		}
	}
	// Recovery errors after the first five seconds signal an unresolved incident.
	for svc, ph := range sum.ServicePhases {
		if ph["recovery"].Requests == 0 || ph["recovery"].ErrorRate > 0.01 {
			return fmt.Errorf("%s did not recover: %+v", svc, ph["recovery"])
		}
	}
	return nil
}

func (r *Runner) completed(e scenario.Experiment) bool {
	b, err := os.ReadFile(filepath.Join(r.Cfg.Output.GroundTruthDir, e.ID+".json"))
	if err != nil {
		return false
	}
	var gt scenario.GroundTruth
	if json.Unmarshal(b, &gt) != nil || gt.ExperimentID != e.ID || gt.Split != e.Split || gt.RootCauseService != e.Fault.Service || gt.FaultType != e.Fault.Type {
		return false
	}
	// Compare JSON-normalized parameters (YAML ints become JSON floats).
	a, _ := json.Marshal(gt.FaultParams)
	p, _ := json.Marshal(e.Fault.Params)
	if !reflect.DeepEqual(a, p) {
		return false
	}
	if !r.Cfg.Collector.RequireReport {
		return true
	}
	b, err = os.ReadFile(filepath.Join(r.Cfg.Output.RunsDir, e.ID+".json"))
	if err != nil {
		return false
	}
	var sum RunSummary
	if json.Unmarshal(b, &sum) != nil || sum.Status != "ok" || sum.ScenarioFingerprint != scenarioFingerprint(e) || sum.EvidenceError != "" || sum.Dropped != 0 {
		return false
	}
	if len(gt.EvidenceRecords)+len(gt.MetricEvidence) == 0 {
		return false
	}
	if e.Split == "cascade" && sum.CascadeRequests == 0 {
		return false
	}
	if r.validateCollector(e.ID) != nil {
		return false
	}
	// Re-read the actual data: a stale report cannot validate truncated raw files.
	oldLogs, oldMetrics := gt.EvidenceRecords, gt.MetricEvidence
	if scenario.LabelEvidence(r.Cfg.Output.RawDir, &gt) != nil {
		return false
	}
	if !reflect.DeepEqual(oldLogs, gt.EvidenceRecords) || !reflect.DeepEqual(oldMetrics, gt.MetricEvidence) {
		return false
	}
	return r.validateIncident(&gt, &sum) == nil
}

func scenarioFingerprint(e scenario.Experiment) string {
	b, _ := json.Marshal(e)
	return fmt.Sprintf("%x", sha256.Sum256(b))
}

// IsComplete performs the same acceptance used by resume.
func (r *Runner) IsComplete(e scenario.Experiment) bool { return r.completed(e) }
