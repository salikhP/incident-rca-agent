package scenario

import (
	"bufio"
	"encoding/json"
	"fmt"
	"os"
	"path/filepath"
	"sort"
	"time"
)

// EvidenceGraceS: следы сбоя ищем в окне [fault_start, fault_end + 5 с].
const EvidenceGraceS = 5

type logLine struct {
	RecordID   string  `json:"record_id"`
	TS         string  `json:"ts"`
	Level      string  `json:"level"`
	Service    string  `json:"service"`
	Event      string  `json:"event"`
	Route      string  `json:"route"`
	Status     int     `json:"status"`
	LatencyMs  float64 `json:"latency_ms"`
	Target     string  `json:"target"`
	Outcome    string  `json:"outcome"`
	PoolWaitMs float64 `json:"pool_wait_ms"`
	t          time.Time
}

func pnum(p map[string]any, k string, def float64) float64 {
	switch v := p[k].(type) {
	case float64:
		return v
	case int:
		return float64(v)
	}
	return def
}

// ReadRawLogs читает <rawDir>/<EXP>/logs.jsonl (выход collector, с record_id).
func ReadRawLogs(rawDir, expID string) ([]logLine, error) {
	f, err := os.Open(filepath.Join(rawDir, expID, "logs.jsonl"))
	if err != nil {
		return nil, err
	}
	defer f.Close()
	var out []logLine
	sc := bufio.NewScanner(f)
	sc.Buffer(make([]byte, 1<<20), 1<<20)
	for sc.Scan() {
		var l logLine
		if json.Unmarshal(sc.Bytes(), &l) != nil || l.RecordID == "" {
			continue
		}
		if l.t, err = time.Parse(time.RFC3339Nano, l.TS); err != nil {
			continue
		}
		out = append(out, l)
	}
	return out, sc.Err()
}

// LabelEvidence размечает gt.EvidenceRecords: строки логов в окне сбоя, которые
// оставил именно этот сбой (по его типу), у виновника и у тех, кто его вызывает.
func LabelEvidence(rawDir string, gt *GroundTruth) error {
	logs, err := ReadRawLogs(rawDir, gt.ExperimentID)
	if err != nil {
		return err
	}
	gt.EvidenceRecords = SelectEvidence(logs, *gt)
	gt.MetricEvidence = nil
	if gt.FaultType == "cpu_hog" || gt.FaultType == "memory_leak" {
		if _, err := os.Stat(filepath.Join(rawDir, gt.ExperimentID, "metrics.jsonl")); err == nil {
			return resourceEvidence(rawDir, gt)
		}
	}
	if len(gt.EvidenceRecords) == 0 {
		return fmt.Errorf("в логах нет следов сбоя %s в %s", gt.FaultType, gt.RootCauseService)
	}
	return nil
}

// SelectEvidence: правила по типу сбоя (см. «Ожидаемый след» в контракте Testbed v0).
func SelectEvidence(logs []logLine, gt GroundTruth) []string {
	fs, err1 := time.Parse(time.RFC3339Nano, gt.FaultStart)
	fe, err2 := time.Parse(time.RFC3339Nano, gt.FaultEnd)
	if err1 != nil || err2 != nil {
		return nil
	}
	to := fe.Add(EvidenceGraceS * time.Second)
	root, p := gt.RootCauseService, gt.FaultParams

	// Базовая задержка виновника по маршрутам (до сбоя) — для cpu_hog и memory_leak.
	base := map[string][]float64{}
	for _, l := range logs {
		if l.Service == root && l.Event == "http_request" && l.t.Before(fs) {
			base[l.Route] = append(base[l.Route], l.LatencyMs)
		}
	}
	median := map[string]float64{}
	for r, v := range base {
		sort.Float64s(v)
		median[r] = v[len(v)/2]
	}

	callerFailed := func(l logLine, outcomes ...string) bool {
		if l.Service == root || l.Event != "upstream_call" || l.Target != root {
			return false
		}
		for _, o := range outcomes {
			if l.Outcome == o {
				return true
			}
		}
		return false
	}
	lat := pnum(p, "latency_ms", 0)

	var out []string
	for _, l := range logs {
		if l.t.Before(fs) || l.t.After(to) {
			continue
		}
		own := l.Service == root
		hit := false
		switch gt.FaultType {
		case "crash":
			hit = callerFailed(l, "conn_refused", "conn_reset", "timeout") || (own && l.Event == "lifecycle")
		case "error_rate":
			hit = (own && l.Event == "http_request" && l.Status >= 500) || callerFailed(l, "http_error")
		case "high_latency":
			hit = (own && l.Event == "http_request" && l.LatencyMs >= 0.8*lat) ||
				callerFailed(l, "timeout")
		case "db_slow":
			hit = own && l.Event == "db_query" && (l.LatencyMs >= 0.8*lat || l.Outcome == "timeout" || l.Outcome == "pool_timeout")
		case "db_pool_exhaustion":
			hit = own && l.Event == "db_query" && (l.Outcome == "pool_timeout" || l.PoolWaitMs >= 100)
		case "cpu_hog", "memory_leak":
			m, ok := median[l.Route]
			hit = own && l.Event == "http_request" && ok && l.LatencyMs >= 3*m && l.LatencyMs-m >= 20
			if gt.FaultType == "memory_leak" { // при OOM-kill след как у crash
				hit = hit || callerFailed(l, "conn_refused", "conn_reset") || (own && l.Event == "lifecycle")
			}
		}
		if hit {
			out = append(out, l.RecordID)
		}
	}
	return out
}
