// Package scenario описывает формат YAML со сценариями экспериментов (контракт 2)
// и ground truth в формате, который читает GroundTruthStore Даулета.
package scenario

import (
	"fmt"
	"os"
	"sort"

	"gopkg.in/yaml.v3"
)

// Сервисы стенда Алижана и типы сбоев. Должны совпадать с telemetry/SCHEMA.md
// и rca_eval/contracts.py.
var (
	Services   = []string{"gateway", "orders", "inventory", "payments"}
	FaultTypes = []string{"high_latency", "error_rate", "crash", "db_pool_exhaustion", "db_slow", "cpu_hog", "memory_leak"}
	Splits     = []string{"tuning", "single", "cascade"}
	// CascadeFaultTypes: cpu_hog и memory_leak в каскады не идут, на стенде они не доходят до gateway
	// (пилот 9 декабря, решение с Алижаном).
	CascadeFaultTypes = []string{"high_latency", "error_rate", "crash", "db_pool_exhaustion", "db_slow"}
)

// dbFaults нельзя включить в gateway: у него нет своей БД.
var dbFaults = map[string]bool{"db_pool_exhaustion": true, "db_slow": true}

// callers: кто вызывает сервис (gateway -> orders -> inventory/payments, gateway -> inventory).
var callers = map[string][]string{
	"orders":    {"gateway"},
	"inventory": {"orders", "gateway"},
	"payments":  {"orders"},
}

// Affected возвращает сервисы выше по цепочке вызовов, ближайшие первыми.
// inventory -> [orders gateway], payments -> [orders gateway], orders -> [gateway].
func Affected(service string) []string {
	out := []string{}
	seen := map[string]bool{service: true}
	queue := []string{service}
	for len(queue) > 0 {
		s := queue[0]
		queue = queue[1:]
		for _, c := range callers[s] {
			if !seen[c] {
				seen[c] = true
				out = append(out, c)
				queue = append(queue, c)
			}
		}
	}
	return out
}

// Duration: длительности фаз в СЕКУНДАХ.
type Duration struct {
	Warmup   int `yaml:"warmup" json:"warmup"`
	Fault    int `yaml:"fault" json:"fault"`
	Recovery int `yaml:"recovery" json:"recovery"`
}

type Load struct {
	RPS float64 `yaml:"rps" json:"rps"`
}

// Fault: service и type обязательны, все остальные ключи уходят в Params
// (например latency_ms: 1500), как в примере лидера.
type Fault struct {
	Service string         `yaml:"service"`
	Type    string         `yaml:"type"`
	Params  map[string]any `yaml:",inline"`
}

// GroundTruthOverride: необязательный блок, если ответ отличается от того,
// что runner выводит сам (root_cause = fault.service, affected = по графу).
type GroundTruthOverride struct {
	AffectedServices []string `yaml:"affected_services,omitempty"`
}

type Experiment struct {
	ID          string               `yaml:"id"`
	Split       string               `yaml:"split"`
	Fault       Fault                `yaml:"fault"`
	Load        *Load                `yaml:"load,omitempty"`
	Duration    *Duration            `yaml:"duration,omitempty"`
	GroundTruth *GroundTruthOverride `yaml:"ground_truth,omitempty"`
}

type Defaults struct {
	Load     Load     `yaml:"load"`
	Duration Duration `yaml:"duration"`
}

type File struct {
	Version     int          `yaml:"version"`
	Seed        int64        `yaml:"seed,omitempty"`
	Defaults    Defaults     `yaml:"defaults"`
	Experiments []Experiment `yaml:"experiments"`
}

// AffectedServices: из блока ground_truth, иначе по графу вызовов.
func (e Experiment) AffectedServices() []string {
	if e.GroundTruth != nil && e.GroundTruth.AffectedServices != nil {
		return e.GroundTruth.AffectedServices
	}
	return Affected(e.Fault.Service)
}

// Load читает YAML и подставляет defaults туда, где у эксперимента нет load/duration.
func LoadFile(path string) (*File, error) {
	b, err := os.ReadFile(path)
	if err != nil {
		return nil, err
	}
	var f File
	if err := yaml.Unmarshal(b, &f); err != nil {
		return nil, fmt.Errorf("%s: %w", path, err)
	}
	f.ApplyDefaults()
	return &f, nil
}

func (f *File) ApplyDefaults() {
	for i := range f.Experiments {
		e := &f.Experiments[i]
		if e.Load == nil {
			l := f.Defaults.Load
			e.Load = &l
		}
		if e.Duration == nil {
			d := f.Defaults.Duration
			e.Duration = &d
		}
		if e.Fault.Params == nil {
			e.Fault.Params = map[string]any{}
		}
	}
}

func (f *File) Save(path string, header string) error {
	b, err := yaml.Marshal(f)
	if err != nil {
		return err
	}
	return os.WriteFile(path, append([]byte(header), b...), 0o644)
}

func in(list []string, v string) bool {
	for _, x := range list {
		if x == v {
			return true
		}
	}
	return false
}

// Validate возвращает все найденные ошибки (пустой список = файл в порядке).
func (f *File) Validate() []error {
	var errs []error
	bad := func(id, format string, a ...any) {
		errs = append(errs, fmt.Errorf("%s: %s", id, fmt.Sprintf(format, a...)))
	}
	seen := map[string]bool{}
	for _, e := range f.Experiments {
		id := e.ID
		if id == "" {
			bad("?", "нет id")
			continue
		}
		if seen[id] {
			bad(id, "id повторяется")
		}
		seen[id] = true
		if !in(Splits, e.Split) {
			bad(id, "split %q, допустимо %v", e.Split, Splits)
		}
		if !in(Services, e.Fault.Service) {
			bad(id, "fault.service %q, допустимо %v", e.Fault.Service, Services)
		}
		if !in(FaultTypes, e.Fault.Type) {
			bad(id, "fault.type %q, допустимо %v", e.Fault.Type, FaultTypes)
		}
		if e.Fault.Service == "gateway" && dbFaults[e.Fault.Type] {
			bad(id, "у gateway нет БД, сбой %s невозможен", e.Fault.Type)
		}
		if e.Split == "cascade" && in(FaultTypes, e.Fault.Type) && !in(CascadeFaultTypes, e.Fault.Type) {
			bad(id, "сбой %s не используется в каскадах (не доходит до gateway), допустимо %v", e.Fault.Type, CascadeFaultTypes)
		}
		if e.Split == "cascade" && len(e.AffectedServices()) == 0 {
			bad(id, "каскад без пострадавших сервисов")
		}
		for _, a := range e.AffectedServices() {
			if !in(Services, a) || a == e.Fault.Service {
				bad(id, "affected_services: %q", a)
			}
		}
		if e.Load == nil || e.Load.RPS <= 0 {
			bad(id, "load.rps должен быть > 0")
		}
		if e.Duration == nil || e.Duration.Warmup <= 0 || e.Duration.Fault <= 0 || e.Duration.Recovery < 0 {
			bad(id, "duration: warmup и fault > 0, recovery >= 0 (в секундах)")
		}
	}
	return errs
}

// Counts: сколько экспериментов по split и по типу сбоя.
func (f *File) Counts() (bySplit, byType map[string]int) {
	bySplit, byType = map[string]int{}, map[string]int{}
	for _, e := range f.Experiments {
		bySplit[e.Split]++
		byType[e.Fault.Type]++
	}
	return
}

func SortedKeys(m map[string]int) []string {
	k := make([]string, 0, len(m))
	for x := range m {
		k = append(k, x)
	}
	sort.Strings(k)
	return k
}
