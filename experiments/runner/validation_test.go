package runner

import (
	"encoding/json"
	"github.com/salikhP/incident-rca-agent/experiments/scenario"
	"io"
	"os"
	"path/filepath"
	"strings"
	"testing"
	"time"
)

func TestCascadeRequiresCorrelatedRequests(t *testing.T) {
	for _, match := range []bool{true, false} {
		cfg := Defaults()
		cfg.Output.RawDir = t.TempDir()
		r := New(cfg, io.Discard)
		e := exp("EXP-001", "cascade", "inventory", "high_latency", map[string]any{"latency_ms": 300})
		t0 := time.Date(2026, 12, 7, 10, 0, 0, 0, time.UTC)
		gt := scenario.NewGroundTruth(e, t0, t0.Add(10*time.Second), t0.Add(20*time.Second), t0.Add(30*time.Second))
		dir := filepath.Join(cfg.Output.RawDir, e.ID)
		os.MkdirAll(dir, 0o755)
		f, err := os.Create(filepath.Join(dir, "logs.jsonl"))
		if err != nil {
			t.Fatal(err)
		}
		enc := json.NewEncoder(f)
		counter := 0
		row := func(svc, event string, sec int, lat float64, target, rid string) {
			counter++
			err := enc.Encode(map[string]any{"experiment_id": e.ID, "record_id": e.ID + ":" + svc + ":" + strings.Repeat("x", counter), "service": svc, "event": event, "ts": scenario.FormatTime(t0.Add(time.Duration(sec) * time.Second)), "status": 200, "latency_ms": lat, "target": target, "request_id": rid, "outcome": "ok"})
			if err != nil {
				t.Fatal(err)
			}
		}
		for _, svc := range scenario.Services {
			row(svc, "http_request", 5, 1, "", "baseline")
			lat := float64(1)
			if svc != "payments" {
				lat = 400
			}
			row(svc, "http_request", 15, lat, "", "trace")
			row(svc, "http_request", 27, 1, "", "recovery")
		}
		row("orders", "upstream_call", 15, 300, "inventory", "trace")
		gatewayID := "trace"
		if !match {
			gatewayID = "unrelated"
		}
		row("gateway", "upstream_call", 15, 400, "orders", gatewayID)
		f.Close()
		sum := RunSummary{GatewayDegraded: true}
		err = r.validateIncident(&gt, &sum)
		if match && (err != nil || sum.CascadeRequests != 1 || len(gt.AffectedServices) != 2) {
			t.Fatalf("matched trace rejected: %v %+v", err, sum)
		}
		if !match && (err == nil || !strings.Contains(err.Error(), "unconfirmed cascade")) {
			t.Fatalf("unrelated traces accepted: %v", err)
		}
	}
}
