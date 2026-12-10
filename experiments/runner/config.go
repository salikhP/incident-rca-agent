package runner

import (
	"fmt"
	"os"
	"path/filepath"

	"gopkg.in/yaml.v3"
)

// Config: как достучаться до стенда, сбоев и collector. Файл config/runner.yaml.
// Значения по умолчанию взяты из контракта Testbed v0 (Алижан).
type Config struct {
	Stand     StandConfig     `yaml:"stand"`
	Fault     FaultConfig     `yaml:"fault"`
	Load      LoadConfig      `yaml:"load"`
	Collector CollectorConfig `yaml:"collector"`
	Output    OutputConfig    `yaml:"output"`
	// Пауза между экспериментами, с.
	PauseBetweenS int `yaml:"pause_between_s"`
}

type StandConfig struct {
	// Адреса 4 сервисов с хоста (порты 8080..8083).
	Services      map[string]string `yaml:"services"`
	ReadyPath     string            `yaml:"ready_path"`
	ReadyTimeoutS int               `yaml:"ready_timeout_s"`
	ResetPath     string            `yaml:"reset_path"`
}

type FaultConfig struct {
	FaultsPath string `yaml:"faults_path"`
	// Запас к duration_s, чтобы сбой не снялся сам раньше, чем runner вызовет DELETE.
	ExpiryMarginS int `yaml:"expiry_margin_s"`
	// crash и подъём контейнера: команды, {container} и {service} подставляются.
	Container string   `yaml:"container"`
	KillCmd   []string `yaml:"kill_cmd"`
	StartCmd  []string `yaml:"start_cmd"`
}

type LoadConfig struct {
	// Доли трёх маршрутов Gateway API.
	Weights     LoadWeights `yaml:"weights"`
	ProductIDs  int         `yaml:"product_ids"` // seed: 1..1000
	UserIDs     int         `yaml:"user_ids"`    // seed: 1..500
	MaxItems    int         `yaml:"max_items"`   // позиций в заказе: 1..3
	MaxQty      int         `yaml:"max_qty"`     // qty: 1..3
	TimeoutMs   int         `yaml:"timeout_ms"`
	MaxInflight int         `yaml:"max_inflight"`
}

type LoadWeights struct {
	GetProduct  int `yaml:"get_product"`
	CreateOrder int `yaml:"create_order"`
	GetOrder    int `yaml:"get_order"`
}

type CollectorConfig struct {
	RequireReport   bool `yaml:"require_report"`
	StartupTimeoutS int  `yaml:"startup_timeout_s"`
	// Collector Даулета на один эксперимент, {id} = experiment_id. Останавливается SIGTERM.
	// Пусто = не запускать.
	Cmd []string `yaml:"cmd"`
	// Сколько секунд подождать после recovery, прежде чем остановить collector.
	TailS int `yaml:"tail_s"`
}

type OutputConfig struct {
	// Ответы: <EXP>.json, их читает rca_telemetry.convert.
	GroundTruthDir string `yaml:"ground_truth_dir"`
	// Служебные отчёты runner (нагрузка по фазам, ошибки). Тоже приватные.
	RunsDir string `yaml:"runs_dir"`
	// Куда collector пишет <EXP>/logs.jsonl; нужно для разметки evidence_records. Пусто = не размечать.
	RawDir string `yaml:"raw_dir"`
}

// ReadConfig читает YAML; относительные пути output считаются от папки конфига.
func ReadConfig(path string) (*Config, error) {
	b, err := os.ReadFile(path)
	if err != nil {
		return nil, err
	}
	c := Defaults()
	if err := yaml.Unmarshal(b, c); err != nil {
		return nil, fmt.Errorf("%s: %w", path, err)
	}
	base := filepath.Dir(path)
	for _, p := range []*string{&c.Output.GroundTruthDir, &c.Output.RunsDir, &c.Output.RawDir} {
		if *p != "" && !filepath.IsAbs(*p) {
			*p = filepath.Join(base, *p)
		}
	}
	return c, nil
}

func Defaults() *Config {
	return &Config{
		Stand: StandConfig{
			Services: map[string]string{
				"gateway": "http://localhost:8080", "orders": "http://localhost:8081",
				"inventory": "http://localhost:8082", "payments": "http://localhost:8083",
			},
			ReadyPath: "/health/ready", ReadyTimeoutS: 60, ResetPath: "/internal/reset",
		},
		Fault: FaultConfig{
			FaultsPath: "/internal/faults", ExpiryMarginS: 5,
			Container: "{service}",
			KillCmd:   []string{"docker", "kill", "{container}"},
			StartCmd:  []string{"docker", "start", "{container}"},
		},
		Load: LoadConfig{Weights: LoadWeights{GetProduct: 5, CreateOrder: 3, GetOrder: 2},
			ProductIDs: 1000, UserIDs: 500, MaxItems: 3, MaxQty: 3, TimeoutMs: 10000, MaxInflight: 300},
		Collector: CollectorConfig{TailS: 2},
		Output:    OutputConfig{GroundTruthDir: "ground_truth", RunsDir: "runs"},
	}
}
