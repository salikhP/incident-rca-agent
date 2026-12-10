from rca_telemetry.dataset import validate_dataset

def test_missing_experiments_cannot_pass(tmp_path):
    result=validate_dataset(tmp_path,{'EXP-001','EXP-002'})
    assert not result['ok']
    assert result['ground_truth_experiments']==0
    assert any('missing' in e for e in result['errors'])
