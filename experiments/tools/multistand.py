#!/usr/bin/env python3
"""Isolated Compose workers; prepare/up never start experiments. Requires PyYAML."""
import argparse
import copy
import fcntl
import hashlib
import json
import os
from pathlib import Path
import signal
import socket
import subprocess
import sys
import time
import yaml
ROOT=Path(__file__).resolve().parents[2]
SERVICES=('gateway','orders','inventory','payments')
def sha(p): return hashlib.sha256(Path(p).read_bytes()).hexdigest()
def source_hash():
    paths=[]
    for name in ('experiments','testbed','telemetry/collector'):
        paths.extend(p for p in (ROOT/name).rglob('*') if p.suffix in ('.go','.mod','.sum'))
    paths.extend([ROOT/'testbed/Dockerfile',ROOT/'testbed/compose.yaml',Path(__file__)])
    h=hashlib.sha256()
    for p in sorted(paths):h.update(str(p.relative_to(ROOT)).encode());h.update(p.read_bytes())
    return h.hexdigest()
def prepare(a):
    d=a.workspace.resolve(); output=a.output.resolve()
    if (d/'manifest.json').exists():raise ValueError('workspace already prepared; choose another directory')
    if not 1<=a.workers<=8:raise ValueError('workers must be 1..8')
    if not a.prefix.replace('-','').isalnum() or a.prefix.lower()!=a.prefix:raise ValueError('unsafe project prefix')
    doc=yaml.safe_load(a.scenarios.read_text());ids=[e['id'] for e in doc['experiments']]
    if not ids or len(ids)!=len(set(ids)):raise ValueError('empty/duplicate IDs')
    if any(not x or any(c not in 'abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789-_' for c in x) for x in ids):raise ValueError('unsafe ID')
    if output.exists() and any(output.iterdir()):raise ValueError('new dataset output must be empty')
    d.mkdir(parents=True); workers=[]
    template=yaml.safe_load((ROOT/'experiments/config/runner.yaml').read_text())
    for i in range(a.workers):
        wd=d/('worker-%d'%(i+1));wd.mkdir();project='%s-%d'%(a.prefix,i+1)
        ports={s:a.base_port+i*10+j for j,s in enumerate(SERVICES)}
        if min(ports.values())<1024 or max(ports.values())>65535:raise ValueError('port out of range')
        containers={s:project+'-'+s for s in SERVICES+('postgres',)}
        env={'CONTAINER_PREFIX':project+'-','POSTGRES_CONTAINER':containers['postgres'],'NETWORK_NAME':project+'-net'}
        env.update({s.upper()+'_PORT':str(p) for s,p in ports.items()})
        (wd/'.env').write_text(''.join('%s=%s\n'%kv for kv in env.items()))
        cfg=copy.deepcopy(template);cfg['stand']['services']={s:'http://127.0.0.1:%d'%ports[s] for s in SERVICES}
        cfg['fault']['container']=project+'-{service}'
        cfg['collector']['cmd']=[str(ROOT/'telemetry/collector/collector'),'--experiment-id','{id}','--out',str(output/'raw'),'--overwrite','--targets',','.join(s+'='+cfg['stand']['services'][s] for s in SERVICES),'--containers',','.join(s+'='+containers[s] for s in SERVICES+('postgres',))]
        cfg['output']={'ground_truth_dir':str(output/'private/ground_truth'),'runs_dir':str(output/'private/runs'),'raw_dir':str(output/'raw')}
        (wd/'runner.yaml').write_text(yaml.safe_dump(cfg,sort_keys=False))
        sub=copy.deepcopy(doc);sub['experiments']=doc['experiments'][i::a.workers]
        (wd/'scenarios.yaml').write_text(yaml.safe_dump(sub,sort_keys=False))
        workers.append({'project':project,'directory':str(wd),'ports':ports,'containers':containers,'ids':[e['id'] for e in sub['experiments']],'config_sha256':sha(wd/'runner.yaml'),'scenarios_sha256':sha(wd/'scenarios.yaml')})
    (d/'scenarios.yaml').write_text(yaml.safe_dump(doc,sort_keys=False))
    m={'version':1,'created_at':time.time(),'source_sha256':source_hash(),'output':str(output),'workspace':str(d),'workers':workers,'expected_ids':ids,'scenarios_sha256':sha(d/'scenarios.yaml')}
    (d/'manifest.json').write_text(json.dumps(m,indent=2)+'\n')
    print('Prepared %d experiments / %d workers; output=%s. Nothing started.'%(len(ids),a.workers,output))
def load(a,check=True,check_source=True):
    m=json.loads((a.workspace.resolve()/'manifest.json').read_text())
    if check:
        if check_source and m['source_sha256']!=source_hash():raise ValueError('source changed after prepare; prepare a new workspace')
        if sha(Path(m['workspace'])/'scenarios.yaml')!=m['scenarios_sha256']:raise ValueError('scenario manifest changed')
        for w in m['workers']:
            d=Path(w['directory'])
            if sha(d/'runner.yaml')!=w['config_sha256'] or sha(d/'scenarios.yaml')!=w['scenarios_sha256']:raise ValueError('worker config changed')
    return m
def compose(w,*cmd):return ['docker','compose','--env-file',str(Path(w['directory'])/'.env'),'-p',w['project'],'-f',str(ROOT/'testbed/compose.yaml'),*cmd]
def locks(m):
    handles=[]
    for name in [hashlib.sha256(m['output'].encode()).hexdigest()]+[w['project'] for w in m['workers']]:
        f=open('/private/tmp/rca-'+name+'.lock','a+')
        try:fcntl.flock(f,fcntl.LOCK_EX|fcntl.LOCK_NB)
        except BlockingIOError:raise ValueError('dataset or stand already in use: '+name)
        handles.append(f)
    return handles

