// Package faultkit: Fault API из контракта Testbed v0 (POST/GET/DELETE /internal/faults)
// и 6 сбоев внутри сервиса. Используется стендом-заглушкой; Алижан может взять его
// в настоящий стенд, если удобно (файл без внешних зависимостей).
//
//	kit := faultkit.New("orders")
//	kit.Acquire = ...                               // для db_pool_exhaustion
//	mux.Handle("/internal/faults", kit.Handler())   // и "/internal/faults/" (DELETE по id)
//	handler := kit.Middleware(app)                  // high_latency, error_rate
//	kit.BeforeQuery(ctx)                            // перед каждым запросом в БД: db_slow
//
// crash в Fault API не входит: его делает Fault Injector через docker kill / docker start.
package faultkit

import (
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"math/rand"
	"net/http"
	"runtime"
	"runtime/debug"
	"sort"
	"strings"
	"sync"
	"sync/atomic"
	"time"
)

const (
	HighLatency      = "high_latency"
	ErrorRate        = "error_rate"
	DBPoolExhaustion = "db_pool_exhaustion"
	DBSlow           = "db_slow"
	CPUHog           = "cpu_hog"
	MemoryLeak       = "memory_leak"
)

// Types: что включается через Fault API (crash делается через docker).
var Types = []string{HighLatency, ErrorRate, DBPoolExhaustion, DBSlow, CPUHog, MemoryLeak}

const TimeFormat = "2006-01-02T15:04:05.000Z"

// Request: тело POST /internal/faults.
type Request struct {
	FaultID   string         `json:"fault_id"`
	Type      string         `json:"type"`
	Params    map[string]any `json:"params"`
	DurationS float64        `json:"duration_s"`
}

// Fault: ответ POST и элемент списка GET.
type Fault struct {
	FaultID   string         `json:"fault_id"`
	Type      string         `json:"type"`
	Params    map[string]any `json:"params,omitempty"`
	StartedAt string         `json:"started_at"`
	ExpiresAt string         `json:"expires_at"`
}

type active struct {
	Fault
	stop  chan struct{}
	done  sync.WaitGroup
	timer *time.Timer
}

var (
	ErrConflict = errors.New("fault of this type is already active")
	ErrNotFound = errors.New("no such fault")
)

type Kit struct {
	Service string
	// Acquire занимает одно соединение пула БД и возвращает функцию возврата (nil = у сервиса нет БД).
	Acquire func(ctx context.Context) (release func(), err error)
	// CPUWork: работа одной горутины cpu_hog (по умолчанию крутит CPU).
	CPUWork func(stop <-chan struct{})

	mu     sync.Mutex
	faults map[string]*active // по типу
	rngMu  sync.Mutex
	rng    *rand.Rand
	held   atomic.Int32
	leakMu sync.Mutex
	leak   [][]byte
	leakMB atomic.Int32
}

func New(service string) *Kit {
	return &Kit{Service: service, CPUWork: Spin, faults: map[string]*active{},
		rng: rand.New(rand.NewSource(time.Now().UnixNano()))}
}

// Spin грузит одно ядро, пока не закроют stop.
func Spin(stop <-chan struct{}) {
	runtime.LockOSThread()
	defer runtime.UnlockOSThread()
	x := 0
	for {
		for i := 0; i < 200_000; i++ {
			x += i * i
		}
		select {
		case <-stop:
			_ = x
			return
		default:
		}
	}
}

func num(p map[string]any, key string, def float64) float64 {
	switch v := p[key].(type) {
	case float64:
		return v
	case int:
		return float64(v)
	case int64:
		return float64(v)
	}
	return def
}

func (k *Kit) rand() float64 {
	k.rngMu.Lock()
	defer k.rngMu.Unlock()
	return k.rng.Float64()
}

func (k *Kit) get(typ string) (map[string]any, bool) {
	k.mu.Lock()
	defer k.mu.Unlock()
	a, ok := k.faults[typ]
	if !ok {
		return nil, false
	}
	return a.Params, true
}

