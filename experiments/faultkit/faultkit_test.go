package faultkit

import (
	"context"
	"encoding/json"
	"net/http"
	"net/http/httptest"
	"strings"
	"testing"
	"time"
)

func do(h http.Handler, method, path, body string) *httptest.ResponseRecorder {
	rec := httptest.NewRecorder()
	h.ServeHTTP(rec, httptest.NewRequest(method, path, strings.NewReader(body)))
	return rec
}

func app() http.Handler {
	return http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) { w.Write([]byte("ok")) })
}

func timed(h http.Handler, path string) (int, time.Duration) {
	start := time.Now()
	rec := do(h, "GET", path, "")
	return rec.Code, time.Since(start)
}

func TestFaultAPIContract(t *testing.T) {
	k := New("inventory")
	api := k.Handler()
	rec := do(api, "POST", "/internal/faults", `{"fault_id":"EXP-001-f1","type":"high_latency","params":{"latency_ms":150},"duration_s":60}`)
	if rec.Code != 201 {
		t.Fatalf("POST: %d %s", rec.Code, rec.Body)
	}
	var f Fault
	json.Unmarshal(rec.Body.Bytes(), &f)
	st, err1 := time.Parse(TimeFormat, f.StartedAt)
	ex, err2 := time.Parse(TimeFormat, f.ExpiresAt)
	if f.FaultID != "EXP-001-f1" || err1 != nil || err2 != nil || ex.Sub(st) != 60*time.Second {
		t.Errorf("ответ POST: %+v", f)
	}
	if rec := do(api, "POST", "/internal/faults", `{"type":"high_latency","params":{"latency_ms":5},"duration_s":5}`); rec.Code != 409 {
		t.Errorf("второй сбой того же типа: %d, ждали 409", rec.Code)
	}
	if rec := do(api, "POST", "/internal/faults", `{"type":"cpu_hog","params":{"cores":1},"duration_s":5}`); rec.Code != 201 {
		t.Errorf("сбой другого типа можно совмещать: %d", rec.Code)
	}
	var list []Fault
	json.Unmarshal(do(api, "GET", "/internal/faults", "").Body.Bytes(), &list)
	if len(list) != 2 {
		t.Errorf("GET: %d сбоев, ждали 2", len(list))
	}
	if rec := do(api, "DELETE", "/internal/faults/nope", ""); rec.Code != 404 {
		t.Errorf("DELETE чужого id: %d", rec.Code)
	}
	if rec := do(api, "DELETE", "/internal/faults/EXP-001-f1", ""); rec.Code != 204 {
		t.Errorf("DELETE по id: %d", rec.Code)
	}
	if rec := do(api, "DELETE", "/internal/faults", ""); rec.Code != 204 || len(k.List()) != 0 {
		t.Errorf("DELETE всех: %d, осталось %d", rec.Code, len(k.List()))
	}
	for _, body := range []string{
		`{"type":"boom","duration_s":5}`,
		`{"type":"high_latency","params":{"latency_ms":100}}`, // нет duration_s
		`{"type":"error_rate","params":{"rate":2},"duration_s":5}`,
		`{"type":"error_rate","params":{"rate":0.5,"status":418},"duration_s":5}`,
		`{"type":"db_slow","params":{"latency_ms":100},"duration_s":5}`, // у сервиса без Acquire нет БД
		`{"type":"crash","duration_s":5}`,                               // crash только через docker
		`nope`,
	} {
		if rec := do(api, "POST", "/internal/faults", body); rec.Code != 400 {
			t.Errorf("%s: код %d, ждали 400", body, rec.Code)
		}
	}
}

func TestHighLatencySkipsInternalPaths(t *testing.T) {
	k := New("inventory")
	h := k.Middleware(app())
	k.Inject(Request{Type: HighLatency, Params: map[string]any{"latency_ms": 150.0}, DurationS: 60})
	if _, d := timed(h, "/v1/products/1"); d < 130*time.Millisecond {
		t.Errorf("задержка %v, ждали ~150ms", d)
	}
	for _, p := range []string{"/health/ready", "/internal/reset", "/metrics"} {
		if _, d := timed(h, p); d > 50*time.Millisecond {
			t.Errorf("%s не должен тормозить: %v", p, d)
		}
	}
	k.ClearAll()
	if _, d := timed(h, "/v1/products/1"); d > 50*time.Millisecond {
		t.Errorf("после снятия задержка осталась: %v", d)
	}
}

