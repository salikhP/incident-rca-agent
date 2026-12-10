package scenario

import (
	"encoding/json"
	"os"
	"path/filepath"
	"time"
)

// TimeFormat: UTC, RFC 3339 с миллисекундами, как в telemetry/SCHEMA.md.
const TimeFormat = "2006-01-02T15:04:05.000Z"

// GroundTruth: ровно те поля и в том порядке, что в
// telemetry/data/private/ground_truth/EXP-*.json (их читает rca_telemetry.convert).
type GroundTruth struct {
	MetricEvidence   []MetricEvidence `json:"metric_evidence,omitempty"`
	ExperimentID     string           `json:"experiment_id"`
	Split            string           `json:"split"`
	RootCauseService string           `json:"root_cause_service"`
	FaultType        string           `json:"fault_type"`
	AffectedServices []string         `json:"affected_services"`
	FaultParams      map[string]any   `json:"fault_params"`
	WarmupStart      string           `json:"warmup_start"`
	FaultStart       string           `json:"fault_start"`
	FaultEnd         string           `json:"fault_end"`
	RecoveryEnd      string           `json:"recovery_end"`
	// Эталонные доказательства: record_id строк логов, которые оставил сам сбой.
	// Размечаются автоматически после сбора логов (LabelEvidence). Пусто = не размечено.
	EvidenceRecords []string `json:"evidence_records,omitempty"`
}

func FormatTime(t time.Time) string { return t.UTC().Format(TimeFormat) }

// NewGroundTruth собирает ответ из сценария и ФАКТИЧЕСКИХ времён фаз.
func NewGroundTruth(e Experiment, warmupStart, faultStart, faultEnd, recoveryEnd time.Time) GroundTruth {
	params := e.Fault.Params
	if params == nil {
		params = map[string]any{}
	}
	return GroundTruth{
		ExperimentID:     e.ID,
		Split:            e.Split,
		RootCauseService: e.Fault.Service,
		FaultType:        e.Fault.Type,
		AffectedServices: append([]string{}, e.AffectedServices()...),
		FaultParams:      params,
		WarmupStart:      FormatTime(warmupStart),
		FaultStart:       FormatTime(faultStart),
		FaultEnd:         FormatTime(faultEnd),
		RecoveryEnd:      FormatTime(recoveryEnd),
	}
}

// Write пишет <dir>/<experiment_id>.json атомарно (через временный файл).
func (g GroundTruth) Write(dir string) (string, error) {
	if err := os.MkdirAll(dir, 0o755); err != nil {
		return "", err
	}
	b, err := json.MarshalIndent(g, "", "  ")
	if err != nil {
		return "", err
	}
	path := filepath.Join(dir, g.ExperimentID+".json")
	tmp := path + ".tmp"
	if err := os.WriteFile(tmp, b, 0o644); err != nil {
		return "", err
	}
	return path, os.Rename(tmp, path)
}
