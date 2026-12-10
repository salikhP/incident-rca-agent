#!/usr/bin/env python3
"""Compare identical seeded scenarios run serially and on isolated workers.

This bounds observed interference; it does not claim host-level physical isolation.
"""
import argparse
import json
from pathlib import Path


def compare(serial,parallel):
    before={p.stem:json.loads(p.read_text()) for p in (Path(serial)/'private/runs').glob('*.json')}
    after={p.stem:json.loads(p.read_text()) for p in (Path(parallel)/'private/runs').glob('*.json')}
    checks=[]
    def check(name,ok,**details):checks.append({'check':name,'ok':bool(ok),**details})
    check('same three controls',set(before)==set(after) and len(before)==3)
    for eid in sorted(before.keys() & after.keys()):
        a,b=before[eid],after[eid]
        check(eid+' completed',a['status']==b['status']=='ok' and not a['dropped_requests'] and not b['dropped_requests'])
        check(eid+' identical scenario',a.get('scenario_fingerprint')==b.get('scenario_fingerprint'))
        for phase in ('warmup','fault','recovery'):
            sa,sb=a['phases'][phase],b['phases'][phase]
            # 20 ms is below the smallest injected 50-ms DB delay. Relative
            # threshold avoids flagging expected sampling variance under CPU faults.
            limit=max(sa['p95_ms']*1.5,sa['p95_ms']+20)
            check(eid+' gateway '+phase,sb['p95_ms']<=limit and sb['error_rate']<=sa['error_rate']+0.01,
                  serial_p95_ms=sa['p95_ms'],parallel_p95_ms=sb['p95_ms'],limit_ms=round(limit,3),serial_error_rate=sa['error_rate'],parallel_error_rate=sb['error_rate'])
        for svc in ('gateway','orders','inventory','payments'):
            sa=a['service_phases'][svc]['warmup'];sb=b['service_phases'][svc]['warmup']
            limit=max(sa['p95_ms']*1.5,sa['p95_ms']+20)
            check(eid+' '+svc+' warmup',sb['p95_ms']<=limit and sb['error_rate']<=0.01,
                  serial_p95_ms=sa['p95_ms'],parallel_p95_ms=sb['p95_ms'])
    # All traces from one experiment must be disjoint from other workers' traces.
    traces={};counts={}
    for exp in sorted((Path(parallel)/'raw').glob('*')):
        if not exp.is_dir():continue
        ids=set()
        with (exp/'logs.jsonl').open() as f:
            for line in f:
                row=json.loads(line)
                if row.get('request_id'):ids.add(row['request_id'])
        for other,seen in traces.items():check(exp.name+' traces disjoint from '+other,not ids&seen)
        traces[exp.name]=ids;counts[exp.name]=len(ids)
    return {'ok':all(c['ok'] for c in checks),'threshold':'parallel p95 <= max(serial p95 * 1.5, serial p95 + 20 ms); errors <= serial + 1 pp','trace_counts':counts,'checks':checks}


def main():
    p=argparse.ArgumentParser(description=__doc__);p.add_argument('--serial',type=Path,required=True);p.add_argument('--parallel',type=Path,required=True);p.add_argument('--out',type=Path,required=True);a=p.parse_args()
    report=compare(a.serial,a.parallel);a.out.parent.mkdir(parents=True,exist_ok=True);a.out.write_text(json.dumps(report,indent=2)+'\n')
    print(json.dumps(report,indent=2));return 0 if report['ok'] else 1
if __name__=='__main__':raise SystemExit(main())