func TestErrorRateLooksOrdinary(t *testing.T) {
	k := New("payments")
	h := k.Middleware(app())
	k.Inject(Request{Type: ErrorRate, Params: map[string]any{"rate": 0.5}, DurationS: 60})
	bad := 0
	for i := 0; i < 2000; i++ {
		if c, _ := timed(h, "/v1/charges"); c == 500 {
			bad++
		}
	}
	if bad < 850 || bad > 1150 {
		t.Errorf("500 в %d из 2000, ждали ~1000", bad)
	}
	k.ClearAll()
	k.Inject(Request{Type: ErrorRate, Params: map[string]any{"rate": 1.0}, DurationS: 60})
	body := do(h, "GET", "/v1/charges", "").Body.String()
	if !strings.Contains(body, `"code":"internal"`) || strings.Contains(strings.ToLower(body), "fault") {
		t.Errorf("тело ошибки выдаёт сбой: %s", body)
	}
}

func TestDBFaults(t *testing.T) {
	pool := make(chan struct{}, 10)
	k := New("orders")
	k.Acquire = func(ctx context.Context) (func(), error) {
		select {
		case pool <- struct{}{}:
			return func() { <-pool }, nil
		case <-ctx.Done():
			return nil, ctx.Err()
		}
	}
	if _, err := k.Inject(Request{Type: DBPoolExhaustion, Params: map[string]any{"held_conns": 9.0}, DurationS: 60}); err != nil {
		t.Fatal(err)
	}
	if len(pool) != 9 || k.Held() != 9 {
		t.Errorf("занято %d, ждали 9", len(pool))
	}
	k.ClearAll()
	if len(pool) != 0 {
		t.Errorf("после снятия занято %d", len(pool))
	}
	k.Inject(Request{Type: DBSlow, Params: map[string]any{"latency_ms": 100.0}, DurationS: 60})
	start := time.Now()
	if err := k.BeforeQuery(context.Background()); err != nil || time.Since(start) < 80*time.Millisecond {
		t.Errorf("db_slow не тормозит: %v", time.Since(start))
	}
}

func TestCPUAndMemory(t *testing.T) {
	k := New("orders")
	started, stopped := make(chan struct{}, 4), make(chan struct{}, 4)
	k.CPUWork = func(stop <-chan struct{}) { started <- struct{}{}; <-stop; stopped <- struct{}{} }
	k.Inject(Request{Type: CPUHog, Params: map[string]any{"cores": 2.0}, DurationS: 60})
	<-started
	<-started
	k.Inject(Request{Type: MemoryLeak, Params: map[string]any{"rate_mb_per_s": 50.0}, DurationS: 60})
	time.Sleep(350 * time.Millisecond)
	if k.LeakMB() < 10 {
		t.Errorf("утекло %d МБ, ждали ~15", k.LeakMB())
	}
	k.ClearAll()
	if len(stopped) != 2 || k.LeakMB() != 0 {
		t.Errorf("не всё снято: горутин %d, память %d МБ", len(stopped), k.LeakMB())
	}
}

func TestMemoryLeakStopsAtMaxMB(t *testing.T) {
	k := New("payments")
	k.Inject(Request{Type: MemoryLeak, Params: map[string]any{"rate_mb_per_s": 100.0, "max_mb": 20.0}, DurationS: 60})
	time.Sleep(500 * time.Millisecond)
	if mb := k.LeakMB(); mb != 20 {
		t.Errorf("утекло %d МБ, ждали ровно 20 (max_mb)", mb)
	}
	k.ClearAll()
}

func TestAutoExpire(t *testing.T) {
	k := New("orders")
	k.Inject(Request{Type: CPUHog, Params: map[string]any{"cores": 1.0}, DurationS: 0.1})
	time.Sleep(250 * time.Millisecond)
	if len(k.List()) != 0 {
		t.Error("сбой не снялся сам по duration_s")
	}
}