func validate(r Request, hasDB bool) error {
	p := r.Params
	if r.DurationS <= 0 {
		return errors.New("duration_s is required and must be > 0")
	}
	switch r.Type {
	case HighLatency:
		if num(p, "latency_ms", 0) <= 0 {
			return errors.New("latency_ms must be > 0")
		}
		if v := num(p, "probability", 1); v < 0 || v > 1 {
			return errors.New("probability must be in [0, 1]")
		}
	case ErrorRate:
		if v := num(p, "rate", -1); v <= 0 || v > 1 {
			return errors.New("rate must be in (0, 1]")
		}
		if s := num(p, "status", 500); s != 500 && s != 503 {
			return errors.New("status must be 500 or 503")
		}
	case DBSlow, DBPoolExhaustion:
		if !hasDB {
			return errors.New("service has no database")
		}
		if r.Type == DBSlow && num(p, "latency_ms", 0) <= 0 {
			return errors.New("latency_ms must be > 0")
		}
		if r.Type == DBPoolExhaustion {
			if n := num(p, "held_conns", 9); n < 1 || n > 10 {
				return errors.New("held_conns must be in 1..10")
			}
		}
	case CPUHog:
		if num(p, "cores", 1) < 1 {
			return errors.New("cores must be >= 1")
		}
	case MemoryLeak:
		if num(p, "rate_mb_per_s", 2) <= 0 {
			return errors.New("rate_mb_per_s must be > 0")
		}
		if num(p, "max_mb", 150) <= 0 {
			return errors.New("max_mb must be > 0")
		}
	default:
		return fmt.Errorf("unknown fault type %q (supported: %s)", r.Type, strings.Join(Types, ", "))
	}
	return nil
}

// Inject включает сбой. Возвращает фактическое время включения (started_at).
func (k *Kit) Inject(r Request) (Fault, error) {
	if r.Params == nil {
		r.Params = map[string]any{}
	}
	if err := validate(r, k.Acquire != nil); err != nil {
		return Fault{}, err
	}
	k.mu.Lock()
	if _, busy := k.faults[r.Type]; busy {
		k.mu.Unlock()
		return Fault{}, ErrConflict
	}
	a := &active{stop: make(chan struct{})}
	k.faults[r.Type] = a // бронь типа на время запуска
	k.mu.Unlock()

	if err := k.start(a, r); err != nil {
		k.mu.Lock()
		delete(k.faults, r.Type)
		k.mu.Unlock()
		return Fault{}, err
	}
	if r.FaultID == "" {
		r.FaultID = fmt.Sprintf("%s-%d", r.Type, time.Now().UnixNano())
	}
	now := time.Now().UTC()
	dur := time.Duration(r.DurationS * float64(time.Second))
	k.mu.Lock()
	a.Fault = Fault{FaultID: r.FaultID, Type: r.Type, Params: r.Params,
		StartedAt: now.Format(TimeFormat), ExpiresAt: now.Add(dur).Format(TimeFormat)}
	a.timer = time.AfterFunc(dur, func() { k.remove(a) })
	k.mu.Unlock()
	return a.Fault, nil
}

func (k *Kit) start(a *active, r Request) error {
	p := r.Params
	switch r.Type {
	case DBPoolExhaustion:
		n := int(num(p, "held_conns", 9))
		got := make(chan error, n)
		for i := 0; i < n; i++ {
			a.done.Add(1)
			go func() {
				defer a.done.Done()
				ctx, cancel := context.WithTimeout(context.Background(), 5*time.Second)
				release, err := k.Acquire(ctx)
				cancel()
				got <- err
				if err != nil {
					return
				}
				k.held.Add(1)
				<-a.stop
				release()
				k.held.Add(-1)
			}()
		}
		for i := 0; i < n; i++ {
			if err := <-got; err != nil {
				close(a.stop)
				a.done.Wait()
				return fmt.Errorf("could not hold connection: %w", err)
			}
		}
	case CPUHog:
		for i := 0; i < int(num(p, "cores", 1)); i++ {
			a.done.Add(1)
			go func() { defer a.done.Done(); k.CPUWork(a.stop) }()
		}
	case MemoryLeak:
		rate := num(p, "rate_mb_per_s", 2)
		maxMB := int32(num(p, "max_mb", 150)) // дальше не растёт: без OOM, след через GC и latency
		a.done.Add(1)
		go func() {
			defer a.done.Done()
			t := time.NewTicker(100 * time.Millisecond)
			defer t.Stop()
			acc := 0.0
			for {
				select {
				case <-a.stop:
					return
				case <-t.C:
				}
				for acc += rate / 10; acc >= 1 && k.leakMB.Load() < maxMB; acc-- {
					b := make([]byte, 1<<20)
					for i := 0; i < len(b); i += 4096 {
						b[i] = 1 // трогаем страницы, чтобы рос RSS
					}
					k.leakMu.Lock()
					k.leak = append(k.leak, b)
					k.leakMu.Unlock()
					k.leakMB.Add(1)
				}
			}
		}()
	}
	return nil
}

func (k *Kit) remove(a *active) {
	k.mu.Lock()
	if k.faults[a.Type] != a {
		k.mu.Unlock()
		return
	}
	delete(k.faults, a.Type)
	k.mu.Unlock()
	if a.timer != nil {
		a.timer.Stop()
	}
	close(a.stop)
	a.done.Wait()
	if a.Type == MemoryLeak {
		k.leakMu.Lock()
		k.leak = nil
		k.leakMu.Unlock()
		k.leakMB.Store(0)
		debug.FreeOSMemory()
	}
}

