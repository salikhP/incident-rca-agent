package runner

import (
	"bytes"
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"net/http"
	"os/exec"
	"strings"
	"time"

	"github.com/salikhP/incident-rca-agent/experiments/scenario"
)

// CommandRunner запускает внешнюю команду (в тестах подменяется).
type CommandRunner func(ctx context.Context, argv []string) error

func ExecRunner(ctx context.Context, argv []string) error {
	out, err := exec.CommandContext(ctx, argv[0], argv[1:]...).CombinedOutput()
	if err != nil {
		return fmt.Errorf("%s: %w: %s", strings.Join(argv, " "), err, strings.TrimSpace(string(out)))
	}
	return nil
}

// Stand: всё, что runner делает со стендом по контракту Testbed v0.
type Stand struct {
	Cfg    *Config
	Run    CommandRunner
	Client *http.Client
}

func NewStand(cfg *Config, run CommandRunner) *Stand {
	return &Stand{Cfg: cfg, Run: run, Client: &http.Client{Timeout: 15 * time.Second}}
}

func (s *Stand) argv(tmpl []string, service string) []string {
	c := strings.ReplaceAll(s.Cfg.Fault.Container, "{service}", service)
	out := make([]string, len(tmpl))
	for i, a := range tmpl {
		out[i] = strings.ReplaceAll(strings.ReplaceAll(a, "{container}", c), "{service}", service)
	}
	return out
}

func (s *Stand) StartContainer(ctx context.Context, service string) error {
	return s.Run(ctx, s.argv(s.Cfg.Fault.StartCmd, service))
}

func (s *Stand) KillContainer(ctx context.Context, service string) error {
	return s.Run(ctx, s.argv(s.Cfg.Fault.KillCmd, service))
}

type httpError struct {
	Status int
	Body   string
}

func (e *httpError) Error() string { return fmt.Sprintf("HTTP %d: %s", e.Status, e.Body) }

func (s *Stand) do(ctx context.Context, method, url string, body any, out any) error {
	var rd io.Reader
	if body != nil {
		b, _ := json.Marshal(body)
		rd = bytes.NewReader(b)
	}
	req, err := http.NewRequestWithContext(ctx, method, url, rd)
	if err != nil {
		return err
	}
	if body != nil {
		req.Header.Set("Content-Type", "application/json")
	}
	resp, err := s.Client.Do(req)
	if err != nil {
		return err
	}
	defer resp.Body.Close()
	b, _ := io.ReadAll(io.LimitReader(resp.Body, 1<<16))
	if resp.StatusCode/100 != 2 {
		return &httpError{resp.StatusCode, strings.TrimSpace(string(b))}
	}
	if out != nil && len(b) > 0 {
		return json.Unmarshal(b, out)
	}
	return nil
}

// Reset: docker start (если контейнер убит) -> DELETE /internal/faults -> POST /internal/reset на всех 4.
func (s *Stand) Reset(ctx context.Context) error {
	for _, svc := range scenario.Services {
		if len(s.Cfg.Fault.StartCmd) > 0 {
			if err := s.StartContainer(ctx, svc); err != nil {
				return fmt.Errorf("подъём %s: %w", svc, err)
			}
		}
	}
	for _, svc := range scenario.Services {
		base := s.Cfg.Stand.Services[svc]
		// Только что поднятый контейнер может ещё не слушать порт: несколько попыток.
		var err error
		for i := 0; i < 10; i++ {
			if err = s.do(ctx, http.MethodDelete, base+s.Cfg.Fault.FaultsPath, nil, nil); err == nil {
				err = s.do(ctx, http.MethodPost, base+s.Cfg.Stand.ResetPath, nil, nil)
			}
			if err == nil {
				break
			}
			select {
			case <-ctx.Done():
				return ctx.Err()
			case <-time.After(time.Second):
			}
		}
		if err != nil {
			return fmt.Errorf("reset %s: %w", svc, err)
		}
	}
	return nil
}

