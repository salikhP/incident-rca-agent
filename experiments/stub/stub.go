// Package stub: стенд-заглушка по контракту Testbed v0 (Алижан), чтобы проверить
// runner, сбои и collector до появления настоящего стенда.
//
// Как в контракте: 4 сервиса (gateway 8080 -> orders 8081 -> inventory 8082 / payments 8083,
// gateway -> inventory), Gateway API, Fault API (/internal/faults), /internal/reset,
// /health/live и /health/ready, X-Request-ID и X-Caller, JSONL-логи по схеме, /metrics.
// Упрощение: вместо PostgreSQL пул из 10 «соединений» и короткий sleep на запрос;
// товары и пользователи из seed не хранятся, а проверяются по диапазону ID.
package stub

import (
	"bytes"
	"context"
	"crypto/rand"
	"encoding/binary"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	mrand "math/rand"
	"net"
	"net/http"
	"strconv"
	"strings"
	"sync"
	"time"

	"github.com/salikhP/incident-rca-agent/experiments/faultkit"
)

const (
	Products = 1000
	Users    = 500
	PoolSize = 10
)

// CallPolicy: таймаут на попытку и число попыток вызова соседа (контракт Testbed, Алижан).
type CallPolicy struct {
	Timeout  time.Duration
	Attempts int
}

type Options struct {
	PoolTimeout  time.Duration // ожидание соединения из пула, дольше = pool_timeout
	QueryTimeout time.Duration // таймаут запроса к БД
	// Политика по цели вызова: к inventory и payments 1 с x 2 попытки, к orders 5 с без ретраев.
	Calls   map[string]CallPolicy
	Backoff time.Duration // пауза перед повтором
	Version string
}

func DefaultOptions() Options {
	return Options{
		PoolTimeout:  500 * time.Millisecond,
		QueryTimeout: 1000 * time.Millisecond,
		Calls: map[string]CallPolicy{
			"inventory": {Timeout: time.Second, Attempts: 2},
			"payments":  {Timeout: time.Second, Attempts: 2},
			"orders":    {Timeout: 5 * time.Second, Attempts: 1},
		},
		Backoff: 100 * time.Millisecond,
		Version: "stub-0.3",
	}
}

type Service struct {
	Name string
	Addr string            // host:port для прослушивания
	Deps map[string]string // имя -> base URL
	Kit  *faultkit.Kit
	Opt  Options
	Log  io.Writer

	logMu sync.Mutex
	pool  chan struct{}
	rngMu sync.Mutex
	rng   *mrand.Rand
	cli   *http.Client
	m     *metrics

	ordMu  sync.Mutex
	orders map[string]map[string]any

	srvMu sync.Mutex
	srv   *http.Server
	ln    net.Listener
	up    bool
}

func HasDB(name string) bool { return name != "gateway" }

func NewService(name, addr string, deps map[string]string, opt Options, log io.Writer) *Service {
	s := &Service{Name: name, Addr: addr, Deps: deps, Opt: opt, Log: log, Kit: faultkit.New(name),
		pool: make(chan struct{}, PoolSize), rng: mrand.New(mrand.NewSource(time.Now().UnixNano())),
		cli: &http.Client{Transport: &http.Transport{MaxIdleConnsPerHost: 200}}, m: newMetrics(),
		orders: map[string]map[string]any{}}
	if HasDB(name) {
		s.Kit.Acquire = s.acquire
	}
	return s
}

func (s *Service) acquire(ctx context.Context) (func(), error) {
	select {
	case s.pool <- struct{}{}:
		return func() { <-s.pool }, nil
	case <-ctx.Done():
		return nil, ctx.Err()
	}
}

func (s *Service) rand() float64 {
	s.rngMu.Lock()
	defer s.rngMu.Unlock()
	return s.rng.Float64()
}

func ms(d time.Duration) float64 { return float64(d.Microseconds()) / 1000 }

func (s *Service) write(row map[string]any) {
	row["ts"] = time.Now().UTC().Format("2006-01-02T15:04:05.000Z")
	row["service"] = s.Name
	if _, ok := row["request_id"]; !ok {
		row["request_id"] = nil
	}
	b, _ := json.Marshal(row)
	s.logMu.Lock()
	s.Log.Write(append(b, '\n'))
	s.logMu.Unlock()
}

