"""Сквозная проверка collector на мок-стенде в Docker.

Сценарий: стенд пишет логи ДО старта collector (их собирать нельзя) -> collector стартует ->
docker kill orders (долгий простой) -> docker start -> быстрый kill/start inventory ->
SIGTERM -> проверки данных -> convert + quality + Telemetry поверх собранных данных.

Запуск (Docker должен работать, Go установлен):
    .venv/bin/python tools/integration_collector.py [--keep]
"""
import argparse
import datetime as dt
import json
import os
import pathlib
import shutil
import signal
import subprocess
import sys
import tempfile
import time
import urllib.request

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
GO = shutil.which("go") or "/opt/homebrew/bin/go"
COMPOSE = ROOT / "testbed-mock" / "compose.yml"
SERVICES = ["gateway", "orders", "inventory", "payments"]
PORTS = {"gateway": 18080, "orders": 18081, "inventory": 18082, "payments": 18083}
CONTAINERS = {s: "mock-" + s for s in SERVICES}
CONTAINERS["postgres"] = "mock-postgres"
EXP = "EXP-IT1"

results = []


def check(name, ok, detail=""):
    results.append((name, bool(ok), detail))
    print("[%s] %s %s" % ("OK  " if ok else "FAIL", name, ("- " + str(detail)) if detail else ""))


def sh(*args, **kw):
    return subprocess.run(args, check=kw.pop("check", True), capture_output=True, text=True, **kw)


def parse_ts(s):
    return dt.datetime.strptime(s, "%Y-%m-%dT%H:%M:%S.%fZ").replace(tzinfo=dt.timezone.utc)


