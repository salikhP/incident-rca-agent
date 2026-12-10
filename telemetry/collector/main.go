// collector: собирает логи и метрики стенда на время одного эксперимента.
//
//	collector --experiment-id EXP-001 --out data/raw/
//
// Пишет data/raw/EXP-001/{logs.jsonl,metrics.jsonl,logs_unparsed.txt,collector_report.json}.
// Останавливается по SIGTERM/SIGINT: дочитывает хвост логов, сбрасывает буферы и выходит с кодом 0.
package main

import (
	"context"
	"encoding/json"
	"flag"
	"fmt"
	"os"
	"os/exec"
	"os/signal"
	"path/filepath"
	"regexp"
	"strings"
	"sync"
	"syscall"
	"time"
)

var logServices = []string{"gateway", "orders", "inventory", "payments"}

const (
	defaultTargets = "gateway=http://localhost:8080,orders=http://localhost:8081,inventory=http://localhost:8082,payments=http://localhost:8083"
	// метрики из контракта Testbed (RCA Bench v0); остальное из /metrics отбрасывается
	defaultMetricsFilter = `^(http_|upstream_|db_)|^(go_goroutines|process_cpu_seconds_total|process_resident_memory_bytes)$`
	defaultContainers    = "gateway=gateway,orders=orders,inventory=inventory,payments=payments,postgres=postgres"
)

// parsePairs разбирает "a=b,c=d" с сохранением порядка.
func parsePairs(s string) ([][2]string, error) {
	var out [][2]string
	for _, p := range strings.Split(s, ",") {
		p = strings.TrimSpace(p)
		if p == "" {
			continue
		}
		kv := strings.SplitN(p, "=", 2)
		if len(kv) != 2 || kv[0] == "" || kv[1] == "" {
			return nil, fmt.Errorf("bad pair %q (want name=value)", p)
		}
		out = append(out, [2]string{kv[0], kv[1]})
	}
	return out, nil
}

type serviceReport struct {
	LogRecords       int64 `json:"log_records"`
	UnparsedLines    int64 `json:"unparsed_lines"`
	SchemaErrors     int64 `json:"schema_errors"`
	DuplicatesSkiped int64 `json:"duplicates_skipped"`
	Reconnects       int64 `json:"reconnects"`
	ScrapesOK        int64 `json:"scrapes_ok"`
	ScrapesFailed    int64 `json:"scrapes_failed"`
	MetricRows       int64 `json:"metric_rows"`
	MalformedMetrics int64 `json:"malformed_metric_lines"`
	SkippedNaNInf    int64 `json:"skipped_nan_inf"`
	FilteredMetrics  int64 `json:"filtered_out_metric_lines"`
}

type report struct {
	ExperimentID string                   `json:"experiment_id"`
	StartedAt    string                   `json:"started_at"`
	StartedExact string                   `json:"started_at_exact"` // RFC3339Nano: ровно с этого момента читаются логи (docker --since)
	StoppedAt    string                   `json:"stopped_at"`
	Services     map[string]serviceReport `json:"services"`
	DockerStats  map[string]int64         `json:"docker_stats"`
}

func main() { os.Exit(run()) }