// uuid7: request_id как у Gateway (UUIDv7).
func uuid7() string {
	var b [16]byte
	rand.Read(b[:])
	binary.BigEndian.PutUint64(b[:8], uint64(time.Now().UnixMilli())<<16|uint64(b[6])<<8|uint64(b[7]))
	b[6] = (b[6] & 0x0f) | 0x70
	b[8] = (b[8] & 0x3f) | 0x80
	return fmt.Sprintf("%x-%x-%x-%x-%x", b[0:4], b[4:6], b[6:8], b[8:10], b[10:16])
}

// --- БД ---------------------------------------------------------------------

var errPool = errors.New("pool timeout")

func (s *Service) db(ctx context.Context, rid, op, table string) error {
	start := time.Now()
	row := map[string]any{"level": "info", "event": "db_query", "request_id": rid, "op": op, "table": table}
	actx, cancel := context.WithTimeout(ctx, s.Opt.PoolTimeout)
	release, err := s.acquire(actx)
	cancel()
	wait := time.Since(start)
	s.m.poolWait.Add(wait.Seconds())
	row["pool_wait_ms"] = ms(wait)
	if err != nil {
		row["level"], row["outcome"], row["error"], row["msg"] = "error", "pool_timeout", "timeout acquiring connection from pool", "db query failed"
		row["latency_ms"] = 0.0
		s.write(row)
		s.m.inc("db_queries_total", map[string]string{"op": op, "outcome": "pool_timeout"})
		return errPool
	}
	defer release()
	q := time.Now()
	qctx, qcancel := context.WithTimeout(ctx, s.Opt.QueryTimeout)
	defer qcancel()
	ctx = qctx
	err = s.Kit.BeforeQuery(ctx) // db_slow держит соединение всё время задержки
	if err == nil {
		select {
		case <-time.After(time.Duration((0.5 + 2*s.rand()) * float64(time.Millisecond))):
		case <-ctx.Done():
			err = ctx.Err()
		}
	}
	lat := time.Since(q)
	row["latency_ms"] = ms(lat)
	outcome := "ok"
	if err != nil {
		outcome = "timeout"
		row["level"], row["error"], row["msg"] = "error", "query timeout", "db query failed"
	} else {
		row["msg"] = "db query"
	}
	row["outcome"] = outcome
	s.write(row)
	s.m.inc("db_queries_total", map[string]string{"op": op, "outcome": outcome})
	s.m.observe("db_query_duration_seconds", map[string]string{"op": op}, lat.Seconds())
	return err
}

// --- вызовы соседей -----------------------------------------------------------

type upstreamErr struct {
	status int
	code   string
}

// call: исходящий вызов с таймаутом и ретраями (тот же request_id).
func (s *Service) call(ctx context.Context, rid, target, method, route, path string, body []byte) (int, []byte, *upstreamErr) {
	pol := s.Opt.Calls[target]
	if pol.Timeout == 0 {
		pol = CallPolicy{Timeout: time.Second, Attempts: 1}
	}
	var ue *upstreamErr
	for attempt := 1; attempt <= pol.Attempts; attempt++ {
		if attempt > 1 {
			select {
			case <-time.After(s.Opt.Backoff):
			case <-ctx.Done():
			}
		}
		start := time.Now()
		cctx, cancel := context.WithTimeout(ctx, pol.Timeout)
		req, _ := http.NewRequestWithContext(cctx, method, s.Deps[target]+path, bytes.NewReader(body))
		req.Header.Set("X-Request-ID", rid)
		req.Header.Set("X-Caller", s.Name)
		if body != nil {
			req.Header.Set("Content-Type", "application/json")
		}
		resp, err := s.cli.Do(req)
		status, outcome, errText := 0, "ok", ""
		var rb []byte
		if err != nil {
			switch {
			case cctx.Err() != nil:
				outcome, errText, ue = "timeout", "context deadline exceeded", &upstreamErr{504, "upstream_timeout"}
			case strings.Contains(err.Error(), "refused"):
				outcome, errText, ue = "conn_refused", "connection refused", &upstreamErr{503, "upstream_unavailable"}
			default:
				outcome, errText, ue = "conn_reset", "connection reset by peer", &upstreamErr{502, "upstream_error"}
			}
		} else {
			status = resp.StatusCode
			rb, _ = io.ReadAll(resp.Body)
			resp.Body.Close()
			if status >= 500 {
				outcome, errText, ue = "http_error", fmt.Sprintf("upstream returned %d", status), &upstreamErr{502, "upstream_error"}
			}
		}
		cancel()
		lat := time.Since(start)
		s.m.inc("upstream_requests_total", map[string]string{"target": target, "outcome": outcome})
		s.m.observe("upstream_request_duration_seconds", map[string]string{"target": target}, lat.Seconds())
		row := map[string]any{"event": "upstream_call", "request_id": rid, "target": target, "method": method,
			"route": route, "attempt": attempt, "status": status, "latency_ms": ms(lat), "outcome": outcome}
		if outcome == "ok" {
			row["level"], row["msg"] = "info", "upstream call"
			s.write(row)
			return status, rb, nil
		}
		last := attempt == pol.Attempts || ctx.Err() != nil
		row["level"], row["error"], row["msg"] = map[bool]string{true: "error", false: "warn"}[last], errText, "upstream call failed"
		s.write(row)
		if last {
			break
		}
	}
	return 0, nil, ue
}

