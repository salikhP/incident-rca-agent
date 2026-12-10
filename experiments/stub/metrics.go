package stub

import (
	"fmt"
	"io"
	"runtime"
	"sort"
	"strings"
	"sync"
	"sync/atomic"
)

// Метрики Prometheus по списку из контракта Testbed v0 (без клиентской библиотеки).
var buckets = []float64{0.005, 0.01, 0.025, 0.05, 0.1, 0.25, 0.5, 1, 2, 3, 5, 10}

type hist struct {
	counts []uint64
	sum    float64
	n      uint64
}

type metrics struct {
	mu       sync.Mutex
	counters map[string]float64 // "name|k=v,k=v"
	hists    map[string]*hist
	inflight atomic.Int64
	poolWait atomicFloat
}

type atomicFloat struct {
	mu sync.Mutex
	v  float64
}

func (a *atomicFloat) Add(x float64) { a.mu.Lock(); a.v += x; a.mu.Unlock() }
func (a *atomicFloat) Load() float64 { a.mu.Lock(); defer a.mu.Unlock(); return a.v }

func newMetrics() *metrics {
	return &metrics{counters: map[string]float64{}, hists: map[string]*hist{}}
}

func key(name string, labels map[string]string) string {
	ks := make([]string, 0, len(labels))
	for k := range labels {
		ks = append(ks, k)
	}
	sort.Strings(ks)
	parts := make([]string, len(ks))
	for i, k := range ks {
		parts[i] = fmt.Sprintf(`%s="%s"`, k, labels[k])
	}
	return name + "|" + strings.Join(parts, ",")
}

func (m *metrics) inc(name string, labels map[string]string) {
	m.mu.Lock()
	m.counters[key(name, labels)]++
	m.mu.Unlock()
}

func (m *metrics) observe(name string, labels map[string]string, v float64) {
	m.mu.Lock()
	defer m.mu.Unlock()
	k := key(name, labels)
	h := m.hists[k]
	if h == nil {
		h = &hist{counts: make([]uint64, len(buckets))}
		m.hists[k] = h
	}
	for i, b := range buckets {
		if v <= b {
			h.counts[i]++
		}
	}
	h.sum += v
	h.n++
}

func split(k string) (string, string) {
	i := strings.Index(k, "|")
	return k[:i], k[i+1:]
}

func lbl(base, extra string) string {
	switch {
	case base == "" && extra == "":
		return ""
	case base == "":
		return "{" + extra + "}"
	case extra == "":
		return "{" + base + "}"
	}
	return "{" + base + "," + extra + "}"
}

func (m *metrics) write(w io.Writer, s *Service) {
	m.mu.Lock()
	keys := make([]string, 0, len(m.counters))
	for k := range m.counters {
		keys = append(keys, k)
	}
	sort.Strings(keys)
	for _, k := range keys {
		n, l := split(k)
		fmt.Fprintf(w, "%s%s %g\n", n, lbl(l, ""), m.counters[k])
	}
	hkeys := make([]string, 0, len(m.hists))
	for k := range m.hists {
		hkeys = append(hkeys, k)
	}
	sort.Strings(hkeys)
	for _, k := range hkeys {
		n, l := split(k)
		h := m.hists[k]
		for i, b := range buckets {
			fmt.Fprintf(w, "%s_bucket%s %d\n", n, lbl(l, fmt.Sprintf(`le="%g"`, b)), h.counts[i])
		}
		fmt.Fprintf(w, "%s_bucket%s %d\n", n, lbl(l, `le="+Inf"`), h.n)
		fmt.Fprintf(w, "%s_sum%s %g\n%s_count%s %d\n", n, lbl(l, ""), h.sum, n, lbl(l, ""), h.n)
	}
	m.mu.Unlock()
	fmt.Fprintf(w, "http_inflight_requests %d\n", m.inflight.Load())
	if HasDB(s.Name) {
		acq := len(s.pool)
		fmt.Fprintf(w, "db_pool_acquired_conns %d\ndb_pool_idle_conns %d\ndb_pool_max_conns %d\n", acq, PoolSize-acq, PoolSize)
		fmt.Fprintf(w, "db_pool_acquire_wait_seconds_total %g\n", m.poolWait.Load())
	}
	var ms runtime.MemStats
	runtime.ReadMemStats(&ms)
	fmt.Fprintf(w, "go_goroutines %d\nprocess_resident_memory_bytes %d\n", runtime.NumGoroutine(), ms.Sys)
}
