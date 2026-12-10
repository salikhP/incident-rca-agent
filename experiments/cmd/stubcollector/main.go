// stubcollector: упрощённый collector для пробных прогонов на заглушке, пока нет
// collector Даулета. Интерфейс тот же: --experiment-id EXP-001 --out data/raw/,
// остановка по SIGTERM. Пишет <out>/<EXP>/logs.jsonl (+ experiment_id, record_id)
// и <out>/<EXP>/metrics.jsonl (скрейп /metrics раз в 1 с, up=0 при неудаче).
// Логи берёт из `docker logs -f` контейнеров или (--files) из <dir>/<service>.jsonl.
// docker stats (container_cpu_percent, container_memory_bytes) не снимает.
package main

import (
	"bufio"
	"context"
	"encoding/json"
	"flag"
	"fmt"
	"io"
	"log"
	"net/http"
	"os"
	"os/exec"
	"os/signal"
	"path/filepath"
	"regexp"
	"sort"
	"strconv"
	"strings"
	"sync"
	"syscall"
	"time"
)

var services = []string{"gateway", "orders", "inventory", "payments"}
var ports = map[string]string{"gateway": "8080", "orders": "8081", "inventory": "8082", "payments": "8083"}

type out struct {
	mu sync.Mutex
	w  *bufio.Writer
}

func (o *out) line(v any) {
	b, _ := json.Marshal(v)
	o.mu.Lock()
	o.w.Write(append(b, '\n'))
	o.mu.Unlock()
}

func main() {
	exp := flag.String("experiment-id", "", "experiment_id")
	outDir := flag.String("out", "data/raw/", "куда писать <EXP>/logs.jsonl и metrics.jsonl")
	files := flag.String("files", "", "читать логи из <dir>/<service>.jsonl вместо docker logs")
	host := flag.String("host", "127.0.0.1", "откуда скрейпить /metrics")
	flag.Parse()
	if *exp == "" {
		log.Fatal("нужен --experiment-id")
	}
	dir := filepath.Join(*outDir, *exp)
	if err := os.MkdirAll(dir, 0o755); err != nil {
		log.Fatal(err)
	}
	open := func(name string) (*out, *os.File) {
		f, err := os.Create(filepath.Join(dir, name))
		if err != nil {
			log.Fatal(err)
		}
		return &out{w: bufio.NewWriterSize(f, 1<<16)}, f
	}
	logs, lf := open("logs.jsonl")
	mets, mf := open("metrics.jsonl")
	ctx, cancel := signal.NotifyContext(context.Background(), syscall.SIGTERM, os.Interrupt)
	defer cancel()
	start := time.Now()

	var wg sync.WaitGroup
	for _, svc := range services {
		svc := svc
		wg.Add(2)
		go func() { defer wg.Done(); tailLogs(ctx, svc, *files, start, *exp, logs) }()
		go func() { defer wg.Done(); scrape(ctx, svc, "http://"+*host+":"+ports[svc]+"/metrics", *exp, mets) }()
	}
	<-ctx.Done()
	wg.Wait()
	for _, p := range []struct {
		o *out
		f *os.File
	}{{logs, lf}, {mets, mf}} {
		p.o.w.Flush()
		p.f.Close()
	}
}

func tailLogs(ctx context.Context, svc, filesDir string, since time.Time, exp string, o *out) {
	var r io.Reader
	if filesDir != "" {
		f, err := os.Open(filepath.Join(filesDir, svc+".jsonl"))
		if err != nil {
			log.Print(err)
			return
		}
		defer f.Close()
		f.Seek(0, io.SeekEnd) // только строки этого эксперимента
		r = &follow{ctx: ctx, f: f}
	} else {
		// docker logs -f завершается, когда контейнер умирает (crash, OOM): перезапускаем
		// его с момента последней строки, пока не придёт SIGTERM.
		pr, pw := io.Pipe()
		go func() {
			defer pw.Close()
			from := since
			for ctx.Err() == nil {
				cmd := exec.CommandContext(ctx, "docker", "logs", "-f", "--since", from.UTC().Format(time.RFC3339Nano), svc)
				cmd.Stdout = pw
				_ = cmd.Run()
				from = time.Now() // контейнер мёртв: всё до этого момента уже прочитано
				select {
				case <-ctx.Done():
				case <-time.After(500 * time.Millisecond):
				}
			}
		}()
		r = pr
	}
	sc := bufio.NewScanner(r)
	sc.Buffer(make([]byte, 1<<20), 1<<20)
	n := 0
	for sc.Scan() {
		var row map[string]any
		if json.Unmarshal(sc.Bytes(), &row) != nil {
			continue
		}
		n++
		row["experiment_id"] = exp
		row["record_id"] = fmt.Sprintf("%s:%s:%d", exp, svc, n)
		o.line(row)
	}
}

// follow: как tail -f, пока не отменят ctx (дочитывает остаток после отмены).
type follow struct {
	ctx context.Context
	f   *os.File
}

func (t *follow) Read(p []byte) (int, error) {
	for {
		n, err := t.f.Read(p)
		if n > 0 {
			return n, nil
		}
		if err != nil && err != io.EOF {
			return 0, err
		}
		select {
		case <-t.ctx.Done():
			return 0, io.EOF
		case <-time.After(100 * time.Millisecond):
		}
	}
}

var promLine = regexp.MustCompile(`^([a-zA-Z_:][a-zA-Z0-9_:]*)(\{([^}]*)\})?\s+(\S+)$`)
var promLabel = regexp.MustCompile(`([a-zA-Z_][a-zA-Z0-9_]*)="([^"]*)"`)

func scrape(ctx context.Context, svc, url, exp string, o *out) {
	cli := &http.Client{Timeout: 800 * time.Millisecond}
	t := time.NewTicker(time.Second)
	defer t.Stop()
	for {
		select {
		case <-ctx.Done():
			return
		case <-t.C:
		}
		ts := time.Now().UTC().Format("2006-01-02T15:04:05.000Z")
		row := func(metric, labels string, v float64) map[string]any {
			return map[string]any{"experiment_id": exp, "timestamp": ts, "service": svc, "metric": metric, "labels": labels, "value": v}
		}
		resp, err := cli.Get(url)
		if err != nil || resp.StatusCode != 200 {
			if err == nil {
				resp.Body.Close()
			}
			o.line(row("up", "{}", 0))
			continue
		}
		sc := bufio.NewScanner(resp.Body)
		for sc.Scan() {
			m := promLine.FindStringSubmatch(strings.TrimSpace(sc.Text()))
			if m == nil {
				continue
			}
			v, err := strconv.ParseFloat(m[4], 64)
			if err != nil {
				continue
			}
			labels := map[string]string{}
			for _, l := range promLabel.FindAllStringSubmatch(m[3], -1) {
				labels[l[1]] = l[2]
			}
			o.line(row(m[1], canonLabels(labels), v))
		}
		resp.Body.Close()
		o.line(row("up", "{}", 1))
	}
}

// canonLabels: как json.dumps(labels, sort_keys=True) в Python (так проверяет quality Даулета).
func canonLabels(l map[string]string) string {
	keys := make([]string, 0, len(l))
	for k := range l {
		keys = append(keys, k)
	}
	sort.Strings(keys)
	parts := make([]string, len(keys))
	for i, k := range keys {
		kb, _ := json.Marshal(k)
		vb, _ := json.Marshal(l[k])
		parts[i] = string(kb) + ": " + string(vb)
	}
	return "{" + strings.Join(parts, ", ") + "}"
}
