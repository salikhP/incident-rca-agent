"""Strict raw dataset acceptance against an explicit experiment manifest."""
import json
from pathlib import Path

SERVICES={'gateway','orders','inventory','payments'}
def validate_dataset(data_dir, expected_ids):
    root=Path(data_dir); errors=[]; expected=set(expected_ids)
    def fail(eid,msg):errors.append(str(eid)+': '+msg)
    gt_dir=root/'private/ground_truth'; raw_dir=root/'raw'
    actual={p.stem for p in gt_dir.glob('*.json')}
    raw_ids={p.name for p in raw_dir.iterdir() if p.is_dir()} if raw_dir.exists() else set()
    if actual!=expected:fail('manifest','ground truth missing=%s unexpected=%s'%(sorted(expected-actual),sorted(actual-expected)))
    if raw_ids!=expected:fail('manifest','raw missing=%s unexpected=%s'%(sorted(expected-raw_ids),sorted(raw_ids-expected)))
    totals={'logs':0,'metrics':0}
    for eid in sorted(actual & expected):
        try:
            gt=json.loads((gt_dir/(eid+'.json')).read_text())
            run=json.loads((root/'private/runs'/(eid+'.json')).read_text())
            rep=json.loads((raw_dir/eid/'collector_report.json').read_text())
            if any(x.get('experiment_id')!=eid for x in (gt,run,rep)):fail(eid,'ID mismatch')
            if run.get('status')!='ok' or run.get('evidence_error') or run.get('dropped_requests',0):fail(eid,'runner failed/dropped/evidence error')
            if not rep.get('stopped_at'):fail(eid,'collector not finalized')
            for svc in SERVICES:
                s=rep.get('services',{}).get(svc,{})
                if not s.get('log_records') or not s.get('scrapes_ok') or not s.get('metric_rows'):fail(eid,'missing collector data: '+svc)
                if any(s.get(k,0) for k in ('unparsed_lines','schema_errors','malformed_metric_lines')):fail(eid,'collector schema errors: '+svc)
            if rep.get('docker_stats',{}).get('errors') or not rep.get('docker_stats',{}).get('samples'):fail(eid,'docker stats failed')
            refs=set(gt.get('evidence_records') or []);mrefs=gt.get('metric_evidence') or []
            if not refs and not mrefs:fail(eid,'no reference evidence')
            if gt.get('fault_type') in ('cpu_hog','memory_leak') and not mrefs:fail(eid,'resource fault has no metric reference')
            if gt.get('split')=='cascade' and (not run.get('gateway_degraded') or not run.get('cascade_requests')):fail(eid,'cascade not confirmed')
            seen=set();svcs=set();counts={s:0 for s in SERVICES}
            with (raw_dir/eid/'logs.jsonl').open() as f:
                for line in f:
                    row=json.loads(line);rid=row.get('record_id');svc=row.get('service');totals['logs']+=1
                    if row.get('experiment_id')!=eid or svc not in SERVICES or not rid or not rid.startswith(eid+':'+str(svc)+':') or rid in seen:fail(eid,'foreign/duplicate/invalid log');continue
                    seen.add(rid);svcs.add(svc);counts[svc]+=1
            if svcs!=SERVICES:fail(eid,'not all services have logs')
            if refs-seen:fail(eid,'missing referenced log records')
            for svc,n in counts.items():
                if n!=rep.get('services',{}).get(svc,{}).get('log_records'):fail(eid,'log count differs from collector report: '+svc)
            hits=set();metric_svcs=set()
            with (raw_dir/eid/'metrics.jsonl').open() as f:
                for line in f:
                    row=json.loads(line);totals['metrics']+=1;metric_svcs.add(row.get('service'))
                    if row.get('experiment_id')!=eid:fail(eid,'metric from another experiment')
                    for i,ref in enumerate(mrefs):
                        if all(row.get(k)==ref.get(k) for k in ('service','metric','timestamp','value')) and json.loads(row['labels'])==ref.get('labels',{}):hits.add(i)
            if not SERVICES<=metric_svcs:fail(eid,'missing service metrics')
            if len(hits)!=len(mrefs):fail(eid,'missing referenced metric samples')
        except (OSError,ValueError,KeyError,TypeError) as e:fail(eid,str(e))
    return {'ok':not errors,'expected_experiments':len(expected),'ground_truth_experiments':len(actual),**totals,'errors':errors}
