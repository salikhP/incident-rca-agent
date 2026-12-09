package main

import (
	"encoding/json"
	"regexp"
	"strings"
	"testing"
	"time"
)

func TestParsePrometheus(t *testing.T) {
	in := `# HELP x help
# TYPE http_requests_total counter
http_requests_total{status="200",route="/api/orders",method="POST"} 42
http_request_duration_seconds_bucket{route="/api/orders",le="+Inf"} 7
http_inflight_requests 3
weird{path="a\"b}c,d",z="1"} 1.5e3
go_gc{} NaN
bad line here
no_value{a="b"}
temp 1 1700000000000
unclosed{a="b 1
`
	s, malformed, skipped := ParsePrometheus(strings.NewReader(in))
	if len(s) != 5 || malformed != 3 || skipped != 1 {
		t.Fatalf("samples=%d malformed=%d skipped=%d: %+v", len(s), malformed, skipped, s)
	}
	if s[0].Name != "http_requests_total" || s[0].Value != 42 || s[0].Labels["route"] != "/api/orders" {
		t.Fatalf("bad first sample %+v", s[0])
	}
	if s[1].Labels["le"] != "+Inf" || s[1].Value != 7 {
		t.Fatalf("le label lost: %+v", s[1])
	}
	if s[2].Name != "http_inflight_requests" || len(s[2].Labels) != 0 {
		t.Fatalf("no-label sample: %+v", s[2])
	}
	if s[3].Labels["path"] != `a"b}c,d` || s[3].Value != 1500 {
		t.Fatalf("escaped label: %+v", s[3])
	}
	if s[4].Name != "temp" || s[4].Value != 1 { // timestamp в конце игнорируется
		t.Fatalf("trailing timestamp: %+v", s[4])
	}
}

func TestCanonicalLabelsSorted(t *testing.T) {
	got := canonicalLabels(map[string]string{"status": "200", "route": "/x", "method": "GET"})
	want := `{"method":"GET","route":"/x","status":"200"}`
	if got != want {
		t.Fatalf("got %s want %s", got, want)
	}
	if canonicalLabels(nil) != "{}" {
		t.Fatal("empty labels must be {}")
	}
}

func line(ts, payload string) string { return ts + " " + payload }

const okLog = `{"ts":"2026-12-07T10:00:00.100Z","level":"info","service":"orders","event":"http_request","request_id":"r1","msg":"ok","latency_ms":12.50}`

func TestLineProcNumberingAndFields(t *testing.T) {
	p := NewLineProc("EXP-001", "orders")
	out, res, prob := p.Handle(line("2026-12-07T10:00:00.100000000Z", okLog))
	if res != ResRecord || prob != "" {
		t.Fatalf("res=%v prob=%q", res, prob)
	}
	var m map[string]any
	if err := json.Unmarshal(out, &m); err != nil {
		t.Fatal(err)
	}
	if m["record_id"] != "EXP-001:orders:1" || m["experiment_id"] != "EXP-001" {
		t.Fatalf("ids: %v", m)
	}
	if !strings.Contains(string(out), `"latency_ms":12.50`) { // число не должно потерять форму
		t.Fatalf("number reformatted: %s", out)
	}
	out, _, _ = p.Handle(line("2026-12-07T10:00:00.200000000Z", okLog))
	if !strings.Contains(string(out), `"record_id":"EXP-001:orders:2"`) {
		t.Fatalf("second record: %s", out)
	}
}

func TestLineProcUnparsedDoesNotConsumeNumber(t *testing.T) {
	p := NewLineProc("EXP-001", "orders")
	for _, bad := range []string{
		"2026-12-07T10:00:00.1Z panic: oops",
		"2026-12-07T10:00:00.1Z {not json}",
		"2026-12-07T10:00:00.1Z " + okLog + " trailing",
		"2026-12-07T10:00:00.1Z [1,2]",
		"no timestamp here",
		"",
	} {
		if _, res, _ := p.Handle(bad); res != ResUnparsed {
			t.Fatalf("%q should be unparsed, got %v", bad, res)
		}
	}
	out, res, _ := p.Handle(line("2026-12-07T10:00:01Z", okLog))
	if res != ResRecord || !strings.Contains(string(out), `"record_id":"EXP-001:orders:1"`) {
		t.Fatalf("numbering must start at 1 after garbage: %s", out)
	}
}

func TestLineProcSchemaProblems(t *testing.T) {
	p := NewLineProc("E", "orders")
	_, res, prob := p.Handle(line("2026-12-07T10:00:00Z", `{"ts":"x","level":"info","service":"payments","event":"e","request_id":null,"msg":"m"}`))
	if res != ResRecord || !strings.Contains(prob, "service mismatch") {
		t.Fatalf("res=%v prob=%q", res, prob)
	}
	_, res, prob = p.Handle(line("2026-12-07T10:00:01Z", `{"ts":"x","service":"orders","event":"e","request_id":null,"msg":"m"}`))
	if res != ResRecord || !strings.Contains(prob, "level") {
		t.Fatalf("missing level: res=%v prob=%q", res, prob)
	}
	// request_id: null допустим (lifecycle)
	_, _, prob = p.Handle(line("2026-12-07T10:00:02Z", `{"ts":"x","level":"info","service":"orders","event":"lifecycle","request_id":null,"msg":"m"}`))
	if prob != "" {
		t.Fatalf("null request_id must be ok: %q", prob)
	}
}

