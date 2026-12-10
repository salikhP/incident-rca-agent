package runner

import (
	"context"
	"os"
	"path/filepath"
	"strings"
	"testing"
)

func TestCollectorEarlyExitCannotCommitGroundTruth(t *testing.T) {
	st, cfg := newTestStand(t)
	cfg.Collector.Cmd = []string{"sh", "-c", "exit 2"}
	cfg.Collector.RequireReport = true
	cfg.Output.RawDir = t.TempDir()
	r := newRunner(st, cfg)
	s := r.RunOne(context.Background(), exp("EXP-999", "single", "inventory", "error_rate", map[string]any{"rate": 0.9, "status": 500}))
	if s.Status != "failed" || !strings.Contains(s.Error, "collector") {
		t.Fatalf("%+v", s)
	}
	if _, err := os.Stat(filepath.Join(cfg.Output.GroundTruthDir, "EXP-999.json")); !os.IsNotExist(err) {
		t.Fatal("failed collection wrote ground truth")
	}
}

func TestResumeRejectsGroundTruthWithoutReport(t *testing.T) {
	_, cfg := newTestStand(t)
	r := New(cfg, os.Stderr)
	e := exp("EXP-001", "single", "inventory", "error_rate", map[string]any{"rate": 0.5})
	// Non-strict mode supports stub tests; real mode must require data and report.
	cfg.Collector.RequireReport = true
	os.MkdirAll(cfg.Output.GroundTruthDir, 0o755)
	os.WriteFile(filepath.Join(cfg.Output.GroundTruthDir, e.ID+".json"), []byte(`{"experiment_id":"EXP-001","split":"single","root_cause_service":"inventory","fault_type":"error_rate","fault_params":{"rate":0.5}}`), 0o644)
	if r.completed(e) {
		t.Fatal("incomplete dataset considered resumable")
	}
}

func TestCollectorDeathDuringWarmupCancelsRun(t *testing.T) {
	st, cfg := newTestStand(t)
	cfg.Output.RawDir = t.TempDir()
	dir := filepath.Join(cfg.Output.RawDir, "EXP-998")
	os.MkdirAll(dir, 0o755)
	cfg.Collector.RequireReport = true
	cfg.Collector.Cmd = []string{"sh", "-c", `printf '{"experiment_id":"EXP-998","pid":%s}' "$$" > "$1"; sleep 0.2; exit 3`, "--", filepath.Join(dir, "collector_ready.json")}
	r := newRunner(st, cfg)
	s := r.RunOne(context.Background(), exp("EXP-998", "single", "inventory", "error_rate", map[string]any{"rate": 0.9, "status": 500}))
	if s.Status != "failed" || !strings.Contains(s.Error, "collector") {
		t.Fatalf("%+v", s)
	}
	if _, err := os.Stat(filepath.Join(cfg.Output.GroundTruthDir, "EXP-998.json")); !os.IsNotExist(err) {
		t.Fatal("collector crash committed ground truth")
	}
}

func TestSummaryWriteFailureInvalidatesGroundTruth(t *testing.T) {
	st, cfg := newTestStand(t)
	cfg.Output.RunsDir = filepath.Join(t.TempDir(), "file")
	os.WriteFile(cfg.Output.RunsDir, []byte("not a directory"), 0o644)
	r := newRunner(st, cfg)
	s := r.RunOne(context.Background(), exp("EXP-997", "single", "inventory", "error_rate", map[string]any{"rate": 0.9, "status": 500}))
	if s.Status != "failed" || !strings.Contains(s.Error, "write run summary") {
		t.Fatalf("%+v", s)
	}
	if _, err := os.Stat(filepath.Join(cfg.Output.GroundTruthDir, "EXP-997.json")); !os.IsNotExist(err) {
		t.Fatal("unrecorded run committed ground truth")
	}
}
