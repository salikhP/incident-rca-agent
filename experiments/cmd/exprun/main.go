// exprun: CLI для экспериментов.
//
//	exprun gen   -out scenarios/experiments.yaml [-seed 42]      сгенерировать 170 сценариев
//	exprun check -scenarios scenarios/experiments.yaml           проверить YAML
//	exprun run   -config config/runner.yaml -scenarios ... [-only EXP-001,EXP-002] [-resume] [-dry-run]
//	exprun demo  -config config/runner.yaml -service inventory -fault high_latency -param latency_ms=1500
//	exprun report -config config/runner.yaml
//	exprun label  -config config/runner.yaml
package main

import (
	"context"
	"encoding/json"
	"errors"
	"flag"
	"fmt"
	"io"
	"os"
	"os/signal"
	"path/filepath"
	"sort"
	"strconv"
	"strings"
	"syscall"

	"github.com/salikhP/incident-rca-agent/experiments/runner"
	"github.com/salikhP/incident-rca-agent/experiments/scenario"
)

func usage() {
	fmt.Fprintln(os.Stderr, `Использование:
  exprun gen   -out scenarios/experiments.yaml [-seed 42] [-tuning 30 -single 100 -cascade 40]
  exprun check -scenarios scenarios/experiments.yaml
  exprun run   -config config/runner.yaml -scenarios scenarios/experiments.yaml [-only EXP-001,EXP-002] [-resume] [-dry-run]
  exprun demo  -config config/runner.yaml -service inventory -fault high_latency -param latency_ms=1500 [-id DEMO-001]
  exprun report -config config/runner.yaml                    сводка прогона: что упало, дошли ли каскады до gateway
  exprun label  -config config/runner.yaml [-only EXP-001]    переразметить evidence_records по логам collector`)
	os.Exit(2)
}

func main() {
	if len(os.Args) < 2 {
		usage()
	}
	var err error
	switch os.Args[1] {
	case "gen":
		err = cmdGen(os.Args[2:])
	case "check":
		err = cmdCheck(os.Args[2:])
	case "run":
		err = cmdRun(os.Args[2:])
	case "demo":
		err = cmdDemo(os.Args[2:])
	case "report":
		err = cmdReport(os.Args[2:])
	case "label":
		err = cmdLabel(os.Args[2:])
	default:
		usage()
	}
	if err != nil {
		fmt.Fprintln(os.Stderr, "ошибка:", err)
		os.Exit(1)
	}
}

var defaultDefaults = scenario.Defaults{
	Load:     scenario.Load{RPS: 20},
	Duration: scenario.Duration{Warmup: 30, Fault: 60, Recovery: 15},
}

func cmdGen(args []string) error {
	fs := flag.NewFlagSet("gen", flag.ExitOnError)
	out := fs.String("out", "scenarios/experiments.yaml", "куда записать YAML")
	seed := fs.Int64("seed", 42, "seed генератора")
	p := scenario.DefaultPlan
	fs.IntVar(&p.Tuning, "tuning", p.Tuning, "сколько tuning")
	fs.IntVar(&p.Single, "single", p.Single, "сколько single")
	fs.IntVar(&p.Cascade, "cascade", p.Cascade, "сколько cascade")
	rps := fs.Float64("rps", defaultDefaults.Load.RPS, "нагрузка по умолчанию, запросов в секунду")
	w := fs.Int("warmup", defaultDefaults.Duration.Warmup, "warmup, с")
	f := fs.Int("fault-s", defaultDefaults.Duration.Fault, "длительность сбоя, с")
	r := fs.Int("recovery", defaultDefaults.Duration.Recovery, "recovery, с")
	fs.Parse(args)
	d := scenario.Defaults{Load: scenario.Load{RPS: *rps}, Duration: scenario.Duration{Warmup: *w, Fault: *f, Recovery: *r}}
	file := scenario.Generate(*seed, p, d)
	header := "# Сгенерировано: exprun gen -seed " + strconv.FormatInt(*seed, 10) + "\n" +
		"# Длительности в секундах. Параметры сбоев черновые, уточнить на пилоте со стендом.\n" +
		"# Файл содержит ответы: методам и агенту его не показывать.\n"
	if err := file.Save(*out, header); err != nil {
		return err
	}
	saved, err := loadScenarios(*out) // перечитываем и проверяем то, что записали
	if err != nil {
		return err
	}
	fmt.Printf("записано %d экспериментов в %s\n", len(saved.Experiments), *out)
	printCounts(saved)
	return nil
}

func printCounts(f *scenario.File) {
	bySplit, byType := f.Counts()
	fmt.Print("по split:")
	for _, k := range scenario.SortedKeys(bySplit) {
		fmt.Printf(" %s=%d", k, bySplit[k])
	}
	fmt.Print("\nпо типу сбоя:")
	for _, k := range scenario.SortedKeys(byType) {
		fmt.Printf(" %s=%d", k, byType[k])
	}
	fmt.Println()
}

