package scenario

import (
	"encoding/json"
	"os"
	"path/filepath"
	"reflect"
	"strings"
	"testing"
	"time"
)

func TestAffected(t *testing.T) {
	cases := map[string][]string{
		"gateway":   {},
		"orders":    {"gateway"},
		"inventory": {"orders", "gateway"},
		"payments":  {"orders", "gateway"},
	}
	for svc, want := range cases {
		if got := Affected(svc); !reflect.DeepEqual(got, want) {
			t.Errorf("Affected(%s) = %v, want %v", svc, got, want)
		}
	}
}

func TestLoadDefaultsAndFlatParams(t *testing.T) {
	p := filepath.Join(t.TempDir(), "x.yaml")
	os.WriteFile(p, []byte(`
version: 2
defaults:
  load: {rps: 20}
  duration: {warmup: 45, fault: 60, recovery: 15}
experiments:
  - id: EXP-001
    split: single
    fault:
      service: inventory
      type: high_latency
      latency_ms: 1500
  - id: EXP-002
    split: cascade
    fault: {service: payments, type: crash}
    load: {rps: 5}
    ground_truth: {affected_services: [orders]}
`), 0o644)
	f, err := LoadFile(p)
	if err != nil {
		t.Fatal(err)
	}
	if errs := f.Validate(); len(errs) > 0 {
		t.Fatal(errs)
	}
	e1, e2 := f.Experiments[0], f.Experiments[1]
	if e1.Fault.Params["latency_ms"] != 1500 || e1.Load.RPS != 20 || e1.Duration.Warmup != 45 {
		t.Errorf("defaults/params: %+v %+v %+v", e1.Fault.Params, e1.Load, e1.Duration)
	}
	if e2.Load.RPS != 5 || !reflect.DeepEqual(e2.AffectedServices(), []string{"orders"}) {
		t.Errorf("override: %+v %v", e2.Load, e2.AffectedServices())
	}
}

func TestValidateCatchesMistakes(t *testing.T) {
	d := &Duration{Warmup: 1, Fault: 1}
	l := &Load{RPS: 1}
	f := &File{Experiments: []Experiment{
		{ID: "A", Split: "single", Fault: Fault{Service: "gateway", Type: "db_slow"}, Load: l, Duration: d},
		{ID: "A", Split: "oops", Fault: Fault{Service: "billing", Type: "boom"}, Load: &Load{}, Duration: &Duration{}},
	}}
	msg := ""
	for _, e := range f.Validate() {
		msg += e.Error() + "\n"
	}
	for _, want := range []string{"у gateway нет БД", "повторяется", "split", "fault.service", "fault.type", "rps", "duration"} {
		if !strings.Contains(msg, want) {
			t.Errorf("нет ошибки %q в:\n%s", want, msg)
		}
	}
}

func TestGeneratePlan(t *testing.T) {
	defs := Defaults{Load: Load{RPS: 20}, Duration: Duration{Warmup: 60, Fault: 60, Recovery: 30}}
	f := Generate(42, DefaultPlan, defs)
	f.ApplyDefaults()
	if errs := f.Validate(); len(errs) > 0 {
		t.Fatal(errs)
	}
	bySplit, _ := f.Counts()
	if bySplit["tuning"] != 30 || bySplit["single"] != 100 || bySplit["cascade"] != 40 {
		t.Errorf("split: %v", bySplit)
	}
	types := map[string]map[string]bool{}
	for _, e := range f.Experiments {
		if types[e.Split] == nil {
			types[e.Split] = map[string]bool{}
		}
		types[e.Split][e.Fault.Type] = true
		if e.Split == "cascade" && e.Fault.Service != "inventory" && e.Fault.Service != "payments" {
			t.Errorf("%s: каскад с корнем в %s", e.ID, e.Fault.Service)
		}
	}
	for split, ts := range types {
		want := len(FaultTypes)
		if split == "cascade" {
			want = len(CascadeFaultTypes)
			if ts["cpu_hog"] || ts["memory_leak"] {
				t.Errorf("cpu_hog / memory_leak в каскадах: %v", ts)
			}
		}
		if len(ts) != want {
			t.Errorf("%s: есть не все типы сбоев: %v", split, ts)
		}
	}
	// Тот же seed -> тот же набор.
	g := Generate(42, DefaultPlan, defs)
	g.ApplyDefaults()
	if !reflect.DeepEqual(f, g) {
		t.Error("генератор не детерминирован")
	}
	if f.Experiments[0].ID != "EXP-001" || f.Experiments[169].ID != "EXP-170" {
		t.Error("id не по порядку")
	}
}

// Формат совпадает с telemetry/data/private/ground_truth/EXP-002.json Даулета.
func TestGroundTruthFormat(t *testing.T) {
	e := Experiment{ID: "EXP-002", Split: "single", Fault: Fault{Service: "orders", Type: "db_pool_exhaustion", Params: map[string]any{"held_conns": 9}}}
	t0 := time.Date(2026, 12, 7, 10, 10, 0, 0, time.UTC)
	gt := NewGroundTruth(e, t0, t0.Add(20*time.Second), t0.Add(50*time.Second), t0.Add(60*time.Second))
	path, err := gt.Write(t.TempDir())
	if err != nil {
		t.Fatal(err)
	}
	got, _ := os.ReadFile(path)
	want := `{
  "experiment_id": "EXP-002",
  "split": "single",
  "root_cause_service": "orders",
  "fault_type": "db_pool_exhaustion",
  "affected_services": [
    "gateway"
  ],
  "fault_params": {
    "held_conns": 9
  },
  "warmup_start": "2026-12-07T10:10:00.000Z",
  "fault_start": "2026-12-07T10:10:20.000Z",
  "fault_end": "2026-12-07T10:10:50.000Z",
  "recovery_end": "2026-12-07T10:11:00.000Z"
}`
	if string(got) != want {
		t.Errorf("got:\n%s\nwant:\n%s", got, want)
	}
	// Пустые params и affected пишутся как {} и [], не null.
	gt2 := NewGroundTruth(Experiment{ID: "X", Split: "single", Fault: Fault{Service: "gateway", Type: "crash"}}, t0, t0, t0, t0)
	b, _ := json.Marshal(gt2)
	if !strings.Contains(string(b), `"affected_services":[]`) || !strings.Contains(string(b), `"fault_params":{}`) {
		t.Errorf("null вместо пустого: %s", b)
	}
}
