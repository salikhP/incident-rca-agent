import argparse
import importlib.util
import json
from pathlib import Path
import pytest
import yaml

spec=importlib.util.spec_from_file_location('multistand',Path(__file__).with_name('multistand.py'))
m=importlib.util.module_from_spec(spec);spec.loader.exec_module(m)

def test_partitions_and_isolates_all_170(tmp_path):
    args=argparse.Namespace(workspace=tmp_path/'workspace',output=tmp_path/'dataset',workers=3,prefix='rca-test',base_port=18080,scenarios=m.ROOT/'experiments/scenarios/experiments.yaml')
    m.prepare(args);manifest=m.load(args)
    ids=[eid for w in manifest['workers'] for eid in w['ids']]
    assert len(ids)==len(set(ids))==170
    assert sorted(len(w['ids']) for w in manifest['workers'])==[56,57,57]
    ports=[p for w in manifest['workers'] for p in w['ports'].values()]
    assert len(set(ports))==12
    for w in manifest['workers']:
        cfg=yaml.safe_load((Path(w['directory'])/'runner.yaml').read_text())
        assert cfg['collector']['require_report']
        assert w['project']+'-{service}'==cfg['fault']['container']
        for s,p in w['ports'].items():
            assert cfg['stand']['services'][s]=='http://127.0.0.1:'+str(p)
            assert s+'='+w['containers'][s] in cfg['collector']['cmd'][-1]
    with pytest.raises(ValueError,match='already prepared'):m.prepare(args)
    (Path(manifest['workers'][0]['directory'])/'scenarios.yaml').write_text('modified')
    with pytest.raises(ValueError,match='config changed'):m.load(args)
