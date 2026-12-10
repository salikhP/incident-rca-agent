package runner

import (
	"context"
	"encoding/json"
	"fmt"
	"os"
	"os/exec"
	"path/filepath"
	"strings"
	"sync/atomic"
	"syscall"
	"time"
)

// startCollector waits for explicit initialization and cancels the experiment
// immediately if collection exits before the runner requested a shutdown.
func (r *Runner) startCollector(ctx context.Context, id string, cancel context.CancelCauseFunc) (func() error, error) {
	if len(r.Cfg.Collector.Cmd) == 0 {
		if r.Cfg.Collector.RequireReport {
			return nil, fmt.Errorf("collector required but command empty")
		}
		return func() error { return nil }, nil
	}
	readyPath := filepath.Join(r.Cfg.Output.RawDir, id, "collector_ready.json")
	if r.Cfg.Collector.RequireReport {
		if r.Cfg.Output.RawDir == "" {
			return nil, fmt.Errorf("collector requires output.raw_dir")
		}
		if err := os.Remove(readyPath); err != nil && !os.IsNotExist(err) {
			return nil, err
		}
	}
	argv := append([]string(nil), r.Cfg.Collector.Cmd...)
	for i := range argv {
		argv[i] = strings.ReplaceAll(argv[i], "{id}", id)
	}
	cmd := exec.Command(argv[0], argv[1:]...)
	cmd.Stdout, cmd.Stderr = r.Log, r.Log
	if err := cmd.Start(); err != nil {
		return nil, fmt.Errorf("collector: %w", err)
	}
	done := make(chan struct{})
	var waitErr error
	var stopping atomic.Bool
	go func() {
		waitErr = cmd.Wait()
		if !stopping.Load() {
			cancel(fmt.Errorf("collector exited before shutdown: %v", waitErr))
		}
		close(done)
	}()
	stop := func() error {
		stopping.Store(true)
		select {
		case <-done:
		default:
			_ = cmd.Process.Signal(syscall.SIGTERM)
		}
		select {
		case <-done:
			if waitErr != nil {
				return fmt.Errorf("collector: %w", waitErr)
			}
			return nil
		case <-time.After(30 * time.Second):
			_ = cmd.Process.Kill()
			<-done
			return fmt.Errorf("collector did not shut down in 30s")
		}
	}
	if r.Cfg.Collector.RequireReport {
		timeout := r.Cfg.Collector.StartupTimeoutS
		if timeout <= 0 {
			timeout = 20
		}
		timer := time.NewTimer(time.Duration(timeout) * time.Second)
		defer timer.Stop()
		ticker := time.NewTicker(50 * time.Millisecond)
		defer ticker.Stop()
		for {
			if b, err := os.ReadFile(readyPath); err == nil {
				var ready struct {
					ExperimentID string `json:"experiment_id"`
					PID          int    `json:"pid"`
				}
				if json.Unmarshal(b, &ready) == nil && ready.ExperimentID == id && ready.PID == cmd.Process.Pid {
					break
				}
			}
			select {
			case <-ctx.Done():
				_ = stop()
				return nil, context.Cause(ctx)
			case <-done:
				return nil, fmt.Errorf("collector exited before readiness: %v", waitErr)
			case <-timer.C:
				_ = stop()
				return nil, fmt.Errorf("collector startup timeout")
			case <-ticker.C:
			}
		}
	}
	return stop, nil
}

func (r *Runner) validateCollector(id string) error {
	dir := filepath.Join(r.Cfg.Output.RawDir, id)
	var report struct {
		ExperimentID string `json:"experiment_id"`
		StoppedAt    string `json:"stopped_at"`
		Services     map[string]struct {
			Logs      int64 `json:"log_records"`
			Unparsed  int64 `json:"unparsed_lines"`
			Schema    int64 `json:"schema_errors"`
			Malformed int64 `json:"malformed_metric_lines"`
			OK        int64 `json:"scrapes_ok"`
			Metrics   int64 `json:"metric_rows"`
		} `json:"services"`
		Stats map[string]int64 `json:"docker_stats"`
	}
	b, err := os.ReadFile(filepath.Join(dir, "collector_report.json"))
	if err != nil {
		return err
	}
	if err = json.Unmarshal(b, &report); err != nil {
		return err
	}
	if report.ExperimentID != id || report.StoppedAt == "" {
		return fmt.Errorf("invalid collector report for %s", id)
	}
	for _, svc := range []string{"gateway", "orders", "inventory", "payments"} {
		s, ok := report.Services[svc]
		if !ok || s.Logs == 0 || s.OK == 0 || s.Metrics == 0 || s.Unparsed+s.Schema+s.Malformed != 0 {
			return fmt.Errorf("collector data invalid for %s: %+v", svc, s)
		}
	}
	if report.Stats["samples"] == 0 || report.Stats["errors"] != 0 {
		return fmt.Errorf("docker stats collection invalid: %v", report.Stats)
	}
	for _, name := range []string{"logs.jsonl", "metrics.jsonl"} {
		st, err := os.Stat(filepath.Join(dir, name))
		if err != nil {
			return err
		}
		if st.Size() == 0 {
			return fmt.Errorf("empty %s", name)
		}
	}
	return nil
}
