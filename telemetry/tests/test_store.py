import subprocess
import sys

import pytest

from rca_telemetry import GroundTruthStore, Telemetry
from rca_telemetry.convert import build_method_db, convert
from rca_telemetry.quality import run_checks

ROOT = __file__.rsplit("/tests/", 1)[0]


@pytest.fixture(scope="module")
def data(tmp_path_factory):
    d = str(tmp_path_factory.mktemp("data"))
    subprocess.run([sys.executable, ROOT + "/tools/mock_data.py", "--out", d], check=True, capture_output=True)
    convert(d)
    build_method_db(d)
    return d


def test_quality_checks_pass(data):
    checks, _ = run_checks(data)
    assert all(c["ok"] for c in checks), [c for c in checks if not c["ok"]]


def test_record_id_format_and_exists(data):
    t = Telemetry(data)
    rows = t.get_logs("EXP-001", service="orders", limit=5)
    assert rows and all(r["record_id"].startswith("EXP-001:orders:") for r in rows)
    assert t.record_exists(rows[0]["record_id"])
    assert not t.record_exists("EXP-001:orders:99999999")


def test_filters(data):
    t = Telemetry(data)
    rows = t.get_logs("EXP-001", service="orders", event="upstream_call", outcome="timeout", limit=50)
    assert rows and all(r["target"] == "inventory" for r in rows)
    w = t.get_window("EXP-001")
    assert all(w["from"] <= r["ts"] <= w["to"] for r in t.get_logs("EXP-001", t_from=w["from"], t_to=w["to"], limit=500))


def test_methods_cannot_see_ground_truth(data):
    assert not hasattr(Telemetry(data), "get_ground_truth")
    assert GroundTruthStore(data).get_ground_truth("EXP-003")["fault_type"] == "crash"


def test_crash_gap_is_missing_not_zero(data):
    t = Telemetry(data)
    gaps = t.scrape_gaps("EXP-003", "payments")
    assert gaps and gaps[0]["gap_s"] > 20
    assert t.scrape_gaps("EXP-003", "gateway") == []


def test_rate_survives_counter_reset(data):
    t = Telemetry(data)
    rate = t.get_rate("EXP-003", "payments", "http_requests_total")
    assert rate and all(r["rate"] >= 0 for r in rate)


def test_quantile_rises_during_fault(data):
    t = Telemetry(data)
    gt = GroundTruthStore(data).get_ground_truth("EXP-001")
    before = t.get_quantile("EXP-001", "inventory", "http_request_duration_seconds", 0.95, t_to=gt["fault_start"])
    during = t.get_quantile("EXP-001", "inventory", "http_request_duration_seconds", 0.95,
                            t_from=gt["fault_start"], t_to=gt["fault_end"])
    assert before < 0.1 < during


def test_check_quote(data):
    t = Telemetry(data)
    r = t.get_logs("EXP-001", service="orders", outcome="timeout", limit=1)[0]
    ok = t.check_quote(r["record_id"], service="orders", quote="deadline exceeded")
    assert ok == {"exists": True, "service_ok": True, "quote_ok": True}
    assert t.check_quote(r["record_id"], service="payments")["service_ok"] is False


def test_metric_evidence_needs_labels(data):
    t = Telemetry(data)
    m = t.get_metrics("EXP-001", "gateway", "http_requests_total", labels={"status": "200"}, limit=1)[0]
    lab = {"route": __import__("json").loads(m["labels"])["route"], "status": "200"}
    ok = t.check_metric_evidence("EXP-001", "gateway", "http_requests_total", m["timestamp"], labels=lab, value=m["value"])
    assert ok["exists"] and ok["value_ok"]
    assert not t.check_metric_evidence("EXP-001", "gateway", "http_requests_total", m["timestamp"], labels={"status": "999"})["exists"]


def test_window_is_precomputed_and_stable(data):
    t = Telemetry(data)
    assert t.get_window("EXP-001") == t.get_window("EXP-001")
    gt = GroundTruthStore(data).get_ground_truth("EXP-001")
    w = t.get_window("EXP-001")
    assert w["from"] <= gt["fault_start"] and w["to"] >= gt["fault_end"]


def test_window_padding_ranges(tmp_path):
    import datetime as dt
    d = str(tmp_path)
    subprocess.run([sys.executable, ROOT + "/tools/mock_data.py", "--out", d, "--warmup", "100", "--recovery", "100"],
                   check=True, capture_output=True)
    convert(d)
    build_method_db(d)
    f = lambda x: dt.datetime.strptime(x, "%Y-%m-%dT%H:%M:%S.%fZ")
    gt, w = GroundTruthStore(d).get_ground_truth("EXP-001"), Telemetry(d).get_window("EXP-001")
    assert 20 <= (f(gt["fault_start"]) - f(w["from"])).total_seconds() <= 28
    assert 5 <= (f(w["to"]) - f(gt["fault_end"])).total_seconds() <= 12


def test_methods_cannot_read_ground_truth_via_sql(data):
    t = Telemetry(data)
    with pytest.raises(Exception):
        t.con.execute("SELECT * FROM read_parquet('%s/private/experiments.parquet')" % data)
    with pytest.raises(Exception):
        t.con.execute("SELECT * FROM experiments")
    with pytest.raises(Exception):
        t.con.execute("SET enable_external_access = true")


def test_up_zero_when_crashed(data):
    t = Telemetry(data)
    ups = t.get_metrics("EXP-003", "payments", "up", limit=500)
    assert {u["value"] for u in ups} == {0.0, 1.0}
    assert t.get_metrics("EXP-003", "gateway", "up", limit=500) and \
        {u["value"] for u in t.get_metrics("EXP-003", "gateway", "up", limit=500)} == {1.0}


def test_ground_truth_evidence_records(data):
    g = GroundTruthStore(data)
    gt = g.get_ground_truth("EXP-001")
    assert gt["evidence_records"] and all(r.startswith("EXP-001:") for r in gt["evidence_records"])
    assert all(g.record_exists(r) for r in gt["evidence_records"])
    assert isinstance(gt["evidence_records"], list)


def test_missing_evidence_records_is_empty_list(tmp_path):
    import json, pathlib
    d = str(tmp_path)
    subprocess.run([sys.executable, ROOT + "/tools/mock_data.py", "--out", d], check=True, capture_output=True)
    for f in pathlib.Path(d, "private", "ground_truth").glob("*.json"):  # как будто runner не разметил
        j = json.loads(f.read_text()); j.pop("evidence_records"); f.write_text(json.dumps(j))
    convert(d); build_method_db(d)
    assert GroundTruthStore(d).get_ground_truth("EXP-002")["evidence_records"] == []


def test_quality_report_builds(data):
    import importlib.util
    spec = importlib.util.spec_from_file_location("quality_report", ROOT + "/tools/quality_report.py")
    mod = importlib.util.module_from_spec(spec); spec.loader.exec_module(mod)
    text, ok = mod.build(data, 0)
    assert ok and "## 7. Fault visibility" in text and "EXP-003" in text
