package scenario

import (
	"os"
	"path/filepath"
	"reflect"
	"strings"
	"testing"
)

func writeRaw(t *testing.T, lines ...string) string {
	dir := t.TempDir()
	os.MkdirAll(filepath.Join(dir, "EXP-001"), 0o755)
	os.WriteFile(filepath.Join(dir, "EXP-001", "logs.jsonl"), []byte(strings.Join(lines, "\n")+"\n"), 0o644)
	return dir
}

func gtFor(ft, svc string, params map[string]any) GroundTruth {
	return GroundTruth{ExperimentID: "EXP-001", RootCauseService: svc, FaultType: ft, FaultParams: params,
		FaultStart: "2026-12-07T10:00:10.000Z", FaultEnd: "2026-12-07T10:00:20.000Z"}
}

func TestLabelEvidenceByFaultType(t *testing.T) {
	raw := writeRaw(t,
		// до сбоя: базовая задержка inventory ~2 мс
		`{"record_id":"EXP-001:inventory:1","ts":"2026-12-07T10:00:05.000Z","service":"inventory","event":"http_request","route":"/v1/products/{product_id}","status":200,"latency_ms":2}`,
		`{"record_id":"EXP-001:inventory:2","ts":"2026-12-07T10:00:11.000Z","service":"inventory","event":"http_request","route":"/v1/products/{product_id}","status":500,"latency_ms":1}`,
		`{"record_id":"EXP-001:inventory:3","ts":"2026-12-07T10:00:12.000Z","service":"inventory","event":"http_request","route":"/v1/products/{product_id}","status":200,"latency_ms":900}`,
		`{"record_id":"EXP-001:orders:1","ts":"2026-12-07T10:00:12.500Z","service":"orders","event":"upstream_call","target":"inventory","outcome":"http_error"}`,
		`{"record_id":"EXP-001:orders:2","ts":"2026-12-07T10:00:13.000Z","service":"orders","event":"upstream_call","target":"inventory","outcome":"timeout"}`,
		`{"record_id":"EXP-001:orders:3","ts":"2026-12-07T10:00:13.500Z","service":"orders","event":"upstream_call","target":"payments","outcome":"timeout"}`,
		`{"record_id":"EXP-001:inventory:4","ts":"2026-12-07T10:00:14.000Z","service":"inventory","event":"db_query","latency_ms":450,"outcome":"ok","pool_wait_ms":0}`,
		`{"record_id":"EXP-001:inventory:5","ts":"2026-12-07T10:00:15.000Z","service":"inventory","event":"db_query","latency_ms":1,"outcome":"pool_timeout","pool_wait_ms":1000}`,
		`{"record_id":"EXP-001:orders:4","ts":"2026-12-07T10:00:16.000Z","service":"orders","event":"upstream_call","target":"inventory","outcome":"conn_refused"}`,
		`{"record_id":"EXP-001:inventory:6","ts":"2026-12-07T10:00:21.000Z","service":"inventory","event":"lifecycle","phase":"ready"}`,
		// после окна (fault_end + 5 с) не берётся
		`{"record_id":"EXP-001:inventory:7","ts":"2026-12-07T10:00:40.000Z","service":"inventory","event":"http_request","route":"/v1/products/{product_id}","status":500,"latency_ms":1}`,
		`not json`,
	)
	cases := []struct {
		ft     string
		params map[string]any
		want   []string
	}{
		{"error_rate", map[string]any{"rate": 0.5}, []string{"EXP-001:inventory:2", "EXP-001:orders:1"}},
		{"high_latency", map[string]any{"latency_ms": 800.0}, []string{"EXP-001:inventory:3", "EXP-001:orders:2"}},
		{"db_slow", map[string]any{"latency_ms": 500.0}, []string{"EXP-001:inventory:4", "EXP-001:inventory:5"}},
		{"db_pool_exhaustion", map[string]any{"held_conns": 9.0}, []string{"EXP-001:inventory:5"}},
		{"crash", map[string]any{}, []string{"EXP-001:orders:2", "EXP-001:orders:4", "EXP-001:inventory:6"}},
		{"cpu_hog", map[string]any{"cores": 1.0}, []string{"EXP-001:inventory:3"}},
	}
	for _, c := range cases {
		gt := gtFor(c.ft, "inventory", c.params)
		if err := LabelEvidence(raw, &gt); err != nil {
			t.Errorf("%s: %v", c.ft, err)
		}
		if !reflect.DeepEqual(gt.EvidenceRecords, c.want) {
			t.Errorf("%s: %v, ждали %v", c.ft, gt.EvidenceRecords, c.want)
		}
	}
	gt := gtFor("crash", "inventory", nil)
	if err := LabelEvidence(t.TempDir(), &gt); err == nil {
		t.Error("ждали ошибку без логов")
	}
}

func TestResourceMetricEvidenceWithoutLatencySpike(t *testing.T) {
	raw := writeRaw(t, `{"record_id":"EXP-001:inventory:1","ts":"2026-12-07T10:00:05.000Z","service":"inventory","event":"http_request","route":"/products/{product_id}","status":200,"latency_ms":2}`)
	gt := gtFor("cpu_hog", "inventory", nil)
	gt.WarmupStart = "2026-12-07T10:00:00.000Z"
	var lines []string
	for _, stamp := range []string{"04", "06", "08"} {
		lines = append(lines, `{"experiment_id":"EXP-001","timestamp":"2026-12-07T10:00:`+stamp+`.000Z","service":"inventory","metric":"container_cpu_percent","labels":"{}","value":2}`)
	}
	lines = append(lines, `{"experiment_id":"EXP-001","timestamp":"2026-12-07T10:00:15.000Z","service":"inventory","metric":"container_cpu_percent","labels":"{}","value":95}`)
	path := filepath.Join(raw, "EXP-001", "metrics.jsonl")
	os.WriteFile(path, []byte(strings.Join(lines, "\n")+"\n"), 0o644)
	if err := LabelEvidence(raw, &gt); err != nil {
		t.Fatal(err)
	}
	if len(gt.MetricEvidence) != 1 || gt.MetricEvidence[0].Value != 95 || len(gt.EvidenceRecords) != 0 {
		t.Fatalf("%+v", gt)
	}
	os.WriteFile(path, []byte(strings.ReplaceAll(strings.Join(lines, "\n"), `"value":95`, `"value":3`)+"\n"), 0o644)
	if err := LabelEvidence(raw, &gt); err == nil {
		t.Fatal("unobserved CPU fault accepted")
	}
}
