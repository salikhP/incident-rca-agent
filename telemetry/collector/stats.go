package main

import (
	"context"
	"fmt"
	"math"
	"os"
	"os/exec"
	"sort"
	"strconv"
	"strings"
	"sync/atomic"
	"time"
)

var memUnits = map[string]float64{
	"B": 1, "kB": 1e3, "KB": 1e3, "MB": 1e6, "GB": 1e9, "TB": 1e12,
	"KiB": 1 << 10, "MiB": 1 << 20, "GiB": 1 << 30, "TiB": 1 << 40,
}

// ParseBytes разбирает "55.2MiB" из docker stats.
func ParseBytes(s string) (float64, bool) {
	s = strings.TrimSpace(s)
	i := 0
	for i < len(s) && (s[i] == '.' || (s[i] >= '0' && s[i] <= '9')) {
		i++
	}
	if i == 0 {
		return 0, false
	}
	v, err := strconv.ParseFloat(s[:i], 64)
	if err != nil {
		return 0, false
	}
	mult, ok := memUnits[strings.TrimSpace(s[i:])]
	if !ok {
		return 0, false
	}
	return math.Round(v * mult), true
}

// StatRow: значения одного контейнера.
type StatRow struct {
	Name     string
	CPU      float64
	MemBytes float64
}

// ParseStatsLine разбирает "name\tCPU%\tMemUsage / Limit". ok=false для строк, которые нельзя
// записывать: остановленный контейнер (docker stats даёт нули), "--", битый формат.
func ParseStatsLine(line string) (r StatRow, ok bool) {
	f := strings.Split(strings.TrimRight(line, "\r\n"), "\t")
	if len(f) != 3 {
		return r, false
	}
	cpu, err := strconv.ParseFloat(strings.TrimSuffix(strings.TrimSpace(f[1]), "%"), 64)
	if err != nil {
		return r, false
	}
	usage := strings.TrimSpace(strings.SplitN(f[2], "/", 2)[0])
	mem, ok2 := ParseBytes(usage)
	if !ok2 {
		return r, false
	}
	if mem == 0 { // остановленный контейнер: нули нельзя писать, это пропуск
		return r, false
	}
	return StatRow{Name: strings.TrimSpace(f[0]), CPU: cpu, MemBytes: mem}, true
}

type StatsStats struct{ Samples, Rows, Errors atomic.Int64 }

// StatsCollector снимает docker stats непрерывно (один вызов --no-stream занимает 1-2 с).
type StatsCollector struct {
	Exp        string
	Docker     string
	Containers map[string]string // имя контейнера -> сервис
	Out        *LineWriter
	Stats      StatsStats
}

func (c *StatsCollector) Run(ctx context.Context) {
	for ctx.Err() == nil {
		began := time.Now()
		names := make([]string, 0, len(c.Containers))
		for name := range c.Containers {
			names = append(names, name)
		}
		sort.Strings(names)
		args := append([]string{"stats", "--no-stream", "--format", "{{.Name}}\t{{.CPUPerc}}\t{{.MemUsage}}"}, names...)
		out, err := exec.CommandContext(ctx, c.Docker, args...).Output()
		if ctx.Err() != nil {
			return
		}
		if err != nil {
			c.Stats.Errors.Add(1)
			fmt.Fprintf(os.Stderr, "collector: docker stats: %v\n", err)
			sleepCtx(ctx, time.Second)
			continue
		}
		stamp := fmtTS(time.Now()) // момент, когда значения получены
		var rows [][]byte
		for _, ln := range strings.Split(string(out), "\n") {
			if strings.TrimSpace(ln) == "" {
				continue
			}
			r, ok := ParseStatsLine(ln)
			if !ok {
				continue
			}
			svc, mine := c.Containers[r.Name]
			if !mine {
				continue
			}
			rows = append(rows,
				marshalRow(MetricRow{c.Exp, stamp, svc, "container_cpu_percent", "{}", r.CPU}),
				marshalRow(MetricRow{c.Exp, stamp, svc, "container_memory_bytes", "{}", r.MemBytes}))
		}
		c.Stats.Samples.Add(1)
		c.Stats.Rows.Add(int64(len(rows)))
		_ = c.Out.WriteLines(rows)
		if d := time.Second - time.Since(began); d > 0 {
			sleepCtx(ctx, d)
		}
	}
}