// --- HTTP ----------------------------------------------------------------------

type rec struct {
	http.ResponseWriter
	status  int
	errCode string
}

func (r *rec) WriteHeader(c int) { r.status = c; r.ResponseWriter.WriteHeader(c) }

func reply(w http.ResponseWriter, code int, v any) {
	w.Header().Set("Content-Type", "application/json")
	w.WriteHeader(code)
	json.NewEncoder(w).Encode(v)
}

func fail(w http.ResponseWriter, rid string, code int, c, msg string) {
	if r, ok := w.(*rec); ok {
		r.errCode = c
	}
	reply(w, code, map[string]any{"error": map[string]string{"code": c, "message": msg, "request_id": rid}})
}

type route struct {
	method, pattern string
	h               func(s *Service, w http.ResponseWriter, r *http.Request, rid string, ids map[string]string)
}

func match(pattern, path string) (map[string]string, bool) {
	a, b := strings.Split(pattern, "/"), strings.Split(path, "/")
	if len(a) != len(b) {
		return nil, false
	}
	ids := map[string]string{}
	for i := range a {
		if strings.HasPrefix(a[i], "{") {
			ids[strings.Trim(a[i], "{}")] = b[i]
		} else if a[i] != b[i] {
			return nil, false
		}
	}
	return ids, true
}

// Handler: весь HTTP сервиса.
func (s *Service) Handler() http.Handler {
	mux := http.NewServeMux()
	mux.HandleFunc("/health/live", func(w http.ResponseWriter, r *http.Request) { reply(w, 200, map[string]string{"status": "ok"}) })
	mux.HandleFunc("/health/ready", func(w http.ResponseWriter, r *http.Request) {
		if !HasDB(s.Name) {
			reply(w, 200, map[string]any{"status": "ok", "checks": map[string]string{}})
			return
		}
		ctx, cancel := context.WithTimeout(r.Context(), 500*time.Millisecond)
		defer cancel()
		release, err := s.acquire(ctx)
		if err != nil {
			reply(w, 503, map[string]any{"status": "fail", "checks": map[string]string{"db": "timeout"}})
			return
		}
		release()
		reply(w, 200, map[string]any{"status": "ok", "checks": map[string]string{"db": "ok"}})
	})
	mux.HandleFunc("/metrics", func(w http.ResponseWriter, r *http.Request) { s.m.write(w, s) })
	mux.Handle("/internal/faults", s.Kit.Handler())
	mux.Handle("/internal/faults/", s.Kit.Handler())
	mux.HandleFunc("/internal/reset", func(w http.ResponseWriter, r *http.Request) {
		if r.Method != http.MethodPost {
			w.WriteHeader(405)
			return
		}
		s.Kit.ClearAll()
		s.ordMu.Lock()
		s.orders = map[string]map[string]any{}
		s.ordMu.Unlock()
		w.WriteHeader(204)
	})
	app := s.Kit.Middleware(http.HandlerFunc(s.serveApp))
	mux.Handle("/", http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		// http_request пишется на каждый входящий запрос, включая ответы error_rate.
		start := time.Now()
		rid := r.Header.Get("X-Request-ID")
		if rid == "" {
			rid = uuid7()
			r.Header.Set("X-Request-ID", rid)
		}
		w.Header().Set("X-Request-ID", rid)
		caller := r.Header.Get("X-Caller")
		if caller == "" {
			caller = "client"
		}
		pattern := r.URL.Path
		for _, rt := range routes[s.Name] {
			if _, ok := match(rt.pattern, r.URL.Path); ok && rt.method == r.Method {
				pattern = rt.pattern
			}
		}
		s.m.inflight.Add(1)
		rw := &rec{ResponseWriter: w, status: 200}
		app.ServeHTTP(rw, r)
		s.m.inflight.Add(-1)
		lat := time.Since(start)
		if rw.status >= 500 && rw.errCode == "" {
			rw.errCode = "internal"
		}
		row := map[string]any{"event": "http_request", "request_id": rid, "caller": caller, "method": r.Method,
			"route": pattern, "status": rw.status, "latency_ms": ms(lat), "level": "info", "msg": "request completed"}
		if rw.status >= 400 {
			row["error_code"] = rw.errCode
		}
		if rw.status >= 500 {
			row["level"], row["msg"] = "error", "request failed"
		}
		s.write(row)
		s.m.inc("http_requests_total", map[string]string{"route": pattern, "method": r.Method, "status": strconv.Itoa(rw.status)})
		s.m.observe("http_request_duration_seconds", map[string]string{"route": pattern}, lat.Seconds())
	}))
	return mux
}