// Delete снимает сбой по fault_id.
func (k *Kit) Delete(id string) error {
	k.mu.Lock()
	var found *active
	for _, a := range k.faults {
		if a.FaultID == id {
			found = a
		}
	}
	k.mu.Unlock()
	if found == nil {
		return ErrNotFound
	}
	k.remove(found)
	return nil
}

// ClearAll снимает все сбои (DELETE /internal/faults и reset).
func (k *Kit) ClearAll() {
	k.mu.Lock()
	all := make([]*active, 0, len(k.faults))
	for _, a := range k.faults {
		all = append(all, a)
	}
	k.mu.Unlock()
	for _, a := range all {
		k.remove(a)
	}
}

func (k *Kit) List() []Fault {
	k.mu.Lock()
	defer k.mu.Unlock()
	out := []Fault{}
	for _, a := range k.faults {
		if a.FaultID != "" {
			out = append(out, a.Fault)
		}
	}
	sort.Slice(out, func(i, j int) bool { return out[i].StartedAt < out[j].StartedAt })
	return out
}

func (k *Kit) Held() int   { return int(k.held.Load()) }
func (k *Kit) LeakMB() int { return int(k.leakMB.Load()) }

func writeJSON(w http.ResponseWriter, code int, v any) {
	w.Header().Set("Content-Type", "application/json")
	w.WriteHeader(code)
	json.NewEncoder(w).Encode(v)
}

func apiError(w http.ResponseWriter, code int, c, msg string) {
	writeJSON(w, code, map[string]any{"error": map[string]string{"code": c, "message": msg}})
}

// Handler обслуживает /internal/faults и /internal/faults/{fault_id}.
func (k *Kit) Handler() http.Handler {
	return http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		id := strings.Trim(strings.TrimPrefix(r.URL.Path, "/internal/faults"), "/")
		switch {
		case r.Method == http.MethodPost && id == "":
			var req Request
			if err := json.NewDecoder(r.Body).Decode(&req); err != nil {
				apiError(w, 400, "bad_request", "invalid json")
				return
			}
			f, err := k.Inject(req)
			switch {
			case errors.Is(err, ErrConflict):
				apiError(w, 409, "conflict", err.Error())
			case err != nil:
				apiError(w, 400, "bad_request", err.Error())
			default:
				writeJSON(w, 201, f)
			}
		case r.Method == http.MethodGet && id == "":
			writeJSON(w, 200, k.List())
		case r.Method == http.MethodDelete && id == "":
			k.ClearAll()
			w.WriteHeader(204)
		case r.Method == http.MethodDelete:
			if err := k.Delete(id); err != nil {
				apiError(w, 404, "not_found", err.Error())
				return
			}
			w.WriteHeader(204)
		default:
			apiError(w, 405, "bad_request", "method not allowed")
		}
	})
}

// Skip: на эти пути сбои не действуют (контракт: /internal/*, /health/*, /metrics).
func Skip(path string) bool {
	return strings.HasPrefix(path, "/internal/") || strings.HasPrefix(path, "/health/") || path == "/metrics"
}

// Middleware: high_latency (задержка перед обработкой) и error_rate (сразу ошибка).
// Ответ ошибки обычный: {"error":{"code":"internal","message":"internal error"}}.
func (k *Kit) Middleware(next http.Handler) http.Handler {
	return http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		if Skip(r.URL.Path) {
			next.ServeHTTP(w, r)
			return
		}
		if p, ok := k.get(HighLatency); ok && k.rand() < num(p, "probability", 1) {
			d := num(p, "latency_ms", 0) + num(p, "jitter_ms", 0)*(2*k.rand()-1)
			select {
			case <-time.After(time.Duration(d * float64(time.Millisecond))):
			case <-r.Context().Done():
				return
			}
		}
		if p, ok := k.get(ErrorRate); ok && k.rand() < num(p, "rate", 0) {
			status := int(num(p, "status", 500))
			code, msg := "internal", "internal error"
			if status == 503 {
				code, msg = "unavailable", "service unavailable"
			}
			writeJSON(w, status, map[string]any{"error": map[string]string{
				"code": code, "message": msg, "request_id": r.Header.Get("X-Request-ID")}})
			return
		}
		next.ServeHTTP(w, r)
	})
}

// BeforeQuery вызывать перед каждым запросом в БД, уже держа соединение (db_slow).
func (k *Kit) BeforeQuery(ctx context.Context) error {
	p, ok := k.get(DBSlow)
	if !ok {
		return nil
	}
	select {
	case <-time.After(time.Duration(num(p, "latency_ms", 0) * float64(time.Millisecond))):
		return nil
	case <-ctx.Done():
		return ctx.Err()
	}
}
