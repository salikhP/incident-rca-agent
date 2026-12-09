package main

import (
	"bufio"
	"bytes"
	"context"
	"encoding/json"
	"fmt"
	"io"
	"os"
	"os/exec"
	"strings"
	"sync/atomic"
	"time"
)

// Result: что сделали со строкой docker logs.
type Result int

const (
	ResRecord Result = iota
	ResUnparsed
	ResDuplicate
)

// LineProc превращает строки `docker logs --timestamps` в записи датасета.
//
// Правила (см. SCHEMA.md):
//   - строка без валидного JSON-объекта не получает номера и считается нераспарсенной;
//   - номер строки (record_id) растёт с 1 внутри эксперимента и сервиса;
//   - после переподключения (docker start после kill) строки с timestamp <= последнего
//     уже виденного отбрасываются как дубликаты (--since включает границу).
type LineProc struct {
	exp, service string
	n            int64
	lastTS       time.Time
	dedupeUntil  time.Time
}

func NewLineProc(exp, service string) *LineProc {
	return &LineProc{exp: exp, service: service}
}

// LastTS: timestamp последней принятой docker-строки (нулевой, если строк не было).
func (p *LineProc) LastTS() time.Time { return p.lastTS }

// Reconnect включает отсев дублей на границе переподключения.
func (p *LineProc) Reconnect() { p.dedupeUntil = p.lastTS }

var requiredStringFields = []string{"ts", "level", "service", "event", "msg"}

// Handle обрабатывает одну строку. schemaProblem непустой, если запись принята, но нарушает контракт.
func (p *LineProc) Handle(line string) (out []byte, res Result, schemaProblem string) {
	sp := strings.IndexByte(line, ' ')
	if sp <= 0 {
		return nil, ResUnparsed, ""
	}
	ts, err := time.Parse(time.RFC3339Nano, line[:sp])
	if err != nil {
		return nil, ResUnparsed, ""
	}
	if !p.dedupeUntil.IsZero() {
		if !ts.After(p.dedupeUntil) {
			return nil, ResDuplicate, ""
		}
		p.dedupeUntil = time.Time{}
	}
	if ts.After(p.lastTS) {
		p.lastTS = ts
	}
	payload := line[sp+1:]
	dec := json.NewDecoder(strings.NewReader(payload))
	dec.UseNumber()
	var m map[string]any
	if err := dec.Decode(&m); err != nil || m == nil {
		return nil, ResUnparsed, ""
	}
	if _, err := dec.Token(); err != io.EOF { // мусор после объекта
		return nil, ResUnparsed, ""
	}
	for _, f := range requiredStringFields {
		if _, ok := m[f].(string); !ok {
			schemaProblem = "missing or non-string field " + f
			break
		}
	}
	if _, ok := m["request_id"]; !ok && schemaProblem == "" {
		schemaProblem = "missing field request_id"
	}
	if s, _ := m["service"].(string); schemaProblem == "" && s != p.service {
		schemaProblem = fmt.Sprintf("service mismatch: %q in container of %q", s, p.service)
	}
	p.n++
	m["experiment_id"] = p.exp
	m["record_id"] = fmt.Sprintf("%s:%s:%d", p.exp, p.service, p.n)
	var buf bytes.Buffer
	enc := json.NewEncoder(&buf)
	enc.SetEscapeHTML(false)
	if err := enc.Encode(m); err != nil {
		p.n--
		return nil, ResUnparsed, ""
	}
	return bytes.TrimRight(buf.Bytes(), "\n"), ResRecord, schemaProblem
}

// LogStats: счётчики по сервису (читаются в отчёте).
type LogStats struct {
	Records, Unparsed, SchemaErrors, Duplicates, Reconnects atomic.Int64
}

// LogFollower читает docker logs одного контейнера и переживает его падение и перезапуск.
type LogFollower struct {
	Exp, Service, Container, Docker string
	Since                           time.Time
	Out, Unparsed                   *LineWriter
	Stats                           *LogStats
	proc                            *LineProc
}

func NewLogFollower(exp, service, container, docker string, since time.Time, out, unparsed *LineWriter) *LogFollower {
	return &LogFollower{Exp: exp, Service: service, Container: container, Docker: docker, Since: since,
		Out: out, Unparsed: unparsed, Stats: &LogStats{}, proc: NewLineProc(exp, service)}
}

func (f *LogFollower) handle(line string) {
	out, res, problem := f.proc.Handle(line)
	switch res {
	case ResRecord:
		f.Stats.Records.Add(1)
		if problem != "" {
			f.Stats.SchemaErrors.Add(1)
			fmt.Fprintf(os.Stderr, "collector: %s: schema: %s\n", f.Service, problem)
		}
		if err := f.Out.WriteLine(out); err != nil {
			fmt.Fprintf(os.Stderr, "collector: %s: write: %v\n", f.Service, err)
		}
	case ResUnparsed:
		f.Stats.Unparsed.Add(1)
		_ = f.Unparsed.WriteLine([]byte(f.Service + "\t" + line))
	case ResDuplicate:
		f.Stats.Duplicates.Add(1)
	}
}

// Run крутится, пока жив ctx: следит за логами, после обрыва ждёт запуска контейнера и подключается снова.
func (f *LogFollower) Run(ctx context.Context) {
	since := f.Since
	for ctx.Err() == nil {
		started := time.Now()
		if err := f.followOnce(ctx, since); err != nil && ctx.Err() == nil {
			fmt.Fprintf(os.Stderr, "collector: %s: docker logs: %v\n", f.Service, err)
		}
		if ctx.Err() != nil {
			return
		}
		if time.Since(started) < 300*time.Millisecond { // защита от горячего цикла
			sleepCtx(ctx, 300*time.Millisecond)
		}
		f.waitRunning(ctx)
		if ctx.Err() != nil {
			return
		}
		if t := f.proc.LastTS(); !t.IsZero() {
			since = t
		}
		f.proc.Reconnect()
		f.Stats.Reconnects.Add(1)
	}
}

func (f *LogFollower) followOnce(ctx context.Context, since time.Time) error {
	cmd := exec.CommandContext(ctx, f.Docker, "logs", "--follow", "--timestamps",
		"--since", since.UTC().Format(time.RFC3339Nano), f.Container)
	pr, pw := io.Pipe()
	cmd.Stdout = pw // stdout и stderr в один поток, порядок сохраняется
	cmd.Stderr = pw
	if err := cmd.Start(); err != nil {
		return err
	}
	waitErr := make(chan error, 1)
	go func() {
		err := cmd.Wait()
		pw.Close()
		waitErr <- err
	}()
	br := bufio.NewReaderSize(pr, 1<<20)
	for {
		line, err := br.ReadString('\n')
		if len(line) > 0 {
			f.handle(strings.TrimRight(line, "\r\n"))
		}
		if err != nil {
			break
		}
	}
	<-waitErr
	return nil
}

// waitRunning блокируется, пока контейнер не станет running (или ctx не отменят).
func (f *LogFollower) waitRunning(ctx context.Context) {
	for ctx.Err() == nil {
		out, _ := exec.CommandContext(ctx, f.Docker, "inspect", "-f", "{{.State.Running}}", f.Container).Output()
		if strings.TrimSpace(string(out)) == "true" {
			return
		}
		sleepCtx(ctx, 200*time.Millisecond)
	}
}

func sleepCtx(ctx context.Context, d time.Duration) {
	t := time.NewTimer(d)
	defer t.Stop()
	select {
	case <-ctx.Done():
	case <-t.C:
	}
}