func run() int {
	var (
		exp        = flag.String("experiment-id", "", "ID эксперимента, например EXP-001 (обязательно)")
		outRoot    = flag.String("out", "data/raw", "каталог для сырых данных")
		interval   = flag.Duration("interval", time.Second, "период скрейпа /metrics")
		targetsStr = flag.String("targets", defaultTargets, "сервис=базовый URL для /metrics")
		contStr    = flag.String("containers", defaultContainers, "сервис=имя контейнера (postgres только для docker stats)")
		metricsRe  = flag.String("metrics-filter", defaultMetricsFilter, "regexp по имени метрики; пустая строка = брать все")
		drain      = flag.Duration("drain", 1500*time.Millisecond, "сколько дочитывать логи после SIGTERM")
		dockerBin  = flag.String("docker", "docker", "docker CLI")
		overwrite  = flag.Bool("overwrite", false, "перезаписать данные существующего эксперимента")
	)
	flag.Parse()
	if *exp == "" || strings.ContainsAny(*exp, ":/\\ ") {
		fmt.Fprintln(os.Stderr, "collector: --experiment-id обязателен и не должен содержать ':', '/' или пробелы")
		return 2
	}
	targetPairs, err := parsePairs(*targetsStr)
	if err != nil {
		fmt.Fprintln(os.Stderr, "collector: --targets:", err)
		return 2
	}
	contPairs, err := parsePairs(*contStr)
	if err != nil {
		fmt.Fprintln(os.Stderr, "collector: --containers:", err)
		return 2
	}
	service2container := map[string]string{}
	container2service := map[string]string{}
	for _, p := range contPairs {
		service2container[p[0]] = p[1]
		container2service[p[1]] = p[0]
	}
	for _, s := range logServices {
		if service2container[s] == "" {
			fmt.Fprintf(os.Stderr, "collector: нет контейнера для сервиса %s в --containers\n", s)
			return 2
		}
	}
	var filter *regexp.Regexp
	if *metricsRe != "" {
		if filter, err = regexp.Compile(*metricsRe); err != nil {
			fmt.Fprintln(os.Stderr, "collector: --metrics-filter:", err)
			return 2
		}
	}
	var targets []Target
	for _, p := range targetPairs {
		targets = append(targets, Target{Service: p[0], URL: p[1]})
	}

	// все контейнеры с логами должны существовать, иначе сразу понятная ошибка
	for _, s := range logServices {
		if err := exec.Command(*dockerBin, "inspect", "-f", "{{.Id}}", service2container[s]).Run(); err != nil {
			fmt.Fprintf(os.Stderr, "collector: контейнер %q (сервис %s) не найден или docker недоступен\n", service2container[s], s)
			return 2
		}
	}

	dir := filepath.Join(*outRoot, *exp)
	if st, err := os.Stat(filepath.Join(dir, "logs.jsonl")); err == nil && st.Size() > 0 && !*overwrite {
		fmt.Fprintf(os.Stderr, "collector: %s уже содержит данные; используйте --overwrite, чтобы перезаписать\n", dir)
		return 2
	}
	if err := os.MkdirAll(dir, 0o755); err != nil {
		fmt.Fprintln(os.Stderr, "collector:", err)
		return 2
	}
	logsOut, err1 := NewLineWriter(filepath.Join(dir, "logs.jsonl"))
	metricsOut, err2 := NewLineWriter(filepath.Join(dir, "metrics.jsonl"))
	unparsedPath := filepath.Join(dir, "logs_unparsed.txt")
	unparsedOut, err3 := NewLineWriter(unparsedPath)
	if err1 != nil || err2 != nil || err3 != nil {
		fmt.Fprintln(os.Stderr, "collector: не удалось создать выходные файлы:", err1, err2, err3)
		return 2
	}
	_ = os.Remove(filepath.Join(dir, "collector_report.json"))

	started := time.Now().UTC()
	fmt.Fprintf(os.Stderr, "collector: %s started at %s, out=%s\n", *exp, fmtTS(started), dir)

	runCtx, stopRun := context.WithCancel(context.Background())  // скрейп и docker stats
	logCtx, stopLogs := context.WithCancel(context.Background()) // docker logs
	defer stopRun()
	defer stopLogs()
	var runWG, logWG sync.WaitGroup

	followers := map[string]*LogFollower{}
	for _, s := range logServices {
		f := NewLogFollower(*exp, s, service2container[s], *dockerBin, started, logsOut, unparsedOut)
		followers[s] = f
		logWG.Add(1)
		go func() { defer logWG.Done(); f.Run(logCtx) }()
	}
	scraper := NewScraper(*exp, targets, *interval, metricsOut)
	scraper.Filter = filter
	runWG.Add(1)
	go func() { defer runWG.Done(); scraper.Run(runCtx) }()
	stats := &StatsCollector{Exp: *exp, Docker: *dockerBin, Containers: container2service, Out: metricsOut}
	runWG.Add(1)
	go func() { defer runWG.Done(); stats.Run(runCtx) }()

	flushDone := make(chan struct{})
	go func() { // периодический сброс: при аварийном выходе теряем не больше ~1 с
		t := time.NewTicker(time.Second)
		defer t.Stop()
		for {
			select {
			case <-flushDone:
				return
			case <-t.C:
				_ = logsOut.Flush()
				_ = metricsOut.Flush()
				_ = unparsedOut.Flush()
			}
		}
	}()

	sig := make(chan os.Signal, 2)
	signal.Notify(sig, syscall.SIGTERM, syscall.SIGINT)
	ready, _ := json.Marshal(map[string]any{"experiment_id": *exp, "pid": os.Getpid(), "started_at": started.Format(time.RFC3339Nano)})
	readyPath := filepath.Join(dir, "collector_ready.json")
	if err := os.WriteFile(readyPath+".tmp", ready, 0o644); err != nil {
		fmt.Fprintln(os.Stderr, err)
		return 1
	}
	if err := os.Rename(readyPath+".tmp", readyPath); err != nil {
		fmt.Fprintln(os.Stderr, err)
		return 1
	}
	defer os.Remove(readyPath)
	got := <-sig
	fmt.Fprintf(os.Stderr, "collector: %v, stopping\n", got)
	go func() { // второй сигнал: немедленный выход
		<-sig
		fmt.Fprintln(os.Stderr, "collector: second signal, exiting immediately")
		os.Exit(130)
	}()

	stopRun()
	runWG.Wait()
	time.Sleep(*drain) // логи ещё читаются: дописываем хвост
	stopLogs()
	logWG.Wait()
	close(flushDone)
	stopped := time.Now().UTC()

	rep := report{ExperimentID: *exp, StartedAt: fmtTS(started), StartedExact: started.Format(time.RFC3339Nano), StoppedAt: fmtTS(stopped),
		Services: map[string]serviceReport{},
		DockerStats: map[string]int64{"samples": stats.Stats.Samples.Load(), "rows": stats.Stats.Rows.Load(),
			"errors": stats.Stats.Errors.Load()}}
	var unparsedTotal int64
	for _, s := range logServices {
		f, sc := followers[s], scraper.Stats[s]
		sr := serviceReport{
			LogRecords: f.Stats.Records.Load(), UnparsedLines: f.Stats.Unparsed.Load(),
			SchemaErrors: f.Stats.SchemaErrors.Load(), DuplicatesSkiped: f.Stats.Duplicates.Load(),
			Reconnects: f.Stats.Reconnects.Load()}
		unparsedTotal += sr.UnparsedLines
		if sc != nil {
			sr.ScrapesOK, sr.ScrapesFailed, sr.MetricRows = sc.OK.Load(), sc.Failed.Load(), sc.Rows.Load()
			sr.MalformedMetrics, sr.SkippedNaNInf = sc.Malformed.Load(), sc.SkippedNaN.Load()
			sr.FilteredMetrics = sc.Filtered.Load()
		}
		rep.Services[s] = sr
	}
	exit := 0
	for _, w := range []*LineWriter{logsOut, metricsOut, unparsedOut} {
		if err := w.Close(); err != nil {
			fmt.Fprintln(os.Stderr, "collector: close:", err)
			exit = 1
		}
	}
	if unparsedTotal == 0 {
		_ = os.Remove(unparsedPath) // пустой файл не нужен
	}
	b, _ := json.MarshalIndent(rep, "", "  ")
	if err := os.WriteFile(filepath.Join(dir, "collector_report.json"), b, 0o644); err != nil {
		fmt.Fprintln(os.Stderr, "collector: report:", err)
		exit = 1
	}
	fmt.Fprintf(os.Stderr, "collector: done, %d unparsed log lines, report %s\n", unparsedTotal,
		filepath.Join(dir, "collector_report.json"))
	return exit
}
