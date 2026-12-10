// stubstand: стенд-заглушка по контракту Testbed v0.
//
// В Docker (как настоящий стенд; crash через docker kill/start):
//
//	docker compose -f stub/docker-compose.yml up -d --build
//
// Без Docker, все 4 сервиса в одном процессе (crash через управляющий порт 8090):
//
//	go run ./cmd/stubstand -all -logs /tmp/stub-logs
package main

import (
	"flag"
	"fmt"
	"io"
	"log"
	"net/http"
	"os"
	"os/signal"
	"path/filepath"
	"syscall"

	"github.com/salikhP/incident-rca-agent/experiments/stub"
)

var ports = map[string]string{"gateway": "8080", "orders": "8081", "inventory": "8082", "payments": "8083"}
var order = []string{"gateway", "orders", "inventory", "payments"}

func env(k, def string) string {
	if v := os.Getenv(k); v != "" {
		return v
	}
	return def
}

func main() {
	one := flag.String("service", "", "запустить один сервис (режим контейнера)")
	all := flag.Bool("all", false, "запустить все 4 сервиса в одном процессе на 127.0.0.1")
	logs := flag.String("logs", "", "-all: папка для <service>.jsonl (пусто = stdout)")
	control := flag.String("control", "127.0.0.1:8090", "-all: управление: POST /kill/{svc}, POST /start/{svc}")
	flag.Parse()
	opt := stub.DefaultOptions()

	switch {
	case *one != "":
		deps := map[string]string{}
		for n, p := range ports {
			deps[n] = env(map[string]string{"gateway": "GATEWAY_URL", "orders": "ORDERS_URL",
				"inventory": "INVENTORY_URL", "payments": "PAYMENTS_URL"}[n], "http://"+n+":"+p)
		}
		s := stub.NewService(*one, ":"+env("PORT", ports[*one]), deps, opt, os.Stdout)
		if err := s.Start(); err != nil {
			log.Fatal(err)
		}
		wait()
		s.Kill()
	case *all:
		deps := map[string]string{}
		for n, p := range ports {
			deps[n] = "http://127.0.0.1:" + p
		}
		svcs := map[string]*stub.Service{}
		for _, n := range order {
			var w io.Writer = os.Stdout
			if *logs != "" {
				os.MkdirAll(*logs, 0o755)
				f, err := os.OpenFile(filepath.Join(*logs, n+".jsonl"), os.O_CREATE|os.O_APPEND|os.O_WRONLY, 0o644)
				if err != nil {
					log.Fatal(err)
				}
				defer f.Close()
				w = f
			}
			svcs[n] = stub.NewService(n, "127.0.0.1:"+ports[n], deps, opt, w)
			if err := svcs[n].Start(); err != nil {
				log.Fatal(err)
			}
		}
		ctl := http.NewServeMux()
		ctl.HandleFunc("POST /kill/{svc}", func(w http.ResponseWriter, r *http.Request) {
			if s := svcs[r.PathValue("svc")]; s != nil {
				s.Kill()
				return
			}
			http.Error(w, "unknown service", 404)
		})
		ctl.HandleFunc("POST /start/{svc}", func(w http.ResponseWriter, r *http.Request) {
			if s := svcs[r.PathValue("svc")]; s != nil {
				if err := s.Start(); err != nil {
					http.Error(w, err.Error(), 500)
				}
				return
			}
			http.Error(w, "unknown service", 404)
		})
		go func() { log.Fatal(http.ListenAndServe(*control, ctl)) }()
		fmt.Fprintf(os.Stderr, "stubstand: gateway http://127.0.0.1:8080, управление http://%s\n", *control)
		wait()
		for _, s := range svcs {
			s.Kill()
		}
	default:
		flag.Usage()
		os.Exit(2)
	}
}

func wait() {
	sig := make(chan os.Signal, 1)
	signal.Notify(sig, os.Interrupt, syscall.SIGTERM)
	<-sig
}
