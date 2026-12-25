import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

import pytest

from maestro.case_export import RunRecorder, write_json
from droidbot.maestro.fixed_runtime import create_fixed_policy
from maestro.schemas import ActionProposal, ExecutionRecord, PageSnapshot
from droidbot.maestro.strict_replay_policy import create_strict_replay_policy, replay_target_live


def test_fixed_policy_uses_input_manager_for_launch_and_only_action(tmp_path, monkeypatch):
    goal = tmp_path / 'goal.json'
    manifest = tmp_path / 'manifest.json'
    write_json(goal, {})
    write_json(manifest, {})
    for name, value in dict(MAESTRO_GOAL_FILE=str(goal), MAESTRO_MANIFEST_FILE=str(manifest),
                            MAESTRO_MODEL='fixture-model', OPENAI_API_KEY='test-placeholder').items():
        monkeypatch.setenv(name, value)
    app = SimpleNamespace(output_dir=str(tmp_path / 'out'), get_start_intent=lambda: 'am start fixture')
    device = Mock()
    runtime = Mock(status='ACTIVE', canary_finished=False)
    event = object()
    runtime.prepare.return_value = event
    def add_event(e):
        if e is event:
            runtime.status, runtime.canary_finished = 'PASS', True
    manager = SimpleNamespace(enabled=True, add_event=Mock(side_effect=add_event))
    with patch('openai.OpenAI') as client, patch('droidbot.maestro.fixed_runtime.FixedGoalRuntime', return_value=runtime):
        policy = create_fixed_policy(device, app)
        policy.start(manager)
    assert manager.add_event.call_count == 2
    manager.add_event.assert_called_with(event)
    client.assert_called_once()
    assert client.call_args.kwargs['max_retries'] == 0
    device.send_event.assert_not_called()


@pytest.mark.parametrize('error,terminal', [(RuntimeError, 'ENV_FAILURE'), (KeyboardInterrupt, 'UNKNOWN')])
def test_fixed_policy_records_native_exception(tmp_path, monkeypatch, error, terminal):
    for file in ('goal', 'manifest'):
        write_json(tmp_path / (file + '.json'), {})
        monkeypatch.setenv('MAESTRO_' + file.upper() + '_FILE', str(tmp_path / (file + '.json')))
    monkeypatch.setenv('MAESTRO_MODEL', 'fixture-model')
    monkeypatch.setenv('OPENAI_API_KEY', 'test-placeholder')
    app = SimpleNamespace(output_dir=str(tmp_path / 'out'), get_start_intent=lambda: 'am start fixture')
    runtime = Mock(status='ACTIVE', canary_finished=False)
    runtime.prepare.side_effect = error('fixture')
    with patch('openai.OpenAI'), patch('droidbot.maestro.fixed_runtime.FixedGoalRuntime', return_value=runtime):
        policy = create_fixed_policy(Mock(), app)
        with pytest.raises(error):
            policy.start(SimpleNamespace(enabled=True, add_event=Mock()))
    assert runtime.finish.call_args_list[0].args[0] == terminal


def original_case(tmp_path):
    rec = RunRecorder(tmp_path / 'source', {'run_id': 'run'}, {'initial_state': 'before'})
    write_json(rec.root / 'events/e.json', dict(start_state='before', stop_state='after',
               event=dict(event_type='touch', x=1, y=2)))
    rec.record_step(action=ActionProposal('a', 'CLICK', 'w', 1),
       execution=ExecutionRecord('a', True, 1, 2, 'OBSERVED'), event_ref='events/e.json',
       before=PageSnapshot('run', 1, 'before'), after=PageSnapshot('run', 2, 'after'))
    rec.finish('PASS', 'Fixture')
    return rec.root


