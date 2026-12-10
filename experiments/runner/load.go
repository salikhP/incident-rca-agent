package runner

import (
	"bytes"
	"context"
	"encoding/json"
	"fmt"
	"io"
	"math/rand"
	"net/http"
	"sort"
	"sync"
	"sync/atomic"
	"time"
)

// Result одного запроса генератора нагрузки.
type Result struct {
	At        time.Time
	Route     string
	Status    int // 0 = нет ответа (таймаут, обрыв)
	LatencyMs float64
}

// LoadGen шлёт запросы в Gateway API с постоянным RPS (контракт Testbed v0):
// GET /api/products/{id}, POST /api/orders, GET /api/orders/{id} (id только из ответов POST).
type LoadGen struct {
	BaseURL string
	Cfg     LoadConfig
	RPS     float64
	Seed    int64

	mu      sync.Mutex
	rng     *rand.Rand
	results []Result
	orders  []string
	dropped atomic.Int64
}

func (g *LoadGen) Results() ([]Result, int64) {
	g.mu.Lock()
	defer g.mu.Unlock()
	return append([]Result(nil), g.results...), g.dropped.Load()
}

type plan struct {
	route, method, path string
	body                []byte
}

func (g *LoadGen) next() plan {
	g.mu.Lock()
	defer g.mu.Unlock()
	w := g.Cfg.Weights
	total := w.GetProduct + w.CreateOrder + w.GetOrder
	if total <= 0 {
		total, w = 1, LoadWeights{GetProduct: 1}
	}
	x := g.rng.Intn(total)
	switch {
	case x < w.GetProduct:
	case x < w.GetProduct+w.CreateOrder || len(g.orders) == 0:
		type item struct {
			ProductID int `json:"product_id"`
			Qty       int `json:"qty"`
		}
		n := 1 + g.rng.Intn(max(g.Cfg.MaxItems, 1))
		items := make([]item, n)
		for i := range items {
			items[i] = item{1 + g.rng.Intn(max(g.Cfg.ProductIDs, 1)), 1 + g.rng.Intn(max(g.Cfg.MaxQty, 1))}
		}
		b, _ := json.Marshal(map[string]any{"user_id": 1 + g.rng.Intn(max(g.Cfg.UserIDs, 1)), "items": items})
		return plan{"/api/orders", http.MethodPost, "/api/orders", b}
	default:
		id := g.orders[g.rng.Intn(len(g.orders))]
		return plan{"/api/orders/{order_id}", http.MethodGet, "/api/orders/" + id, nil}
	}
	return plan{"/api/products/{product_id}", http.MethodGet, fmt.Sprintf("/api/products/%d", 1+g.rng.Intn(max(g.Cfg.ProductIDs, 1))), nil}
}

// Run блокирует до отмены ctx, потом ждёт запросы «в полёте».
func (g *LoadGen) Run(ctx context.Context) {
	if g.RPS <= 0 {
		<-ctx.Done()
		return
	}
	g.rng = rand.New(rand.NewSource(g.Seed))
	transport := &http.Transport{MaxIdleConnsPerHost: 200, IdleConnTimeout: 30 * time.Second}
	defer transport.CloseIdleConnections()
	client := &http.Client{Timeout: time.Duration(max(g.Cfg.TimeoutMs, 1)) * time.Millisecond, Transport: transport}
	sem := make(chan struct{}, max(g.Cfg.MaxInflight, 1))
	var wg sync.WaitGroup
	tick := time.NewTicker(time.Duration(float64(time.Second) / g.RPS))
	defer tick.Stop()
	for {
		select {
		case <-ctx.Done():
			wg.Wait()
			return
		case <-tick.C:
		}
		p := g.next()
		select {
		case sem <- struct{}{}:
		default:
			g.dropped.Add(1) // стенд не успевает: не копим бесконечную очередь
			continue
		}
		wg.Add(1)
		go func() {
			defer func() { <-sem; wg.Done() }()
			start := time.Now()
			status := 0
			req, err := http.NewRequest(p.method, g.BaseURL+p.path, bytes.NewReader(p.body))
			if err == nil {
				if p.body != nil {
					req.Header.Set("Content-Type", "application/json")
				}
				if resp, err := client.Do(req); err == nil {
					status = resp.StatusCode
					b, _ := io.ReadAll(io.LimitReader(resp.Body, 1<<16))
					resp.Body.Close()
					if p.method == http.MethodPost && status == http.StatusCreated {
						var o struct {
							OrderID any `json:"order_id"`
						}
						if json.Unmarshal(b, &o) == nil && o.OrderID != nil {
							g.mu.Lock()
							g.orders = append(g.orders, fmt.Sprint(o.OrderID))
							g.mu.Unlock()
						}
					}
				}
			}
			res := Result{At: start, Route: p.route, Status: status, LatencyMs: float64(time.Since(start).Microseconds()) / 1000}
			g.mu.Lock()
			g.results = append(g.results, res)
			g.mu.Unlock()
		}()
	}
}

// PhaseStats: сводка нагрузки по фазе (видно с gateway).
type PhaseStats struct {
	Requests  int     `json:"requests"`
	Errors    int     `json:"errors"` // 5xx и без ответа
	ErrorRate float64 `json:"error_rate"`
	P50Ms     float64 `json:"p50_ms"`
	P95Ms     float64 `json:"p95_ms"`
}

func Summarize(results []Result, from, to time.Time) PhaseStats {
	var lat []float64
	s := PhaseStats{}
	for _, r := range results {
		if r.At.Before(from) || !r.At.Before(to) {
			continue
		}
		s.Requests++
		if r.Status == 0 || r.Status >= 500 {
			s.Errors++
		}
		lat = append(lat, r.LatencyMs)
	}
	if s.Requests > 0 {
		s.ErrorRate = float64(s.Errors) / float64(s.Requests)
		sort.Float64s(lat)
		s.P50Ms = lat[int(float64(len(lat)-1)*0.50)]
		s.P95Ms = lat[int(float64(len(lat)-1)*0.95)]
	}
	return s
}
