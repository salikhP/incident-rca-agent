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

// MetricEvidence is a verifiable sample, separate from log record IDs.
type MetricEvidence struct {
	Service   string            `json:"service"`
	Metric    string            `json:"metric"`
	Timestamp string            `json:"timestamp"`
	Labels    map[string]string `json:"labels"`
	Value     float64           `json:"value"`
}

func resourceEvidence(rawDir string, gt *GroundTruth) error {
	f, err := os.Open(filepath.Join(rawDir, gt.ExperimentID, "metrics.jsonl"))
	if err != nil {
		return err
	}
	defer f.Close()
	fs, _ := time.Parse(time.RFC3339Nano, gt.FaultStart)
	fe, _ := time.Parse(time.RFC3339Nano, gt.FaultEnd)
	ws, _ := time.Parse(time.RFC3339Nano, gt.WarmupStart)
	metric := "container_cpu_percent"
	if gt.FaultType == "memory_leak" {
		metric = "container_memory_bytes"
	}
	var baseline, recovery []float64
	re, _ := time.Parse(time.RFC3339Nano, gt.RecoveryEnd)
	var peak MetricEvidence
	sc := bufio.NewScanner(f)
	sc.Buffer(make([]byte, 64*1024), 1<<20)
	for sc.Scan() {
		var m struct {
			ExperimentID string  `json:"experiment_id"`
			Service      string  `json:"service"`
			Metric       string  `json:"metric"`
			Timestamp    string  `json:"timestamp"`
			Labels       string  `json:"labels"`
			Value        float64 `json:"value"`
		}
		if err := json.Unmarshal(sc.Bytes(), &m); err != nil {
			return err
		}
		if m.ExperimentID != gt.ExperimentID {
			return fmt.Errorf("metric from another experiment: %s", m.ExperimentID)
		}
		if m.Service != gt.RootCauseService || m.Metric != metric {
			continue
		}
		ts, err := time.Parse(time.RFC3339Nano, m.Timestamp)
		if err != nil {
			return err
		}
		if !re.IsZero() && !ts.Before(fe.Add(5*time.Second)) && ts.Before(re) {
			recovery = append(recovery, m.Value)
		}
		if !ts.Before(ws.Add(3*time.Second)) && ts.Before(fs) {
			baseline = append(baseline, m.Value)
		}
		if !ts.Before(fs.Add(2*time.Second)) && !ts.After(fe) && (peak.Timestamp == "" || m.Value > peak.Value) {
			var labels map[string]string
			if err := json.Unmarshal([]byte(m.Labels), &labels); err != nil {
				return err
			}
			peak = MetricEvidence{m.Service, m.Metric, m.Timestamp, labels, m.Value}
		}
	}
	if err := sc.Err(); err != nil {
		return err
	}
	if len(baseline) < 3 || peak.Timestamp == "" {
		return fmt.Errorf("insufficient baseline/fault metric samples for %s", gt.FaultType)
	}
	sort.Float64s(baseline)
	base := baseline[len(baseline)/2]
	if gt.FaultType == "cpu_hog" {
		if peak.Value < 60 || peak.Value-base < 30 {
			return fmt.Errorf("CPU fault not observed: baseline=%.1f peak=%.1f", base, peak.Value)
		}
	} else if peak.Value-base < 20*(1<<20) || peak.Value < base*1.3 {
		return fmt.Errorf("memory fault not observed: baseline=%.0f peak=%.0f", base, peak.Value)
	}
	if !re.IsZero() {
		if len(recovery) < 2 {
			return fmt.Errorf("insufficient resource recovery samples")
		}
		sort.Float64s(recovery)
		rec := recovery[len(recovery)/2]
		if gt.FaultType == "cpu_hog" && rec > base+20 && rec > 30 {
			return fmt.Errorf("CPU did not recover: %.1f", rec)
		}
		if gt.FaultType == "memory_leak" && rec > base+20*(1<<20) && rec > base*1.3 {
			return fmt.Errorf("memory did not recover: %.0f", rec)
		}
	}
	gt.MetricEvidence = []MetricEvidence{peak}
	return nil
}