func (s *Service) serveApp(w http.ResponseWriter, r *http.Request) {
	rid := r.Header.Get("X-Request-ID")
	for _, rt := range routes[s.Name] {
		if ids, ok := match(rt.pattern, r.URL.Path); ok && rt.method == r.Method {
			rt.h(s, w, r, rid, ids)
			return
		}
	}
	fail(w, rid, 404, "not_found", "route not found")
}

func idIn(v string, max int) (int, bool) {
	n, err := strconv.Atoi(v)
	return n, err == nil && n >= 1 && n <= max
}

func (s *Service) dbSteps(w http.ResponseWriter, r *http.Request, rid string, steps ...[2]string) bool {
	for _, st := range steps {
		if err := s.db(r.Context(), rid, st[0], st[1]); err != nil {
			fail(w, rid, 500, "internal", "internal error")
			return false
		}
	}
	return true
}

// proxy: вызвать соседа и вернуть его ответ (или ошибку upstream_*).
func (s *Service) proxy(w http.ResponseWriter, r *http.Request, rid, target, route, path string, body []byte) {
	status, rb, ue := s.call(r.Context(), rid, target, r.Method, route, path, body)
	if ue != nil {
		fail(w, rid, ue.status, ue.code, "dependency "+target+" failed")
		return
	}
	if status >= 400 {
		if rr, ok := w.(*rec); ok {
			var e struct {
				Error struct{ Code string } `json:"error"`
			}
			json.Unmarshal(rb, &e)
			rr.errCode = e.Error.Code
		}
	}
	w.Header().Set("Content-Type", "application/json")
	w.WriteHeader(status)
	w.Write(rb)
}