func loadScenarios(path string) (*scenario.File, error) {
	f, err := scenario.LoadFile(path)
	if err != nil {
		return nil, err
	}
	if errs := f.Validate(); len(errs) > 0 {
		return nil, joinErrs(errs)
	}
	return f, nil
}

func cmdCheck(args []string) error {
	fs := flag.NewFlagSet("check", flag.ExitOnError)
	path := fs.String("scenarios", "scenarios/experiments.yaml", "YAML со сценариями")
	fs.Parse(args)
	f, err := loadScenarios(*path)
	if err != nil {
		return err
	}
	fmt.Printf("%s: %d экспериментов, ошибок нет\n", *path, len(f.Experiments))
	printCounts(f)
	return nil
}

func signalCtx() (context.Context, context.CancelFunc) {
	return signal.NotifyContext(context.Background(), os.Interrupt, syscall.SIGTERM)
}

func cmdRun(args []string) error {
	fs := flag.NewFlagSet("run", flag.ExitOnError)
	cfgPath := fs.String("config", "config/runner.yaml", "настройки стенда")
	path := fs.String("scenarios", "scenarios/experiments.yaml", "YAML со сценариями")
	only := fs.String("only", "", "только эти id через запятую")
	resume := fs.Bool("resume", false, "пропустить эксперименты, у которых уже есть ground truth")
	dry := fs.Bool("dry-run", false, "только показать план, стенд не трогать")
	fs.Parse(args)
	f, err := loadScenarios(*path)
	if err != nil {
		return err
	}
	cfg, err := runner.ReadConfig(*cfgPath)
	if err != nil {
		return err
	}
	opt := runner.Options{Resume: *resume, Only: map[string]bool{}}
	for _, id := range strings.Split(*only, ",") {
		if id = strings.TrimSpace(id); id != "" {
			opt.Only[id] = true
		}
	}
	if *dry {
		total := 0.0
		count := 0
		preview := runner.New(cfg, io.Discard)
		for _, e := range f.Experiments {
			if len(opt.Only) > 0 && !opt.Only[e.ID] {
				continue
			}
			if *resume && preview.IsComplete(e) {
				continue
			}
			count++
			d := e.Duration
			total += float64(d.Warmup + d.Fault + d.Recovery + cfg.PauseBetweenS)
			if len(cfg.Collector.Cmd) > 0 {
				total += float64(cfg.Collector.TailS) + 1.5
			}
			fmt.Printf("%s %-7s %-18s %-9s %v rps=%g %d/%d/%d с\n", e.ID, e.Split, e.Fault.Type, e.Fault.Service,
				e.Fault.Params, e.Load.RPS, d.Warmup, d.Fault, d.Recovery)
		}
		if count > 0 {
			total -= float64(cfg.PauseBetweenS)
		}
		fmt.Printf("estimated %.2f h including collector tail/drain; reset/startup extra\n", total/3600)
		return nil
	}
	ctx, cancel := signalCtx()
	defer cancel()
	r := runner.New(cfg, os.Stdout)
	ok, failed, err := r.RunAll(ctx, f.Experiments, opt)
	fmt.Printf("готово: успешно %d, с ошибкой %d\n", ok, failed)
	if failed > 0 && err == nil {
		err = fmt.Errorf("%d экспериментов с ошибкой, см. %s; повторить: exprun run ... -resume", failed, cfg.Output.RunsDir)
	}
	return err
}

type params map[string]any

func (p params) String() string { return fmt.Sprint(map[string]any(p)) }
func (p params) Set(s string) error {
	k, v, ok := strings.Cut(s, "=")
	if !ok {
		return fmt.Errorf("ожидалось ключ=значение, получено %q", s)
	}
	if i, err := strconv.Atoi(v); err == nil {
		p[k] = i
	} else if x, err := strconv.ParseFloat(v, 64); err == nil {
		p[k] = x
	} else {
		p[k] = v
	}
	return nil
}

// demo: один эксперимент с параметрами из командной строки (для живой защиты).
func cmdDemo(args []string) error {
	fs := flag.NewFlagSet("demo", flag.ExitOnError)
	cfgPath := fs.String("config", "config/runner.yaml", "настройки стенда")
	id := fs.String("id", "DEMO-001", "experiment_id")
	split := fs.String("split", "single", "tuning | single | cascade")
	svc := fs.String("service", "inventory", "сервис-виновник")
	ft := fs.String("fault", "high_latency", "тип сбоя")
	p := params{}
	fs.Var(p, "param", "параметр сбоя ключ=значение, можно несколько раз")
	rps := fs.Float64("rps", 20, "запросов в секунду")
	w := fs.Int("warmup", 30, "warmup, с")
	fd := fs.Int("fault-s", 30, "длительность сбоя, с")
	rec := fs.Int("recovery", 15, "recovery, с")
	noReset := fs.Bool("no-reset", false, "не сбрасывать стенд перед запуском")
	fs.Parse(args)
	cfg, err := runner.ReadConfig(*cfgPath)
	if err != nil {
		return err
	}
	f := &scenario.File{Version: 2, Experiments: []scenario.Experiment{{
		ID: *id, Split: *split,
		Fault:    scenario.Fault{Service: *svc, Type: *ft, Params: p},
		Load:     &scenario.Load{RPS: *rps},
		Duration: &scenario.Duration{Warmup: *w, Fault: *fd, Recovery: *rec},
	}}}
	if errs := f.Validate(); len(errs) > 0 {
		return joinErrs(errs)
	}
	ctx, cancel := signalCtx()
	defer cancel()
	r := runner.New(cfg, os.Stdout)
	r.SkipReset = *noReset
	s := r.RunOne(ctx, f.Experiments[0])
	if s.Status != "ok" {
		return errors.New(s.Error)
	}
	fmt.Println("ground truth:", s.GroundTruth)
	return nil
}

