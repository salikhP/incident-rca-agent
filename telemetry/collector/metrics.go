package main

import (
	"bufio"
	"context"
	"encoding/json"
	"fmt"
	"io"
	"math"
	"net/http"
	"regexp"
	"strconv"
	"strings"
	"sync/atomic"
	"time"
)

// Sample: одна серия Prometheus на один скрейп.
type Sample struct {
	Name   string
	Labels map[string]string
	Value  float64
}

// ParsePrometheus разбирает текстовый формат экспозиции. Возвращает серии, число
// битых строк и число пропущенных NaN/Inf (JSON их не поддерживает).
func ParsePrometheus(r io.Reader) (samples []Sample, malformed, skipped int) {
	br := bufio.NewReaderSize(r, 1<<20)
	for {
		line, err := br.ReadString('\n')
		if s := strings.TrimSpace(line); s != "" && !strings.HasPrefix(s, "#") {
			sm, ok := parseSampleLine(s)
			switch {
			case !ok:
				malformed++
			case math.IsNaN(sm.Value) || math.IsInf(sm.Value, 0):
				skipped++
			default:
				samples = append(samples, sm)
			}
		}
		if err != nil {
			return
		}
	}
}

func parseSampleLine(s string) (Sample, bool) {
	i := 0
	for i < len(s) && s[i] != '{' && s[i] != ' ' && s[i] != '\t' {
		i++
	}
	if i == 0 {
		return Sample{}, false
	}
	sm := Sample{Name: s[:i], Labels: map[string]string{}}
	if i < len(s) && s[i] == '{' {
		i++
		for {
			for i < len(s) && (s[i] == ' ' || s[i] == ',') {
				i++
			}
			if i >= len(s) {
				return Sample{}, false
			}
			if s[i] == '}' {
				i++
				break
			}
			k := i
			for i < len(s) && s[i] != '=' {
				i++
			}
			if i+1 >= len(s) || s[i+1] != '"' {
				return Sample{}, false
			}
			key := strings.TrimSpace(s[k:i])
			i += 2
			var val strings.Builder
			closed := false
			for i < len(s) {
				c := s[i]
				if c == '\\' && i+1 < len(s) {
					switch s[i+1] {
					case 'n':
						val.WriteByte('\n')
					default:
						val.WriteByte(s[i+1])
					}
					i += 2
					continue
				}
				if c == '"' {
					closed = true
					i++
					break
				}
				val.WriteByte(c)
				i++
			}
			if !closed || key == "" {
				return Sample{}, false
			}
			sm.Labels[key] = val.String()
		}
	}
	fields := strings.Fields(s[i:])
	if len(fields) < 1 || len(fields) > 2 {
		return Sample{}, false
	}
	v, err := strconv.ParseFloat(fields[0], 64)
	if err != nil {
		return Sample{}, false
	}
	sm.Value = v
	return sm, true
}

// MetricRow: строка metrics.jsonl (см. SCHEMA.md). labels это JSON-строка с отсортированными ключами
// (encoding/json сортирует ключи map).
type MetricRow struct {
	ExperimentID string  `json:"experiment_id"`
	Timestamp    string  `json:"timestamp"`
	Service      string  `json:"service"`
	Metric       string  `json:"metric"`
	Labels       string  `json:"labels"`
	Value        float64 `json:"value"`
}

const tsLayout = "2006-01-02T15:04:05.000Z"

func fmtTS(t time.Time) string { return t.UTC().Format(tsLayout) }

func marshalRow(r MetricRow) []byte {
	b, _ := json.Marshal(r)
	return b
}

func canonicalLabels(l map[string]string) string {
	if len(l) == 0 {
		return "{}"
	}
	b, _ := json.Marshal(l)
	return string(b)
}

// ScrapeStats: счётчики скрейпов по сервису.
type ScrapeStats struct {
	OK, Failed, Rows, Malformed, SkippedNaN, Filtered atomic.Int64
}

type Target struct{ Service, URL string }

// Scraper раз в interval опрашивает /metrics всех сервисов.
type Scraper struct {
	Exp      string
	Targets  []Target
	Interval time.Duration
	Out      *LineWriter
	Stats    map[string]*ScrapeStats
	Filter   *regexp.Regexp // nil: брать все метрики; иначе только подходящие по имени
	client   *http.Client
}

func NewScraper(exp string, targets []Target, interval time.Duration, out *LineWriter) *Scraper {
	st := map[string]*ScrapeStats{}
	for _, t := range targets {
		st[t.Service] = &ScrapeStats{}
	}
	timeout := interval * 9 / 10
	if timeout > 2*time.Second {
		timeout = 2 * time.Second
	}
	return &Scraper{Exp: exp, Targets: targets, Interval: interval, Out: out, Stats: st,
		client: &http.Client{Timeout: timeout}}
}

func (s *Scraper) Run(ctx context.Context) {
	tick := time.NewTicker(s.Interval)
	defer tick.Stop()
	s.scrapeAll(ctx, time.Now())
	for {
		select {
		case <-ctx.Done():
			return
		case t := <-tick.C:
			s.scrapeAll(ctx, t)
		}
	}
}

func (s *Scraper) scrapeAll(ctx context.Context, ts time.Time) {
	done := make(chan struct{}, len(s.Targets))
	for _, t := range s.Targets {
		go func(t Target) {
			s.scrapeOne(ctx, t, ts)
			done <- struct{}{}
		}(t)
	}
	for range s.Targets {
		<-done
	}
}

func (s *Scraper) scrapeOne(ctx context.Context, t Target, ts time.Time) {
	st := s.Stats[t.Service]
	stamp := fmtTS(ts)
	rows, err := s.fetch(ctx, t, st, stamp)
	if err != nil {
		if ctx.Err() != nil {
			return // остановка collector, а не сбой сервиса
		}
		// скрейп не удался: метрик сервиса нет (пропуск, не нули), только up=0
		st.Failed.Add(1)
		rows = [][]byte{marshalRow(MetricRow{s.Exp, stamp, t.Service, "up", "{}", 0})}
	} else {
		st.OK.Add(1)
	}
	st.Rows.Add(int64(len(rows)))
	_ = s.Out.WriteLines(rows)
}

func (s *Scraper) fetch(ctx context.Context, t Target, st *ScrapeStats, stamp string) ([][]byte, error) {
	req, err := http.NewRequestWithContext(ctx, http.MethodGet, strings.TrimRight(t.URL, "/")+"/metrics", nil)
	if err != nil {
		return nil, err
	}
	resp, err := s.client.Do(req)
	if err != nil {
		return nil, err
	}
	defer resp.Body.Close()
	if resp.StatusCode != http.StatusOK {
		io.Copy(io.Discard, io.LimitReader(resp.Body, 1<<16))
		return nil, fmt.Errorf("status %d", resp.StatusCode)
	}
	samples, malformed, skipped := ParsePrometheus(io.LimitReader(resp.Body, 16<<20))
	st.Malformed.Add(int64(malformed))
	st.SkippedNaN.Add(int64(skipped))
	if len(samples) == 0 {
		return nil, fmt.Errorf("empty /metrics")
	}
	rows := make([][]byte, 0, len(samples)+1)
	for _, sm := range samples {
		if s.Filter != nil && !s.Filter.MatchString(sm.Name) {
			st.Filtered.Add(1)
			continue
		}
		rows = append(rows, marshalRow(MetricRow{s.Exp, stamp, t.Service, sm.Name, canonicalLabels(sm.Labels), sm.Value}))
	}
	rows = append(rows, marshalRow(MetricRow{s.Exp, stamp, t.Service, "up", "{}", 1}))
	return rows, nil
}