var routes = map[string][]route{
	"gateway": {
		{"GET", "/api/products/{product_id}", func(s *Service, w http.ResponseWriter, r *http.Request, rid string, ids map[string]string) {
			s.proxy(w, r, rid, "inventory", "/v1/products/{product_id}", "/v1/products/"+ids["product_id"], nil)
		}},
		{"POST", "/api/orders", func(s *Service, w http.ResponseWriter, r *http.Request, rid string, ids map[string]string) {
			b, _ := io.ReadAll(r.Body)
			s.proxy(w, r, rid, "orders", "/v1/orders", "/v1/orders", b)
		}},
		{"GET", "/api/orders/{order_id}", func(s *Service, w http.ResponseWriter, r *http.Request, rid string, ids map[string]string) {
			s.proxy(w, r, rid, "orders", "/v1/orders/{order_id}", "/v1/orders/"+ids["order_id"], nil)
		}},
	},
	"orders": {
		{"POST", "/v1/orders", func(s *Service, w http.ResponseWriter, r *http.Request, rid string, ids map[string]string) {
			var req struct {
				UserID int `json:"user_id"`
				Items  []struct {
					ProductID int `json:"product_id"`
					Qty       int `json:"qty"`
				} `json:"items"`
			}
			if json.NewDecoder(r.Body).Decode(&req) != nil || req.UserID < 1 || req.UserID > Users || len(req.Items) == 0 {
				fail(w, rid, 400, "bad_request", "invalid order")
				return
			}
			if !s.dbSteps(w, r, rid, [2]string{"insert", "orders"}) {
				return
			}
			items, _ := json.Marshal(req.Items)
			for _, dep := range []struct {
				target, route string
				body          []byte
			}{
				{"inventory", "/v1/reservations", items},
				{"payments", "/v1/charges", []byte(fmt.Sprintf(`{"user_id":%d}`, req.UserID))},
			} {
				status, _, ue := s.call(r.Context(), rid, dep.target, "POST", dep.route, dep.route, dep.body)
				if ue != nil {
					fail(w, rid, ue.status, ue.code, "dependency "+dep.target+" failed")
					return
				}
				if status >= 400 {
					fail(w, rid, status, "bad_request", "dependency rejected order")
					return
				}
			}
			if !s.dbSteps(w, r, rid, [2]string{"update", "orders"}) {
				return
			}
			id := strconv.FormatInt(time.Now().UnixNano()%1e12, 10)
			o := map[string]any{"order_id": id, "status": "confirmed", "total_cents": 100 * len(req.Items),
				"created_at": time.Now().UTC().Format("2006-01-02T15:04:05.000Z")}
			s.ordMu.Lock()
			s.orders[id] = o
			s.ordMu.Unlock()
			reply(w, 201, map[string]any{"order_id": id, "status": "confirmed", "total_cents": o["total_cents"]})
		}},
		{"GET", "/v1/orders/{order_id}", func(s *Service, w http.ResponseWriter, r *http.Request, rid string, ids map[string]string) {
			if !s.dbSteps(w, r, rid, [2]string{"select", "orders"}) {
				return
			}
			s.ordMu.Lock()
			o, ok := s.orders[ids["order_id"]]
			s.ordMu.Unlock()
			if !ok {
				fail(w, rid, 404, "not_found", "order not found")
				return
			}
			reply(w, 200, o)
		}},
	},
	"inventory": {
		{"GET", "/v1/products/{product_id}", func(s *Service, w http.ResponseWriter, r *http.Request, rid string, ids map[string]string) {
			id, ok := idIn(ids["product_id"], Products)
			if !ok {
				fail(w, rid, 404, "not_found", "product not found")
				return
			}
			if !s.dbSteps(w, r, rid, [2]string{"select", "products"}) {
				return
			}
			reply(w, 200, map[string]any{"product_id": id, "name": fmt.Sprintf("Product %d", id), "price_cents": 100 + id*99, "stock": 1000000})
		}},
		{"POST", "/v1/reservations", func(s *Service, w http.ResponseWriter, r *http.Request, rid string, ids map[string]string) {
			if !s.dbSteps(w, r, rid, [2]string{"select", "products"}, [2]string{"update", "products"}, [2]string{"insert", "reservations"}) {
				return
			}
			reply(w, 201, map[string]any{"status": "reserved"})
		}},
	},
	"payments": {
		{"POST", "/v1/charges", func(s *Service, w http.ResponseWriter, r *http.Request, rid string, ids map[string]string) {
			if !s.dbSteps(w, r, rid, [2]string{"select", "accounts"}, [2]string{"update", "accounts"}, [2]string{"insert", "charges"}) {
				return
			}
			reply(w, 201, map[string]any{"status": "charged"})
		}},
	},
}

// --- жизненный цикл ------------------------------------------------------------

func (s *Service) lifecycle(phase string) {
	s.write(map[string]any{"level": "info", "event": "lifecycle", "phase": phase, "version": s.Opt.Version, "msg": "service " + phase})
}

// Start начинает слушать порт (повторно после Kill — как docker start).
func (s *Service) Start() error {
	s.srvMu.Lock()
	defer s.srvMu.Unlock()
	if s.up {
		return nil
	}
	s.lifecycle("starting")
	ln, err := net.Listen("tcp", s.Addr)
	if err != nil {
		return err
	}
	s.ln, s.srv, s.up = ln, &http.Server{Handler: s.Handler()}, true
	go s.srv.Serve(ln)
	s.lifecycle("ready")
	return nil
}

// Kill: как docker kill — порт закрыт, соединения рвутся, состояние в памяти теряется.
func (s *Service) Kill() {
	s.srvMu.Lock()
	defer s.srvMu.Unlock()
	if !s.up {
		return
	}
	s.srv.Close()
	s.up = false
	s.Kit.ClearAll()
	s.ordMu.Lock()
	s.orders = map[string]map[string]any{}
	s.ordMu.Unlock()
}

func (s *Service) Up() bool {
	s.srvMu.Lock()
	defer s.srvMu.Unlock()
	return s.up
}