func TestLineProcReconnectDedupe(t *testing.T) {
	p := NewLineProc("E", "orders")
	p.Handle(line("2026-12-07T10:00:01.000000000Z", okLog))
	p.Handle(line("2026-12-07T10:00:02.000000000Z", okLog))
	last := p.LastTS()
	if !last.Equal(time.Date(2026, 12, 7, 10, 0, 2, 0, time.UTC)) {
		t.Fatalf("lastTS=%v", last)
	}
	p.Reconnect()
	// docker --since включает границу: строки <= lastTS приходят повторно
	for _, ts := range []string{"2026-12-07T10:00:01.000000000Z", "2026-12-07T10:00:02.000000000Z"} {
		if _, res, _ := p.Handle(line(ts, okLog)); res != ResDuplicate {
			t.Fatalf("%s must be duplicate, got %v", ts, res)
		}
	}
	out, res, _ := p.Handle(line("2026-12-07T10:00:05.000000000Z", okLog))
	if res != ResRecord || !strings.Contains(string(out), `"record_id":"E:orders:3"`) {
		t.Fatalf("new line after reconnect must continue numbering: %s", out)
	}
	// после первой новой строки отсев выключен
	if _, res, _ := p.Handle(line("2026-12-07T10:00:05.000000000Z", okLog)); res != ResRecord {
		t.Fatalf("dedupe must be one-shot, got %v", res)
	}
}

func TestLineProcNoHTMLEscaping(t *testing.T) {
	p := NewLineProc("E", "orders")
	out, _, _ := p.Handle(line("2026-12-07T10:00:00Z", `{"ts":"x","level":"info","service":"orders","event":"e","request_id":"r","msg":"a<b>&c"}`))
	if !strings.Contains(string(out), `"msg":"a<b>&c"`) {
		t.Fatalf("html escaped: %s", out)
	}
}

func TestParseBytes(t *testing.T) {
	cases := map[string]float64{"55.2MiB": 57881395, "256MiB": 268435456, "0B": 0, "1.5GiB": 1610612736,
		"12kB": 12000, "3KiB": 3072, "10MB": 1e7}
	for in, want := range cases {
		got, ok := ParseBytes(in)
		if !ok || got != want {
			t.Fatalf("%q: got %v ok=%v want %v", in, got, ok, want)
		}
	}
	for _, bad := range []string{"", "abc", "12XX", "--"} {
		if _, ok := ParseBytes(bad); ok {
			t.Fatalf("%q must fail", bad)
		}
	}
}

func TestParseStatsLineSkipsStopped(t *testing.T) {
	r, ok := ParseStatsLine("orders\t12.34%\t55.2MiB / 256MiB")
	if !ok || r.Name != "orders" || r.CPU != 12.34 || r.MemBytes != 57881395 {
		t.Fatalf("%+v ok=%v", r, ok)
	}
	for _, stopped := range []string{
		"orders\t0.00%\t0B / 0B",
		"orders\t--\t-- / --",
		"orders\t1.0%\t",
		"garbage",
	} {
		if _, ok := ParseStatsLine(stopped); ok {
			t.Fatalf("%q must be skipped, not recorded", stopped)
		}
	}
}

func TestParsePairs(t *testing.T) {
	p, err := parsePairs("a=b, c=d ,")
	if err != nil || len(p) != 2 || p[1] != [2]string{"c", "d"} {
		t.Fatalf("%v %v", p, err)
	}
	if _, err := parsePairs("a"); err == nil {
		t.Fatal("must reject pair without =")
	}
}

func TestDefaultMetricsFilter(t *testing.T) {
	re := regexp.MustCompile(defaultMetricsFilter)
	keep := []string{"http_requests_total", "http_request_duration_seconds_bucket", "http_inflight_requests",
		"upstream_requests_total", "upstream_request_duration_seconds_sum", "db_queries_total", "db_pool_acquired_conns",
		"db_pool_acquire_wait_seconds_total", "go_goroutines", "process_cpu_seconds_total", "process_resident_memory_bytes"}
	drop := []string{"go_memstats_alloc_bytes", "go_gc_duration_seconds", "go_info", "process_open_fds",
		"process_start_time_seconds", "promhttp_metric_handler_requests_total", "go_goroutines_extra", "my_http_requests_total"}
	for _, n := range keep {
		if !re.MatchString(n) {
			t.Errorf("%s must be kept", n)
		}
	}
	for _, n := range drop {
		if re.MatchString(n) {
			t.Errorf("%s must be dropped", n)
		}
	}
}
