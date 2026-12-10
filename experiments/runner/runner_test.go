package runner

import (
	"bytes"
	"context"
	"encoding/json"
	"fmt"
	"io"
	"net"
	"os"
	"path/filepath"
	"strings"
	"sync"
	"testing"
	"time"

	"github.com/salikhP/incident-rca-agent/experiments/scenario"
	"github.com/salikhP/incident-rca-agent/experiments/stub"
)

func freeAddr(t *testing.T) string {
	ln, err := net.Listen("tcp", "127.0.0.1:0")
	if err != nil {
		t.Fatal(err)
	}
	defer ln.Close()
	return ln.Addr().String()
}

// testStand поднимает стенд-заглушку в процессе теста; crash = Kill/Start сервиса.
type testStand struct {
	svcs map[string]*stub.Service
	mu   sync.Mutex
	cmds []string
	logs map[string]*bytes.Buffer
}

func newTestStand(t *testing.T) (*testStand, *Config) {
	ts := &testStand{svcs: map[string]*stub.Service{}, logs: map[string]*bytes.Buffer{}}
	urls := map[string]string{}
	addrs := map[string]string{}
	for _, n := range scenario.Services {
		addrs[n] = freeAddr(t)
		urls[n] = "http://" + addrs[n]
	}
	opt := stub.DefaultOptions()
	opt.Calls = map[string]stub.CallPolicy{"inventory": {Timeout: 200 * time.Millisecond, Attempts: 2}, "payments": {Timeout: 200 * time.Millisecond, Attempts: 2}, "orders": {Timeout: 600 * time.Millisecond, Attempts: 1}}
	for _, n := range scenario.Services {
		ts.logs[n] = &bytes.Buffer{}
		ts.svcs[n] = stub.NewService(n, addrs[n], urls, opt, &syncWriter{w: ts.logs[n]})
		if err := ts.svcs[n].Start(); err != nil {
			t.Fatal(err)
		}
	}
	t.Cleanup(func() {
		for _, s := range ts.svcs {
			s.Kill()
		}
	})
	dir := t.TempDir()
	cfg := Defaults()
	cfg.Stand.Services = urls
	cfg.Fault.ExpiryMarginS = 1
	cfg.Load.TimeoutMs = 2000
	cfg.Output = OutputConfig{GroundTruthDir: filepath.Join(dir, "gt"), RunsDir: filepath.Join(dir, "runs")}
	return ts, cfg
}

type syncWriter struct {
	mu sync.Mutex
	w  io.Writer
}

func (s *syncWriter) Write(b []byte) (int, error) {
	s.mu.Lock()
	defer s.mu.Unlock()
	return s.w.Write(b)
}

func (ts *testStand) run(ctx context.Context, argv []string) error {
	ts.mu.Lock()
	ts.cmds = append(ts.cmds, strings.Join(argv, " "))
	ts.mu.Unlock()
	s := ts.svcs[argv[len(argv)-1]]
	switch argv[1] {
	case "kill":
		s.Kill()
	case "start":
		return s.Start()
	}
	return nil
}

func (ts *testStand) count(prefix string) int {
	ts.mu.Lock()
	defer ts.mu.Unlock()
	n := 0
	for _, c := range ts.cmds {
		if strings.HasPrefix(c, prefix) {
			n++
		}
	}
	return n
}

func newRunner(ts *testStand, cfg *Config) *Runner {
	return &Runner{Cfg: cfg, Stand: NewStand(cfg, ts.run), Log: &bytes.Buffer{}, Scale: 0.1}
}

func exp(id, split, svc, ft string, params map[string]any) scenario.Experiment {
	if params == nil {
		params = map[string]any{}
	}
	return scenario.Experiment{ID: id, Split: split,
		Fault:    scenario.Fault{Service: svc, Type: ft, Params: params},
		Load:     &scenario.Load{RPS: 100},
		Duration: &scenario.Duration{Warmup: 10, Fault: 10, Recovery: 5}}
}

func readGT(t *testing.T, cfg *Config, id string) scenario.GroundTruth {
	b, err := os.ReadFile(filepath.Join(cfg.Output.GroundTruthDir, id+".json"))
	if err != nil {
		t.Fatal(err)
	}
	var g scenario.GroundTruth
	if err := json.Unmarshal(b, &g); err != nil {
		t.Fatal(err)
	}
	return g
}

