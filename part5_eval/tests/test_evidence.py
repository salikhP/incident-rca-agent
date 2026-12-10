import pytest

from rca_eval.contracts import Evidence, GroundTruth, MethodResponse
from rca_eval.evidence import anomaly_window, score_evidence
from rca_eval.metrics import summarize
from rca_eval.methods import Method
from rca_eval.runner import run_one, score


def _pick(items, fault_type):
    return next(x for x in items if x.ground_truth.fault_type == fault_type)


def _log_in_window(store, it):
    t_from, t_to = anomaly_window(it.ground_truth)
    rows = store.get_logs(it.incident.id, service=it.ground_truth.root_cause_service,
                          t_from=t_from, t_to=t_to, limit=1)
    assert rows
    return rows[0]


def _log_outside_window(store, it):
    rows = store.get_logs(it.incident.id, service=it.ground_truth.root_cause_service,
                          t_to=it.ground_truth.fault_start, limit=1)
    assert rows
    return rows[0]


def test_anomaly_window_needs_fault_times():
    assert anomaly_window(GroundTruth("orders", "crash")) is None
    w = anomaly_window(GroundTruth("orders", "crash", fault_start="2026-12-07T10:00:20.000Z",
                                   fault_end="2026-12-07T10:00:50.000Z"), grace_s=10)
    assert w == ("2026-12-07T10:00:20.000Z", "2026-12-07T10:01:00.000Z")


def test_log_and_metric_checks(mock_items, mock_stores):
    store = mock_stores[0]
    it = _pick(mock_items, "cpu_hog")
    svc = it.ground_truth.root_cause_service
    good = _log_in_window(store, it)
    early = _log_outside_window(store, it)
    cpu = store.get_metrics(it.incident.id, svc, "container_cpu_percent",
                            t_from=it.ground_truth.fault_start, limit=1)[0]
    E = Evidence
    cases = [
        (E("log", svc, good["ts"], record_id=good["record_id"], quote=good["msg"]), True),
        (E("log", svc, good["ts"], record_id=f"{it.incident.id}:{svc}:99999999", quote="x"), False),
        (E("log", "gateway" if svc != "gateway" else "orders", good["ts"],
           record_id=good["record_id"], quote=good["msg"]), False),                 # wrong service
        (E("log", svc, early["ts"], record_id=early["record_id"]), False),         # before the fault
        (E("log", svc, good["ts"], record_id=good["record_id"], quote="made up text"), False),
        (E("metric", svc, cpu["timestamp"], metric="container_cpu_percent", value=cpu["value"]), True),
        (E("metric", svc, cpu["timestamp"], metric="container_cpu_percent", value=cpu["value"] * 10), False),
        (E("metric", svc, cpu["timestamp"], metric="no_such_metric"), False),
    ]
    res = score_evidence(store, it.incident.id, [c for c, _ in cases], it.ground_truth)
    assert [c["valid"] for c in res["checks"]] == [ok for _, ok in cases], res["checks"]
    assert res["precision"] == pytest.approx(2 / len(cases))
    assert res["recall"] is None  # no labeled reference evidence yet


def test_recall_when_reference_is_labeled(mock_items, mock_stores):
    from dataclasses import replace
    store = mock_stores[0]
    it = _pick(mock_items, "crash")
    good = _log_in_window(store, it)
    gt = replace(it.ground_truth, evidence_records=(good["record_id"], f"{it.incident.id}:x:1"))
    ev = [Evidence("log", good["service"], good["ts"], record_id=good["record_id"])]
    res = score_evidence(store, it.incident.id, ev, gt)
    assert res["precision"] == 1.0
    assert res["hit"] == 1 and res["recall"] == 1.0      # at least one reference line cited
    assert res["recall_records"] == 0.5                  # classic: 1 of 2 reference lines


def test_recall_aggregation():
    from rca_eval.metrics import summarize

    def row(ev):
        return {"method": "m", "split": "single", "error": None, "top1_correct": True,
                "top3_correct": True, "fault_type_correct": True, "latency_ms": 1.0,
                "usage": None, "evidence": ev}
    hit = {"n_cited": 2, "n_valid": 2, "n_reference": 100, "n_reference_hit": 1, "hit": 1, "recall": 1.0}
    miss = {"n_cited": 3, "n_valid": 1, "n_reference": 300, "n_reference_hit": 0, "hit": 0, "recall": 0.0}
    silent = {"n_cited": 0, "n_valid": 0, "n_reference": 50, "n_reference_hit": 0, "hit": 0, "recall": 0.0}
    s = summarize([row(hit), row(miss), row(silent)])
    assert s["evidence_recall"] == pytest.approx(1 / 3)          # 1 of 3 labeled incidents
    assert s["evidence_recall_records"] == pytest.approx(1 / 450)
    assert s["evidence_precision"] == pytest.approx(3 / 5)
    # A method that never cites anything gets no recall at all, not 0.
    assert summarize([row(silent)])["evidence_recall"] is None