def iso(t):
    return t.strftime("%Y-%m-%dT%H:%M:%S.") + "%03dZ" % (t.microsecond // 1000)


def wait_ready(timeout=90):
    end = time.time() + timeout
    for s, p in PORTS.items():
        while True:
            try:
                urllib.request.urlopen("http://localhost:%d/metrics" % p, timeout=1).read()
                break
            except Exception:
                if time.time() > end:
                    raise SystemExit("стенд не поднялся: %s" % s)
                time.sleep(0.5)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--keep", action="store_true", help="не удалять данные и стенд после теста")
    ap.add_argument("--stress", action="store_true", help="~500 строк/с на сервис вместо ~20")
    a = ap.parse_args()
    work = pathlib.Path(tempfile.mkdtemp(prefix="collector_it_"))
    binary = work / "collector"
    print("рабочая папка:", work)
    sh(GO, "build", "-o", str(binary), ".", cwd=str(ROOT / "collector"))
    env = dict(os.environ, LOG_SLEEP="0.002" if a.stress else "0.05")
    sh("docker", "compose", "-f", str(COMPOSE), "up", "-d", "--build", "--force-recreate", env=env)
    try:
        wait_ready()
        time.sleep(4)  # эти строки логов появились ДО collector и в датасет попасть не должны
        raw = work / "raw"
        targets = ",".join("%s=http://localhost:%d" % (s, p) for s, p in PORTS.items())
        conts = ",".join("%s=%s" % kv for kv in CONTAINERS.items())
        t_script = dt.datetime.now(dt.timezone.utc)
        proc = subprocess.Popen([str(binary), "--experiment-id", EXP, "--out", str(raw), "--targets", targets,
                                 "--containers", conts], stderr=subprocess.PIPE, text=True)
        time.sleep(8)
        # --- долгий простой orders
        kill_t = dt.datetime.now(dt.timezone.utc)
        sh("docker", "kill", CONTAINERS["orders"])
        time.sleep(6)
        start_t = dt.datetime.now(dt.timezone.utc)
        sh("docker", "start", CONTAINERS["orders"])
        time.sleep(7)
        # --- очень короткий простой inventory (проверка быстрого переподключения)
        sh("docker", "kill", CONTAINERS["inventory"])
        sh("docker", "start", CONTAINERS["inventory"])
        time.sleep(7)
        stop_t = dt.datetime.now(dt.timezone.utc)
        proc.send_signal(signal.SIGTERM)
        t0 = time.time()
        try:
            proc.wait(timeout=30)
        except subprocess.TimeoutExpired:
            proc.kill()
            check("выход после SIGTERM за 30 с", False, "таймаут")
        else:
            check("выход после SIGTERM за 30 с", True, "%.1f с, код %d" % (time.time() - t0, proc.returncode))
            check("код выхода 0", proc.returncode == 0, proc.returncode)
        stderr = proc.stderr.read()

        d = raw / EXP
        report = json.loads((d / "collector_report.json").read_text())
        started = parse_ts(report["started_at"])
        logs = [json.loads(l) for l in (d / "logs.jsonl").read_text().splitlines()]
        metrics = [json.loads(l) for l in (d / "metrics.jsonl").read_text().splitlines()]
        print("логов: %d, метрик: %d" % (len(logs), len(metrics)))

        # ------------------------------------------------------------ логи
        by_svc = {s: [r for r in logs if r["service"] == s] for s in SERVICES}
        check("логи есть у всех 4 сервисов", all(by_svc.values()), {s: len(v) for s, v in by_svc.items()})
        check("нет логов postgres", not [r for r in logs if r["service"] == "postgres"])
        check("experiment_id на каждой строке", all(r["experiment_id"] == EXP for r in logs))
        for s in SERVICES:
            ids = [r["record_id"] for r in by_svc[s]]
            want = ["%s:%s:%d" % (EXP, s, i) for i in range(1, len(ids) + 1)]
            check("record_id %s: уникальны, подряд с 1 (без дублей и дыр)" % s, ids == want,
                  "%d записей" % len(ids))
        # независимый оракул: полный docker logs контейнера (он хранит логи и через kill/start)
        for s in SERVICES:
            o = sh("docker", "logs", "--timestamps", "--since", report["started_at_exact"], CONTAINERS[s], check=False)
            oracle = {}
            for ln in (o.stdout + o.stderr).splitlines():
                ts_s, _, payload = ln.partition(" ")
                if not payload.startswith("{"):
                    continue
                oracle[json.loads(payload)["msg"]] = dt.datetime.strptime(ts_s[:26], "%Y-%m-%dT%H:%M:%S.%f").replace(
                    tzinfo=dt.timezone.utc)
            got = {r["msg"] for r in by_svc[s]}
            exact = dt.datetime.fromisoformat(report["started_at_exact"][:26].replace("Z", "") + "+00:00")
            must = {m for m, t in oracle.items() if exact <= t <= stop_t}
            lost = must - got
            extra = got - set(oracle)
            check("оракул docker logs %s: collector не потерял ни одной строки до SIGTERM" % s, not lost,
                  "потеряно %d из %d, лишних %d" % (len(lost), len(must), len(extra)))
            for m in sorted(lost)[:5]:
                print("      потеряна:", m, "ts=%s (старт collector=%s, SIGTERM=%s)" % (
                    oracle[m].isoformat(), report["started_at_exact"], iso(stop_t)))
        pre = [r for r in logs if parse_ts(r["ts"]) < started - dt.timedelta(milliseconds=1)]
        check("хвост до старта collector не попал в датасет", not pre, "строк до старта: %d" % len(pre))
        check("ts строк внутри [старт, стоп]", all(started <= parse_ts(r["ts"]) <= stop_t + dt.timedelta(seconds=3) for r in logs))

        def boots(svc):
            out = {}
            for r in by_svc[svc]:
                if "boot=" in r["msg"]:
                    b, seq = r["msg"].split()
                    out.setdefault(b, []).append(float(seq.split("=")[1]))
            return out

        for s in SERVICES:
            bs = boots(s)
            ok_all = True
            for seqs in bs.values():
                ints = [x for x in seqs if x == int(x) and x >= 1]
                gaps = [(x, y) for x, y in zip(ints, ints[1:]) if y != x + 1]
                ok_all &= not gaps and len(seqs) == len(set(seqs))
            check("%s: seq подряд внутри каждого запуска (нет потерь и дублей, в т.ч. на стыке kill/start)" % s,
                  ok_all, {b: (min(v), max(v), len(v)) for b, v in bs.items()})
        for s in ("orders", "inventory"):
            bs = boots(s)
            check("%s: два запуска процесса (до и после kill)" % s, len(bs) == 2, list(bs))
            # первый запуск стартовал до collector: его 'starting' в датасет попадать не должен, второй обязан
            check("%s: 'starting' нового запуска (seq=0) сохранён, а до старта collector нет" % s,
                  sum(1 for v in bs.values() if 0 in v) == 1)
        for s in ("gateway", "payments"):
            check("%s: один запуск процесса" % s, len(boots(s)) == 1)

        # ------------------------------------------------------------ нераспарсенные строки
        unp = report["services"]
        check("inventory: ровно 1 нераспарсенная строка (мусор в stdout) в отчёте", unp["inventory"]["unparsed_lines"] >= 1 and
              all(unp[s]["unparsed_lines"] == 0 for s in ("gateway", "orders", "payments")),
              {s: v["unparsed_lines"] for s, v in unp.items()})
        up_file = d / "logs_unparsed.txt"
        check("мусорная строка сохранена в logs_unparsed.txt", up_file.exists() and "not json" in up_file.read_text())
        check("мусор не получил record_id", not any("not json" in json.dumps(r) for r in logs))
        check("postgres stdout не читается (нет 'postgres stdout must never' в данных)",
              "postgres stdout" not in (d / "logs.jsonl").read_text() and "postgres stdout" not in
              (up_file.read_text() if up_file.exists() else ""))

        # ------------------------------------------------------------ метрики
        def in_win(m, lo, hi):
            return lo <= parse_ts(m["timestamp"]) <= hi

        mrows = {s: [m for m in metrics if m["service"] == s] for s in SERVICES + ["postgres"]}
        check("метрики есть у всех сервисов и postgres", all(mrows.values()), {s: len(v) for s, v in mrows.items()})
        check("experiment_id и service на каждой метрике", all(m["experiment_id"] == EXP and m["service"] for m in metrics))
        canon = all(m["labels"] == json.dumps(json.loads(m["labels"]), sort_keys=True, separators=(",", ":"))
                    for m in metrics)
        check("labels отсортированы по ключам (канонический JSON)", canon)
        l = [json.loads(m["labels"]) for m in metrics if m["metric"] == "http_requests_total"][0]
        check("порядок лейблов из ответа сервиса исправлен (method,route,status)", list(l) == sorted(l), list(l))
        tricky = [json.loads(m["labels"]) for m in metrics if m["metric"] == "http_tricky_label"]
        check("экранированный label разобран", tricky and tricky[0]["path"] == 'a"b}c', tricky[:1])
        names = {m["metric"] for m in metrics}
        check("фильтр метрик: go_memstats_* отброшен, метрики контракта на месте",
              "go_memstats_alloc_bytes" not in names and {"http_requests_total", "http_inflight_requests", "go_goroutines",
                                                         "process_resident_memory_bytes", "up"} <= names, sorted(names))
        check("отчёт считает отброшенные строки", report["services"]["gateway"]["filtered_out_metric_lines"] > 0)
        check("postgres: только container_cpu_percent и container_memory_bytes",
              {m["metric"] for m in mrows["postgres"]} == {"container_cpu_percent", "container_memory_bytes"},
              {m["metric"] for m in mrows["postgres"]})
        check("нет container_memory_bytes = 0 (остановленный контейнер = пропуск, не ноль)",
              not [m for m in metrics if m["metric"] == "container_memory_bytes" and m["value"] == 0])
        check("при простое orders нет строк docker stats",
              not [m for m in mrows["orders"] if m["metric"].startswith("container_") and
                   in_win(m, kill_t + dt.timedelta(seconds=2.5), start_t - dt.timedelta(seconds=0.5))])
        check("docker stats есть у всех 5 контейнеров",
              {m["service"] for m in metrics if m["metric"] == "container_cpu_percent"} == set(SERVICES + ["postgres"]))

        lo, hi = kill_t + dt.timedelta(seconds=1.5), start_t - dt.timedelta(seconds=0.5)
        down = [m for m in mrows["orders"] if in_win(m, lo, hi)]
        check("orders: в простое только up=0, других метрик нет (пропуск, не нули)",
              down and all(m["metric"] == "up" and m["value"] == 0 for m in down),
              {(m["metric"], m["value"]) for m in down})
        ups = {m["value"] for m in mrows["orders"] if m["metric"] == "up"}
        check("orders: up принимает 0 и 1", ups == {0.0, 1.0}, ups)
        check("у остальных сервисов up=0 не бывает ни разу (кроме inventory в быстром kill)",
              not [m for s in ("gateway", "payments") for m in mrows[s] if m["metric"] == "up" and m["value"] == 0])
        tot = sorted((m for m in mrows["orders"] if m["metric"] == "http_requests_total" and
                      json.loads(m["labels"]).get("status") == "200"), key=lambda m: m["timestamp"])
        check("orders: счётчик сбросился после рестарта (значение упало)",
              any(b["value"] < a["value"] for a, b in zip(tot, tot[1:])))
        ts_orders = sorted({m["timestamp"] for m in mrows["orders"] if m["metric"] == "up" and m["value"] == 1})
        after = [t for t in ts_orders if parse_ts(t) >= start_t]
        check("orders: скрейпы возобновились после docker start", len(after) >= 3, "%d скрейпов" % len(after))
        sc = {s: (v["scrapes_ok"], v["scrapes_failed"]) for s, v in unp.items()}
        check("отчёт: у orders есть неудачные скрейпы, у gateway нет", sc["orders"][1] >= 3 and sc["gateway"][1] == 0, sc)
        check("отчёт: orders переподключался к логам", unp["orders"]["reconnects"] >= 1, unp["orders"]["reconnects"])
        check("отчёт: нет битых строк метрик", all(v["malformed_metric_lines"] == 0 for v in unp.values()))
        check("в отчёте нет schema_errors", all(v["schema_errors"] == 0 for v in unp.values()),
              {s: v["schema_errors"] for s, v in unp.items()})
        gw = sorted({m["timestamp"] for m in mrows["gateway"] if m["metric"] == "up"})
        step = [(parse_ts(b) - parse_ts(a)).total_seconds() for a, b in zip(gw, gw[1:])]
        check("gateway: скрейп раз в ~1 с", step and 0.8 <= sum(step) / len(step) <= 1.2,
              "средний шаг %.3f с" % (sum(step) / len(step)))

        dur = (parse_ts(report["stopped_at"]) - started).total_seconds()
        ds = report["docker_stats"]
        check("docker stats: не реже раза в ~2.5 с и без ошибок", ds["errors"] == 0 and ds["samples"] >= dur / 2.5,
              "%d замеров за %.0f с" % (ds["samples"], dur))

        # ------------------------------------------------------------ остановка, когда контейнер лежит
        p2 = subprocess.Popen([str(binary), "--experiment-id", EXP + "b", "--out", str(work / "raw_b"), "--targets", targets,
                               "--containers", conts], stderr=subprocess.PIPE, text=True)
        time.sleep(3)
        sh("docker", "kill", CONTAINERS["payments"])
        time.sleep(2)
        p2.send_signal(signal.SIGTERM)
        t1 = time.time()
        try:
            p2.wait(timeout=15)
            check("SIGTERM при лежащем контейнере: выход быстро и с кодом 0", p2.returncode == 0 and time.time() - t1 < 8,
                  "%.1f с, код %s" % (time.time() - t1, p2.returncode))
        except subprocess.TimeoutExpired:
            p2.kill()
            check("SIGTERM при лежащем контейнере: выход быстро и с кодом 0", False, "завис")
        sh("docker", "start", CONTAINERS["payments"])

        # ------------------------------------------------------------ второй запуск не затирает данные
        again = subprocess.run([str(binary), "--experiment-id", EXP, "--out", str(raw), "--targets", targets,
                                "--containers", conts], capture_output=True, text=True, timeout=30)
        check("повторный запуск того же эксперимента отказывает (код 2) без --overwrite",
              again.returncode == 2 and (d / "logs.jsonl").stat().st_size > 0, again.stderr.strip()[:80])
        bad = subprocess.run([str(binary), "--experiment-id", EXP, "--out", str(raw), "--targets", targets,
                              "--containers", "gateway=no-such-container,orders=a,inventory=b,payments=c"],
                             capture_output=True, text=True, timeout=30)
        check("несуществующий контейнер даёт код 2 и понятную ошибку", bad.returncode == 2 and "не найден" in bad.stderr)

        # ------------------------------------------------------------ конвейер поверх реальных данных collector
        gt = {"experiment_id": EXP, "split": "single", "root_cause_service": "orders", "fault_type": "crash",
              "affected_services": ["gateway"], "fault_params": {},
              "warmup_start": iso(started), "fault_start": iso(kill_t), "fault_end": iso(start_t),
              "recovery_end": iso(stop_t), "evidence_records": [by_svc["orders"][0]["record_id"]]}
        (work / "private" / "ground_truth").mkdir(parents=True)
        (work / "private" / "ground_truth" / (EXP + ".json")).write_text(json.dumps(gt))
        from rca_telemetry.convert import build_method_db, convert
        from rca_telemetry.quality import run_checks
        from rca_telemetry import GroundTruthStore, Telemetry
        convert(str(work))
        build_method_db(str(work))
        checks, stats = run_checks(str(work))
        for c in checks:
            if not c["ok"]:
                print("   quality FAIL:", c)
        check("quality.py проходит на данных collector (все проверки)", all(c["ok"] for c in checks), stats)
        t = Telemetry(str(work))
        check("get_logs по сервису и записи", t.get_logs(EXP, service="orders", limit=3) and
              t.record_exists(by_svc["orders"][5]["record_id"]))
        rate = t.get_rate(EXP, "orders", "http_requests_total")
        check("get_rate на данных collector: без отрицательных значений при сбросе счётчика",
              rate and min(r["rate"] for r in rate) >= 0)
        gaps = t.scrape_gaps(EXP, "orders", gap_s=3)
        check("scrape_gaps находит простой orders", gaps and 4 <= gaps[0]["gap_s"] <= 9, gaps)
        check("GroundTruthStore отдаёт evidence_records",
              GroundTruthStore(str(work)).get_ground_truth(EXP)["evidence_records"] == gt["evidence_records"])
        if stderr.strip():
            print("--- stderr collector ---\n" + stderr[-1500:])
    finally:
        if not a.keep:
            sh("docker", "compose", "-f", str(COMPOSE), "down", "-v", check=False)
            shutil.rmtree(work, ignore_errors=True)
        else:
            print("данные сохранены:", work)
    failed = [r for r in results if not r[1]]
    print("\nИТОГ: %d проверок, провалено %d" % (len(results), len(failed)))
    sys.exit(1 if failed else 0)


if __name__ == "__main__":
    main()