def isolation(m):
    mounts=set(); networks=[]; details={}
    for w in m['workers']:
        net=w['project']+'-net';networks.append(net)
        cs=json.loads(subprocess.check_output(['docker','inspect',*w['containers'].values()]))
        for c in cs:
            details[c['Name'].lstrip('/')]={'id':c['Id'],'image':c['Image'],'cpu_limit':c['HostConfig'].get('NanoCpus',0)/1e9,'memory_limit':c['HostConfig'].get('Memory',0)}
            if set(c['NetworkSettings']['Networks'])!={net}:raise ValueError('unexpected network: '+c['Name'])
            for mount in c.get('Mounts',[]):
                if mount.get('RW'):
                    if mount['Source'] in mounts:raise ValueError('shared writable mount')
                    mounts.add(mount['Source'])
    if len(networks)!=len(set(networks)):raise ValueError('shared network')
    return {'networks':networks,'shared_writable_mounts':False,'containers':details}
def up(a):
    m=load(a);held=locks(m)
    for w in m['workers']:
        for port in w['ports'].values():
            with socket.socket() as s:
                try:s.bind(('127.0.0.1',port))
                except OSError:raise ValueError('occupied port %d; choose another --base-port'%port)
    for w in m['workers']:subprocess.run(compose(w,'up','-d','--no-build'),check=True)
    print('Started workers. Readiness is checked before each experiment.')
def run(a):
    m=load(a);held=locks(m)
    for binary in (ROOT/'experiments/bin/exprun',ROOT/'telemetry/collector/collector'):
        if not os.access(binary,os.X_OK):raise ValueError('missing executable: '+str(binary))
    info=isolation(m)
    info['binaries']={str(b.relative_to(ROOT)):sha(b) for b in (ROOT/'experiments/bin/exprun',ROOT/'telemetry/collector/collector')}
    cpu,mem=subprocess.check_output(['docker','info','--format','{{.NCPU}} {{.MemTotal}}'],text=True).split()
    info['docker_resources']={'cpus':int(cpu),'memory_bytes':int(mem)}
    out=Path(m['output']);(out/'private').mkdir(parents=True,exist_ok=True)
    if not a.resume and any((out/'private/ground_truth'/(eid+'.json')).exists() for eid in m['expected_ids']):raise ValueError('results exist; use --resume')
    (out/'private/manifest.json').write_text(json.dumps(m,indent=2)+'\n');(out/'private/isolation.json').write_text(json.dumps(info,indent=2)+'\n')
    jobs=[];files=[];interrupted=False;started=time.time()
    def stop(sig,frame):
        nonlocal interrupted
        if sig is not None:interrupted=True
        for p in jobs:
            if p.poll() is None:p.send_signal(signal.SIGTERM)
    old={s:signal.signal(s,stop) for s in (signal.SIGINT,signal.SIGTERM)}
    try:
        for w in m['workers']:
            if interrupted:break
            if not w['ids']:continue
            d=Path(w['directory']);f=open(d/'runner.log','a');files.append(f)
            cmd=[str(ROOT/'experiments/bin/exprun'),'run','-config',str(d/'runner.yaml'),'-scenarios',str(d/'scenarios.yaml')]
            if a.resume:cmd.append('-resume')
            print('Running '+w['project']+'; log='+str(d/'runner.log'),flush=True)
            jobs.append(subprocess.Popen(cmd,stdout=f,stderr=subprocess.STDOUT))
            if interrupted:jobs[-1].send_signal(signal.SIGTERM)
            if a.serial:jobs[-1].wait()
        codes=[p.wait() for p in jobs]
        (out/'private/execution.json').write_text(json.dumps({'started_at_epoch':started,'elapsed_s':time.time()-started,'exit_codes':codes,'interrupted':interrupted},indent=2)+'\n')
        if interrupted or any(codes):raise ValueError('workers interrupted/failed: '+str(codes))
        print('Finished. Run verify before conversion.')
    finally:
        stop(None,None)
        for p in jobs:p.wait()
        for f in files:f.close()
        for s,h in old.items():signal.signal(s,h)
def verify(a):
    m=load(a,check_source=False);sys.path.insert(0,str(ROOT/'telemetry'))
    from rca_telemetry.dataset import validate_dataset
    result=validate_dataset(m['output'],set(m['expected_ids']));print(json.dumps(result,indent=2))
    if not result['ok']:raise ValueError('dataset validation failed')
def down(a):
    m=load(a,False);held=locks(m)
    for w in m['workers']:subprocess.run(compose(w,'down'),check=True)
def main():
    p=argparse.ArgumentParser(description=__doc__);p.add_argument('action',choices=['prepare','up','run','verify','down'])
    p.add_argument('--workspace',type=Path,required=True);p.add_argument('--scenarios',type=Path,default=ROOT/'experiments/scenarios/experiments.yaml')
    p.add_argument('--output',type=Path,default=ROOT/'telemetry/data_real');p.add_argument('--workers',type=int,default=3)
    p.add_argument('--base-port',type=int,default=18080);p.add_argument('--prefix',default='rca-data')
    p.add_argument('--resume',action='store_true');p.add_argument('--serial',action='store_true')
    a=p.parse_args()
    try:globals()[a.action](a)
    except (ValueError,OSError,subprocess.CalledProcessError) as e:print('ERROR: '+str(e),file=sys.stderr);return 1
    return 0
if __name__=='__main__':sys.exit(main())