func ts(t *testing.T, s string) time.Time {
	v, err := time.Parse(scenario.TimeFormat, s)
	if err != nil {
		t.Fatal(err)
	}
	return v
}

// Все 7 типов сбоев: включаются, снимаются, видны на gateway, ground truth в порядке.
func TestAllFaultTypesOnStub(t *testing.T) {
	cases := []struct {
		svc, ft string
		params  map[string]any
	}{
		{"inventory", "high_latency", map[string]any{"latency_ms": 800}},
		{"inventory", "error_rate", map[string]any{"rate": 0.9, "status": 500}},
		{"payments", "crash", nil},
		{"orders", "db_pool_exhaustion", map[string]any{"held_conns": 10}},
		{"inventory", "db_slow", map[string]any{"latency_ms": 400}},
		{"orders", "cpu_hog", map[string]any{"cores": 1}},
		{"payments", "memory_leak", map[string]any{"rate_mb_per_s": 2}},
	}
	st, cfg := newTestStand(t)
	r := newRunner(st, cfg)
	for i, c := range cases {
		id := fmt.Sprintf("EXP-%03d", i+1)
		s := r.RunOne(context.Background(), exp(id, "single", c.svc, c.ft, c.params))
		if s.Status != "ok" {
			t.Fatalf("%s %s: %s", id, c.ft, s.Error)
		}
		g := readGT(t, cfg, id)
		w, fs, fe, re := ts(t, g.WarmupStart), ts(t, g.FaultStart), ts(t, g.FaultEnd), ts(t, g.RecoveryEnd)
		if !(w.Before(fs) && fs.Before(fe) && fe.Before(re)) || g.FaultType != c.ft || g.RootCauseService != c.svc {
			t.Errorf("%s: ground truth %+v", c.ft, g)
		}
		if d := fe.Sub(fs); d < 900*time.Millisecond || d > 1500*time.Millisecond {
			t.Errorf("%s: длительность сбоя %v, ждали ~1 с", c.ft, d)
		}
		// Сбой снят: на стенде ничего не активно, все сервисы живы.
		for _, n := range scenario.Services {
			if !st.svcs[n].Up() || len(st.svcs[n].Kit.List()) != 0 {
				t.Errorf("%s: после эксперимента %s не в норме", c.ft, n)
			}
		}
		// Эти сбои при таких параметрах должны дойти до gateway (cpu_hog и memory_leak в одном процессе теста слабые).
		if c.ft != "cpu_hog" && c.ft != "memory_leak" && !s.GatewayDegraded {
			t.Errorf("%s: gateway не пострадал: %+v", c.ft, s.Phases)
		}
	}
	if st.count("docker kill payments") != 1 || st.count("docker start") < 4*len(cases) {
		t.Errorf("команды docker: %v", st.cmds)
	}
}

func TestInjectFailureWritesNoGroundTruth(t *testing.T) {
	st, cfg := newTestStand(t)
	r := newRunner(st, cfg)
	// db_slow в gateway: у gateway нет БД, Fault API ответит 400.
	s := r.RunOne(context.Background(), exp("EXP-100", "single", "gateway", "db_slow", map[string]any{"latency_ms": 100}))
	if s.Status != "failed" || !strings.Contains(s.Error, "400") {
		t.Errorf("ждали ошибку 400: %+v", s)
	}
	if _, err := os.Stat(filepath.Join(cfg.Output.GroundTruthDir, "EXP-100.json")); err == nil {
		t.Error("ground truth записан для упавшего эксперимента")
	}
}

func TestCancelDuringFaultStillClears(t *testing.T) {
	st, cfg := newTestStand(t)
	r := newRunner(st, cfg)
	e := exp("EXP-101", "single", "orders", "error_rate", map[string]any{"rate": 0.5})
	e.Duration.Fault = 100
	ctx, cancel := context.WithCancel(context.Background())
	go func() { time.Sleep(1500 * time.Millisecond); cancel() }()
	if s := r.RunOne(ctx, e); s.Status != "failed" {
		t.Errorf("ждали failed: %+v", s)
	}
	if n := len(st.svcs["orders"].Kit.List()); n != 0 {
		t.Errorf("сбой не снят после отмены: %d активных", n)
	}
}