// WaitReady ждёт GET /health/ready = 200 на всех 4 сервисах.
func (s *Stand) WaitReady(ctx context.Context, timeout, every time.Duration) error {
	deadline := time.Now().Add(timeout)
	for {
		var notReady []string
		for _, svc := range scenario.Services {
			cctx, cancel := context.WithTimeout(ctx, 2*time.Second)
			if err := s.do(cctx, http.MethodGet, s.Cfg.Stand.Services[svc]+s.Cfg.Stand.ReadyPath, nil, nil); err != nil {
				notReady = append(notReady, svc)
			}
			cancel()
		}
		if len(notReady) == 0 {
			return nil
		}
		if time.Now().After(deadline) {
			return fmt.Errorf("стенд не готов за %s: %v", timeout, notReady)
		}
		select {
		case <-ctx.Done():
			return ctx.Err()
		case <-time.After(every):
		}
	}
}

// Active: включённый сбой, чтобы потом его снять.
type Active struct {
	Service, Type, FaultID string
	StartedAt, ExpiresAt   time.Time
}

type faultResp struct {
	FaultID   string `json:"fault_id"`
	StartedAt string `json:"started_at"`
	ExpiresAt string `json:"expires_at"`
}

func parseTS(s string, def time.Time) time.Time {
	if t, err := time.Parse(time.RFC3339Nano, s); err == nil {
		return t
	}
	return def
}

// Inject включает сбой. Время начала: started_at из ответа Fault API, для crash — момент docker kill.
func (s *Stand) Inject(ctx context.Context, expID, service, ftype string, params map[string]any, dur time.Duration) (Active, error) {
	a := Active{Service: service, Type: ftype, FaultID: expID + "-f1"}
	if ftype == "crash" {
		if err := s.KillContainer(ctx, service); err != nil {
			return a, err
		}
		a.StartedAt = time.Now()
		a.ExpiresAt = a.StartedAt.Add(dur)
		return a, nil
	}
	body := map[string]any{"fault_id": a.FaultID, "type": ftype, "params": params,
		"duration_s": int(dur.Seconds()+0.999) + s.Cfg.Fault.ExpiryMarginS}
	var r faultResp
	if err := s.do(ctx, http.MethodPost, s.Cfg.Stand.Services[service]+s.Cfg.Fault.FaultsPath, body, &r); err != nil {
		return a, err
	}
	now := time.Now()
	a.StartedAt = parseTS(r.StartedAt, now)
	a.ExpiresAt = parseTS(r.ExpiresAt, now.Add(dur))
	return a, nil
}

// ClearResult: когда сбой реально снят и что пошло не так.
type ClearResult struct {
	EndedAt time.Time
	Note    string // "", "expired_before_delete", "oom_killed"
}

// Clear снимает сбой в начале recovery. Если сервис умер от memory_leak (OOM-kill),
// контейнер поднимается, как после crash.
func (s *Stand) Clear(ctx context.Context, a Active) (ClearResult, error) {
	if a.Type == "crash" {
		err := s.StartContainer(ctx, a.Service)
		return ClearResult{EndedAt: time.Now()}, err
	}
	err := s.do(ctx, http.MethodDelete, s.Cfg.Stand.Services[a.Service]+s.Cfg.Fault.FaultsPath+"/"+a.FaultID, nil, nil)
	now := time.Now()
	var he *httpError
	switch {
	case err == nil:
		return ClearResult{EndedAt: now}, nil
	case errors.As(err, &he) && he.Status == http.StatusNotFound:
		// Сбой уже снялся сам по duration_s. Конец по договорённости = факт DELETE.
		return ClearResult{EndedAt: now, Note: "expired_before_delete"}, nil
	case a.Type == "memory_leak" && !errors.As(err, &he): // нет соединения: контейнер умер (OOM при memory_leak)
		if serr := s.StartContainer(ctx, a.Service); serr != nil {
			return ClearResult{EndedAt: now}, fmt.Errorf("%v; подъём контейнера: %w", err, serr)
		}
		return ClearResult{EndedAt: now, Note: "oom_killed"}, nil
	}
	return ClearResult{EndedAt: now}, err
}