def test_evidence_records_from_parquet_string():
    from rca_eval.contracts import ground_truth_from_store
    base = {"experiment_id": "E", "split": "single", "root_cause_service": "orders", "fault_type": "crash"}
    assert ground_truth_from_store({**base, "evidence_records": '["E:orders:1", "E:orders:2"]'})[1] \
        .evidence_records == ("E:orders:1", "E:orders:2")
    assert ground_truth_from_store({**base, "evidence_records": ["E:orders:1"]})[1].evidence_records == ("E:orders:1",)
    assert ground_truth_from_store(base)[1].evidence_records == ()


class Citer(Method):
    """Cites one real log line and one fake one."""
    name = "citer"

    def __init__(self, store, items):
        self.cites = {}
        for it in items:
            t = it.ground_truth
            rows = store.get_logs(it.incident.id, service=t.root_cause_service,
                                  t_from=t.fault_start, t_to=t.fault_end, limit=1)
            self.cites[it.incident.id] = rows[0] if rows else None

    def diagnose(self, incident):
        r = self.cites[incident.id]
        ev = [Evidence("log", "orders", "2026-01-01T00:00:00.000Z", record_id=f"{incident.id}:orders:99999999")]
        if r:
            ev.append(Evidence("log", r["service"], r["ts"], record_id=r["record_id"]))
        return MethodResponse(incident_id=incident.id, method=self.name,
                              root_cause_service="orders", fault_type=None, evidence=ev,
                              service_ranking=["orders", "gateway", "payments", "inventory"])


def test_runner_scores_evidence(mock_items, mock_stores):
    store = mock_stores[0]
    m = Citer(store, mock_items)
    rows = [score(m, it, *run_one(m, it), store=store) for it in mock_items]
    s = summarize(rows)
    n_real = sum(1 for v in m.cites.values() if v)
    assert s["n_evidence_cited"] == len(mock_items) + n_real
    assert s["evidence_precision"] == pytest.approx(n_real / (len(mock_items) + n_real))
    # Recall only over incidents with labeled reference lines (cpu_hog and
    # memory_leak may have none and are left out, not counted as misses).
    labeled = [it for it in mock_items if it.ground_truth.evidence_records]
    hits = [1 if (m.cites[it.incident.id] or {}).get("record_id") in it.ground_truth.evidence_records
            else 0 for it in labeled]
    assert s["evidence_recall"] == (pytest.approx(sum(hits) / len(hits)) if labeled else None)


def test_quote_must_be_exact(mock_items, mock_stores):
    store = mock_stores[0]
    it = _pick(mock_items, "crash")
    good = _log_in_window(store, it)
    E = lambda q: Evidence("log", good["service"], good["ts"], record_id=good["record_id"], quote=q)  # noqa: E731
    msg = good["msg"]
    cases = [(msg, True), (msg[: max(3, len(msg) // 2)], True), (msg.upper() if msg.upper() != msg else msg + "!", False),
             (good["event"], True), ("made up text", False)]
    res = score_evidence(store, it.incident.id, [E(q) for q, _ in cases], it.ground_truth)
    assert [c["valid"] for c in res["checks"]] == [ok for _, ok in cases], res["checks"]


def test_metric_evidence_with_window(mock_items, mock_stores):
    """Fazil's format: record_id null, metric + window {from, to}."""
    store = mock_stores[0]
    it = _pick(mock_items, "cpu_hog")
    svc, gt = it.ground_truth.root_cause_service, it.ground_truth
    cpu = store.get_metrics(it.incident.id, svc, "container_cpu_percent", t_from=gt.fault_start, limit=1)[0]
    inside = {"from": gt.fault_start, "to": gt.fault_end}
    before = {"from": "2000-01-01T00:00:00Z", "to": "2000-01-01T00:01:00Z"}
    M = lambda **kw: Evidence("metric", svc, metric="container_cpu_percent", **kw)  # noqa: E731
    cases = [
        (M(window=inside), True),
        (M(window={"start": gt.fault_start, "end": gt.fault_end}), True),      # start/end also accepted
        (M(window=inside, value=cpu["value"]), True),
        (M(window=inside, value=cpu["value"] * 10 + 1000), False),
        (M(window=before), False),                                             # not in the anomaly
        (M(window={"from": gt.fault_start}), False),                           # no end
        (Evidence("metric", svc, metric="no_such_metric", window=inside), False),
        (M(), False),                                                          # neither window nor timestamp
    ]
    res = score_evidence(store, it.incident.id, [c for c, _ in cases], gt)
    assert [c["valid"] for c in res["checks"]] == [ok for _, ok in cases], res["checks"]


def test_metric_reference_can_be_recalled():
    from rca_eval.contracts import Evidence,GroundTruth
    from rca_eval.evidence import score_evidence
    class Store:
        def check_metric_evidence(self,*args,**kwargs):return {'exists':True,'value_ok':True}
    ref={'service':'inventory','metric':'container_cpu_percent','timestamp':'2026-12-07T10:00:15.000Z','labels':{},'value':95}
    gt=GroundTruth(root_cause_service='inventory',fault_type='cpu_hog',fault_start='2026-12-07T10:00:10.000Z',fault_end='2026-12-07T10:00:20.000Z',metric_evidence=(ref,))
    ev=Evidence(source='metric',**ref)
    score=score_evidence(Store(),'EXP-001',[ev],gt)
    assert score['recall']==1 and score['n_reference_hit']==1