func TestOOMKilledServiceIsRestarted(t *testing.T) {
	st, cfg := newTestStand(t)
	r := newRunner(st, cfg)
	// Имитация OOM-kill: сервис умирает посреди memory_leak.
	go func() { time.Sleep(1500 * time.Millisecond); st.svcs["payments"].Kill() }()
	s := r.RunOne(context.Background(), exp("EXP-102", "single", "payments", "memory_leak", map[string]any{"rate_mb_per_s": 1}))
	if s.Status != "ok" || s.Note != "oom_killed" || !st.svcs["payments"].Up() {
		t.Errorf("ждали ok + oom_killed и поднятый сервис: %+v", s)
	}
}

func TestStandNotReady(t *testing.T) {
	st, cfg := newTestStand(t)
	r := newRunner(st, cfg)
	cfg.Stand.Services["payments"] = "http://" + freeAddr(t) // никто не слушает
	cfg.Stand.ReadyTimeoutS = 3
	s := r.RunOne(context.Background(), exp("EXP-103", "single", "orders", "cpu_hog", nil))
	if s.Status != "failed" || !strings.Contains(s.Error, "payments") {
		t.Errorf("ждали ошибку про payments: %+v", s)
	}
}

func TestRunAllResumeAndOnly(t *testing.T) {
	st, cfg := newTestStand(t)
	r := newRunner(st, cfg)
	exps := []scenario.Experiment{
		exp("EXP-010", "single", "orders", "cpu_hog", nil),
		exp("EXP-011", "single", "inventory", "db_slow", map[string]any{"latency_ms": 50}),
		exp("EXP-012", "single", "payments", "error_rate", map[string]any{"rate": 0.3}),
	}
	for _, e := range exps {
		e.Duration.Warmup, e.Duration.Fault, e.Duration.Recovery = 3, 3, 1
	}
	ok, failed, err := r.RunAll(context.Background(), exps, Options{Only: map[string]bool{"EXP-011": true}})
	if ok != 1 || failed != 0 || err != nil {
		t.Fatalf("only: %d %d %v", ok, failed, err)
	}
	ok, _, _ = r.RunAll(context.Background(), exps, Options{Resume: true})
	if ok != 2 {
		t.Errorf("resume: запущено %d, ждали 2", ok)
	}
}

func TestLoadGenFollowsGatewayAPI(t *testing.T) {
	st, cfg := newTestStand(t)
	_ = st
	lg := &LoadGen{BaseURL: cfg.Stand.Services["gateway"], Cfg: cfg.Load, RPS: 200, Seed: 1}
	ctx, cancel := context.WithTimeout(context.Background(), 1500*time.Millisecond)
	defer cancel()
	lg.Run(ctx)
	res, _ := lg.Results()
	by := map[string]map[int]int{}
	for _, r := range res {
		if by[r.Route] == nil {
			by[r.Route] = map[int]int{}
		}
		by[r.Route][r.Status]++
	}
	if by["/api/products/{product_id}"][200] == 0 || by["/api/orders"][201] == 0 || by["/api/orders/{order_id}"][200] == 0 {
		t.Errorf("не все маршруты отвечают успехом: %v", by)
	}
	for route, codes := range by {
		for code := range codes {
			if code >= 400 {
				t.Errorf("%s: код %d без сбоя (ID вне seed?)", route, code)
			}
		}
	}
}

func TestReadConfigRelativePaths(t *testing.T) {
	dir := t.TempDir()
	p := filepath.Join(dir, "runner.yaml")
	os.WriteFile(p, []byte("output:\n  ground_truth_dir: ../gt\n"), 0o644)
	c, err := ReadConfig(p)
	if err != nil {
		t.Fatal(err)
	}
	if c.Output.GroundTruthDir != filepath.Join(filepath.Dir(dir), "gt") || c.Stand.ReadyPath != "/health/ready" ||
		c.Fault.FaultsPath != "/internal/faults" || c.Stand.Services["payments"] != "http://localhost:8083" {
		t.Errorf("%+v", c)
	}
}

func TestShippedConfigs(t *testing.T) {
	for _, p := range []string{"../config/runner.yaml", "../config/runner_stub_local.yaml"} {
		c, err := ReadConfig(p)
		if err != nil {
			t.Fatal(err)
		}
		if len(c.Stand.Services) != 4 {
			t.Errorf("%s: %+v", p, c.Stand)
		}
	}
}