// joinErrs показывает первые 20 ошибок, чтобы не заливать экран.
func joinErrs(errs []error) error {
	if len(errs) > 20 {
		errs = append(errs[:20:20], fmt.Errorf("... и ещё %d", len(errs)-20))
	}
	return errors.Join(errs...)
}

func cmdReport(args []string) error {
	fs := flag.NewFlagSet("report", flag.ExitOnError)
	cfgPath := fs.String("config", "config/runner.yaml", "настройки (берётся output.runs_dir)")
	fs.Parse(args)
	cfg, err := runner.ReadConfig(*cfgPath)
	if err != nil {
		return err
	}
	files, _ := filepath.Glob(filepath.Join(cfg.Output.RunsDir, "*.json"))
	sort.Strings(files)
	if len(files) == 0 {
		return fmt.Errorf("нет отчётов в %s", cfg.Output.RunsDir)
	}
	fmt.Printf("%-8s %-7s %-18s %-9s %-6s %-14s %-16s %-8s %-6s %s\n", "id", "split", "fault", "service", "status",
		"gw 5xx %", "gw p95 мс", "дошёл", "доказ.", "заметка")
	var ok, failed, casc, cascOK, single, singleOK, noEv int
	for _, f := range files {
		b, err := os.ReadFile(f)
		if err != nil {
			return err
		}
		var s runner.RunSummary
		if err := json.Unmarshal(b, &s); err != nil {
			return fmt.Errorf("%s: %w", f, err)
		}
		w, fl := s.Phases["warmup"], s.Phases["fault"]
		note := s.Note
		if s.Error != "" {
			note = s.Error
		}
		if s.EvidenceError != "" {
			note = strings.TrimSpace(note + " " + s.EvidenceError)
		}
		fmt.Printf("%-8s %-7s %-18s %-9s %-6s %5.1f -> %-6.1f %6.0f -> %-6.0f %-8v %-6d %s\n", s.ExperimentID, s.Split,
			s.FaultType, s.Service, s.Status, 100*w.ErrorRate, 100*fl.ErrorRate, w.P95Ms, fl.P95Ms, s.GatewayDegraded,
			s.EvidenceRecords+s.MetricEvidenceRecords, note)
		if s.Status != "ok" {
			failed++
			continue
		}
		ok++
		if s.EvidenceRecords+s.MetricEvidenceRecords == 0 {
			noEv++
		}
		if s.Split == "cascade" {
			casc++
			if s.GatewayDegraded {
				cascOK++
			}
		} else {
			single++
			if s.GatewayDegraded {
				singleOK++
			}
		}
	}
	fmt.Printf("\nуспешно %d, с ошибкой %d; каскадов дошло до gateway %d из %d; одиночных заметно на gateway %d из %d; без доказательств %d\n",
		ok, failed, cascOK, casc, singleOK, single, noEv)
	return nil
}

func cmdLabel(args []string) error {
	fs := flag.NewFlagSet("label", flag.ExitOnError)
	cfgPath := fs.String("config", "config/runner.yaml", "настройки (ground_truth_dir и raw_dir)")
	only := fs.String("only", "", "только эти id через запятую")
	fs.Parse(args)
	cfg, err := runner.ReadConfig(*cfgPath)
	if err != nil {
		return err
	}
	files, _ := filepath.Glob(filepath.Join(cfg.Output.GroundTruthDir, "*.json"))
	sort.Strings(files)
	for _, f := range files {
		b, err := os.ReadFile(f)
		if err != nil {
			return err
		}
		var gt scenario.GroundTruth
		if err := json.Unmarshal(b, &gt); err != nil {
			return fmt.Errorf("%s: %w", f, err)
		}
		if *only != "" && !strings.Contains(","+*only+",", ","+gt.ExperimentID+",") {
			continue
		}
		if err := scenario.LabelEvidence(cfg.Output.RawDir, &gt); err != nil {
			fmt.Printf("%s: %v\n", gt.ExperimentID, err)
		}
		if _, err := gt.Write(cfg.Output.GroundTruthDir); err != nil {
			return err
		}
		fmt.Printf("%s: %d доказательств\n", gt.ExperimentID, len(gt.EvidenceRecords))
	}
	return nil
}
