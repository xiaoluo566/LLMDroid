import argparse
import importlib.util
import json
import sys
from pathlib import Path
from unittest.mock import Mock, patch

import pytest

from maestro.case_export import canonical_hash, write_json
from maestro.experiment import build_matrix

ROOT = Path(__file__).resolve().parents[2]
spec = importlib.util.spec_from_file_location('maestro_b_cli', ROOT / 'experiments/maestro_b.py')
cli = importlib.util.module_from_spec(spec)
spec.loader.exec_module(cli)


def goal():
    return dict(goal_id='g', description='Fixture', package='fixture', initial_state='before',
           observation_ref='fixture', reviewed=True, reset={'snapshot': 'clean'}, budget=dict(seconds=300),
           steps=[dict(kind='CLICK', widget_id='w', rules=[dict(rule_id='r', requirement_id='q',
           kind='widget_exists', expected_source='registered_rule', widget_id='w')])])


def test_real_run_without_model_never_resets_device_or_sends_request(tmp_path, monkeypatch):
    monkeypatch.delenv('OPENAI_API_KEY', raising=False)
    g = goal()
    write_json(tmp_path / 'goals', [g])
    write_json(tmp_path / 'matrix', build_matrix([g], 1))
    args = argparse.Namespace(goals=str(tmp_path / 'goals'), matrix=str(tmp_path / 'matrix'),
            run_id='g-M-1', snapshot='clean', model=None)
    with patch.object(cli.subprocess, 'run') as run:
        with pytest.raises(ValueError, match='Model configuration missing'):
            cli.execute(args)
    run.assert_not_called()


def test_goal_change_rejected_before_paid_action(tmp_path):
    g = goal()
    write_json(tmp_path / 'matrix', build_matrix([g], 1))
    g['description'] = 'changed'
    write_json(tmp_path / 'goals', [g])
    args = argparse.Namespace(goals=str(tmp_path / 'goals'), matrix=str(tmp_path / 'matrix'), run_id='g-M-1')
    with pytest.raises(ValueError, match='Goal changed'):
        cli.execute(args)


def test_minimax_does_not_silently_run_an_unadapted_b0(tmp_path):
    g = goal()
    write_json(tmp_path / 'goals', [g])
    write_json(tmp_path / 'matrix', build_matrix([g], 1))
    args = argparse.Namespace(goals=str(tmp_path / 'goals'), matrix=str(tmp_path / 'matrix'),
            run_id='g-B0-1', snapshot='clean', model='MiniMax-M3.1-Flash', provider='minimax')
    with patch.object(cli.subprocess, 'run') as run:
        with pytest.raises(ValueError, match='not adapted'):
            cli.execute(args)
    run.assert_not_called()


def test_batch_serial_filter_uses_same_frozen_rows(tmp_path):
    g = goal()
    write_json(tmp_path / 'goals', [g])
    write_json(tmp_path / 'matrix', build_matrix([g], 2))
    write_json(tmp_path / 'env', {'fixture': dict(apk='fixture.apk', device='emulator-fixture', snapshot='clean')})
    with patch.object(cli, 'execute') as execute:
        cli.main(['batch', '--goals', str(tmp_path / 'goals'), '--matrix', str(tmp_path / 'matrix'),
                  '--environment', str(tmp_path / 'env'), '--group', 'M'])
    assert execute.call_count == 2
    assert [c.args[0].run_id for c in execute.call_args_list] == ['g-M-1', 'g-M-2']


def test_plan_and_summary_cli_do_not_execute_models(tmp_path):
    write_json(tmp_path / 'goals', [goal()])
    cli.main(['plan', '--goals', str(tmp_path / 'goals'), '--out', str(tmp_path / 'matrix')])
    cli.main(['summarize', '--matrix', str(tmp_path / 'matrix'), '--runs', str(tmp_path / 'runs'),
              '--out', str(tmp_path / 'summary')])
    summary = json.loads((tmp_path / 'summary').read_text())
    assert summary['M']['terminal_counts'] == {'NOT_RUN': 3}


def test_coverage_cli_retains_original_default_and_accepts_time():
    native = ROOT / 'LLMDroid-Droidbot/start.py'
    loaded = importlib.util.spec_from_file_location('droidbot_start_b_test', native)
    start = importlib.util.module_from_spec(loaded)
    loaded.loader.exec_module(start)
    with patch.object(sys, 'argv', ['start.py', '-a', 'fixture.apk']):
        assert start.parse_args().coverage == 'androlog'
    with patch.object(sys, 'argv', ['start.py', '-a', 'fixture.apk', '-coverage', 'time']):
        assert start.parse_args().coverage == 'time'