def test_native_replay_follows_prepare_preflight_and_callback(tmp_path):
    source = original_case(tmp_path)
    out = tmp_path / 'replay'
    device = Mock()
    device.get_current_state.return_value = SimpleNamespace(state_str='before')
    policy = create_strict_replay_policy(device, SimpleNamespace(output_dir=str(out)), source)
    def dispatch(event):
        assert policy.preflight(event, SimpleNamespace(state_str='before'))
        assert not policy.preflight(event, SimpleNamespace(state_str='stale'))
        write_json(out / 'events/event_new.json', dict(start_state='before', stop_state='after'))
        policy.on_event_result(event, SimpleNamespace(dispatched=True, tag='new',
              from_state=SimpleNamespace(state_str='before'), to_state=SimpleNamespace(state_str='after')))
        policy.on_event_result(event, None)  # duplicate callback is ignored
    policy.start(SimpleNamespace(enabled=True, add_event=Mock(side_effect=dispatch)))
    result = json.loads((out / 'replay.json').read_text())
    assert result['status'] == 'PASS' and result['replayed_steps'] == 1
    device.send_event.assert_not_called()


@pytest.mark.parametrize('mode', ['missing_state', 'unknown_dispatch', 'exception', 'disabled'])
def test_native_replay_failure_is_exported(tmp_path, mode):
    source = original_case(tmp_path)
    out = tmp_path / 'replay'
    device = Mock()
    device.get_current_state.return_value = None if mode == 'missing_state' else SimpleNamespace(state_str='before')
    policy = create_strict_replay_policy(device, SimpleNamespace(output_dir=str(out)), source)
    def dispatch(event):
        if mode == 'exception':
            raise RuntimeError('fixture')
        policy.on_event_result(event, None)
    policy.start(SimpleNamespace(enabled=mode != 'disabled', add_event=Mock(side_effect=dispatch)))
    assert json.loads((out / 'replay.json').read_text())['status'] == 'UNKNOWN'


def test_native_factory_modes_registered_without_changing_original_mode():
    from droidbot.input_manager import InputManager
    manager = InputManager.__new__(InputManager)
    manager.policy_name, manager.random_input, manager.replay_output = 'maestro_fixed', False, 'source'
    with patch('droidbot.maestro.fixed_runtime.create_fixed_policy', return_value='fixed'):
        assert manager.get_input_policy(None, None, None, 'time') == 'fixed'
    manager.policy_name = 'maestro_replay'
    with patch('droidbot.maestro.strict_replay_policy.create_strict_replay_policy', return_value='strict'):
        assert manager.get_input_policy(None, None, None, 'time') == 'strict'
    manager.policy_name = 'none'
    assert manager.get_input_policy(None, None, None, 'time') is None


def test_replay_rejects_stale_bounds_and_ambiguous_native_controls():
    view = dict(resource_id='fixture:id/title', text='Title', bounds=[[0, 0], [10, 10]],
                visible=True, enabled=True)
    event = SimpleNamespace(view=view)
    assert replay_target_live(event, SimpleNamespace(views=[view]))
    assert not replay_target_live(event, SimpleNamespace(views=[dict(view, bounds=[[1, 1], [11, 11]])]))
    assert not replay_target_live(event, SimpleNamespace(views=[view, view]))
    assert not replay_target_live(event, SimpleNamespace(views=[dict(view, visible=False)]))


def test_fixed_policy_uses_minimax_provider_without_openai_client(tmp_path, monkeypatch):
    for name in ('goal', 'manifest'):
        write_json(tmp_path / (name + '.json'), {})
        monkeypatch.setenv('MAESTRO_' + name.upper() + '_FILE', str(tmp_path / (name + '.json')))
    monkeypatch.setenv('MAESTRO_PROVIDER', 'minimax')
    monkeypatch.setenv('MAESTRO_MODEL', 'MiniMax-M3.1-Flash')
    monkeypatch.setenv('MINIMAX_API_KEY', 'test-placeholder')
    monkeypatch.setenv('MINIMAX_BASE_URL', 'https://api.minimaxi.com/v1')
    app = SimpleNamespace(output_dir=str(tmp_path / 'out'))
    with patch('droidbot.maestro.minimax_backend.MiniMaxBackend') as backend, patch('openai.OpenAI') as openai:
        create_fixed_policy(Mock(), app)
    backend.assert_called_once_with('test-placeholder', 'MiniMax-M3.1-Flash',
        'https://api.minimaxi.com/anthropic', max_tokens=2048, effort='low')
    openai.assert_not_called()
