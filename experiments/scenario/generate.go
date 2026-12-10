package scenario

import (
	"fmt"
	"math/rand"
)

// Plan: сколько экспериментов в каждом split (по плану проекта 30/100/40).
type Plan struct {
	Tuning, Single, Cascade int
}

var DefaultPlan = Plan{Tuning: 30, Single: 100, Cascade: 40}

// Диапазоны параметров сбоев: подобраны на пилоте на заглушке (20 rps, лимиты 1 CPU / 256 MB);
// на стенде Алижана проверить пилотом (exprun report).
// mild: одиночные и тюнинг; strong: каскады (должны пробивать таймауты и ретраи выше по цепочке).
type paramRange map[string][2]float64

var mild = map[string]paramRange{
	"high_latency":       {"latency_ms": {300, 1500}},
	"error_rate":         {"rate": {0.2, 0.6}},
	"crash":              {},
	"db_pool_exhaustion": {"held_conns": {10, 10}},  // 8-9 видно только в gauge пула; при 10 в логах db_query outcome=pool_timeout (Алижан)
	"db_slow":            {"latency_ms": {50, 150}}, // пилот на стенде: 100 мс = p95 gateway ~0.4-0.6 с без ошибок, 200 мс уже 9% ошибок
	"cpu_hog":            {"cores": {3, 3}},
	"memory_leak":        {"rate_mb_per_s": {2, 2}, "max_mb": {185, 185}},
}

var strong = map[string]paramRange{
	"high_latency":       {"latency_ms": {1500, 3000}}, // от 1000 мс таймауты у orders и gateway (Алижан)
	"error_rate":         {"rate": {0.6, 0.9}},
	"crash":              {},
	"db_pool_exhaustion": {"held_conns": {10, 10}},
	// Таймаут запроса к БД 1 с: выше 1000 мс всё одинаково (timeout -> 500). Резерв в inventory = 4-5 запросов,
	// пилот на стенде (inventory): 200 мс -> 9% ошибок на gateway, 500 -> 36%, 900 -> 79%.
	"db_slow": {"latency_ms": {200, 900}},
	// cpu_hog и memory_leak в каскадах не используются (CascadeFaultTypes).
}

// intParams округляются до целого, остальные до 2 знаков.
var intParams = map[string]bool{"latency_ms": true, "held_conns": true, "cores": true, "rate_mb_per_s": true, "max_mb": true}

func sample(rng *rand.Rand, r paramRange, ftype string) map[string]any {
	p := map[string]any{}
	for _, k := range []string{"latency_ms", "rate", "held_conns", "cores", "rate_mb_per_s", "max_mb"} {
		lim, ok := r[k]
		if !ok {
			continue
		}
		v := lim[0] + rng.Float64()*(lim[1]-lim[0])
		if intParams[k] {
			if k == "latency_ms" {
				p[k] = int(v/50) * 50
			} else {
				p[k] = int(v + 0.5)
			}
		} else {
			p[k] = float64(int(v*100)) / 100
		}
	}
	if ftype == "error_rate" {
		p["status"] = []int{500, 503}[rng.Intn(2)]
	}
	return p
}

func validServices(ftype string, pool []string) []string {
	out := []string{}
	for _, s := range pool {
		if s == "gateway" && dbFaults[ftype] {
			continue
		}
		out = append(out, s)
	}
	return out
}

// Generate строит набор экспериментов: типы сбоев распределены поровну,
// сервисы по кругу. Порядок запуска перемешан (seed), чтобы split не
// коррелировал со временем прогона и с номером EXP.
func Generate(seed int64, plan Plan, defaults Defaults) *File {
	rng := rand.New(rand.NewSource(seed))
	var exps []Experiment
	add := func(split string, n int, pool []string, faultTypes []string, ranges map[string]paramRange) {
		svcIdx, offset := map[string]int{}, map[string]int{}
		for _, ft := range faultTypes {
			offset[ft] = rng.Intn(len(pool))
		}
		types := append([]string{}, faultTypes...)
		rng.Shuffle(len(types), func(i, j int) { types[i], types[j] = types[j], types[i] })
		for i := 0; i < n; i++ {
			ft := types[i%len(types)]
			svcs := validServices(ft, pool)
			svc := svcs[(svcIdx[ft]+offset[ft])%len(svcs)]
			svcIdx[ft]++
			p := sample(rng, ranges[ft], ft)
			exps = append(exps, Experiment{Split: split, Fault: Fault{Service: svc, Type: ft, Params: p}})
		}
	}
	add("tuning", plan.Tuning, Services, FaultTypes, mild)
	add("single", plan.Single, Services, FaultTypes, mild)
	// Каскад: корень глубоко (inventory/payments), до gateway два шага.
	add("cascade", plan.Cascade, []string{"inventory", "payments"}, CascadeFaultTypes, strong)
	rng.Shuffle(len(exps), func(i, j int) { exps[i], exps[j] = exps[j], exps[i] })
	for i := range exps {
		exps[i].ID = fmt.Sprintf("EXP-%03d", i+1)
	}
	return &File{Version: 2, Seed: seed, Defaults: defaults, Experiments: exps}
}
