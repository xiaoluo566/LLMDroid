import json
from dataclasses import replace

import pytest

from maestro.case_export import RunRecorder, StrictReplay, contained_file, digest_file, write_json
from maestro.schemas import ActionProposal, ExecutionRecord, PageSnapshot


def recorded(tmp_path, *, native=None, dispatched=True):
    recorder = RunRecorder(tmp_path / 'source', {'run_id': 'run', 'goal_id': 'g'}, {'initial_state': 'before'})
    event = dict(start_state='before', stop_state='after', event=native or dict(event_type='touch', x=1, y=2))
    write_json(recorder.root / 'events/e.json', event)
    action = ActionProposal('a', 'CLICK', 'w', 1)
    execution = ExecutionRecord('a', dispatched, 1, 2, 'OBSERVED')
    recorder.record_step(action=action, execution=execution, event_ref='events/e.json',
                         before=PageSnapshot('run', 1, 'before'), after=PageSnapshot('run', 2, 'after'))
    recorder.finish('FAIL', 'Fixture original failed business goal')
    return recorder


def test_failed_runs_export_and_replay_without_models(tmp_path):
    rec = recorded(tmp_path)
    replay = StrictReplay(rec.root, initial_state='before', evidence_root=tmp_path / 'replay')
    assert replay.prepare('before')['event_type'] == 'touch'
    assert replay.prepare('before') is None  # wait for callback, never dispatch twice
    write_json(tmp_path / 'replay/events/new.json', dict(start_state='before', stop_state='after'))
    replay.acknowledge('after', 'events/new.json')
    assert replay.result()['status'] == 'PASS'
    assert replay.result()['business_success'] is None
    assert replay.prepare('after') is None
    assert json.loads((rec.root / 'case.json').read_text())['status'] == 'FAIL'


@pytest.mark.parametrize('state', ['wrong', 'after'])
def test_replay_never_seeks_ahead(tmp_path, state):
    rec = recorded(tmp_path)
    replay = StrictReplay(rec.root, initial_state='before')
    assert replay.prepare(state) is None
    assert replay.status == 'FAIL' and replay.index == 0


@pytest.mark.parametrize('native', [dict(event_type='monkey'), dict(event_type='key', name='POWER')])
def test_unknown_event_fails_closed(tmp_path, native):
    rec = recorded(tmp_path, native=native)
    replay = StrictReplay(rec.root, initial_state='before')
    assert replay.prepare('before') is None and replay.status == 'UNKNOWN'


def test_original_uncertain_dispatch_not_replayed(tmp_path):
    rec = recorded(tmp_path, dispatched=False)
    replay = StrictReplay(rec.root, initial_state='before')
    assert replay.prepare('before') is None and replay.status == 'UNKNOWN'


def test_original_evidence_tampering_rejected(tmp_path):
    rec = recorded(tmp_path)
    (rec.root / 'events/e.json').write_text('{}')
    replay = StrictReplay(rec.root, initial_state='before')
    assert replay.prepare('before') is None and replay.status == 'UNKNOWN'


def test_missing_replay_evidence_unknown(tmp_path):
    rec = recorded(tmp_path)
    replay = StrictReplay(rec.root, initial_state='before')
    replay.prepare('before')
    replay.acknowledge('after', 'absent.json')
    assert replay.status == 'UNKNOWN'


def test_mismatch_post_state_fail_and_no_pending_ack(tmp_path):
    rec = recorded(tmp_path)
    replay = StrictReplay(rec.root, initial_state='before')
    with pytest.raises(ValueError):
        replay.acknowledge('after', 'e')
    replay.prepare('before')
    write_json(rec.root / 'events/replay.json', dict(start_state='before', stop_state='wrong'))
    replay.acknowledge('wrong', 'events/replay.json')
    assert replay.status == 'FAIL'


def test_empty_case_cannot_pass(tmp_path):
    rec = RunRecorder(tmp_path / 'source', {'run_id': 'run'}, {})
    rec.finish('UNKNOWN', 'No real action')
    replay = StrictReplay(rec.root, initial_state='before')
    replay.prepare('before')
    assert replay.status == 'UNKNOWN'


def test_run_never_overwrites_and_duplicate_callbacks_rejected(tmp_path):
    rec = recorded(tmp_path)
    with pytest.raises(ValueError):
        RunRecorder(rec.root, {'run_id': 'run'}, {})
    with pytest.raises(ValueError):
        rec.record_step(action=ActionProposal('a', 'CLICK', 'w', 1),
                        execution=ExecutionRecord('a', True, 1, 2, 'OBSERVED'))
    with pytest.raises(ValueError):
        rec.finish('ACTIVE', 'bad')


def test_path_traversal_and_missing_evidence_rejected(tmp_path):
    write_json(tmp_path / 'outside.json', {})
    root = tmp_path / 'inside'
    root.mkdir()
    for ref in ('../outside.json', str(tmp_path / 'outside.json'), '', None):
        with pytest.raises(ValueError):
            contained_file(root, ref)


def test_native_files_can_preexist_without_overwriting_runtime(tmp_path):
    write_json(tmp_path / 'events/native-launch.json', {})
    rec = RunRecorder(tmp_path, {'run_id': 'r'}, {})
    rec.finish('UNKNOWN', 'No business evidence')
    assert (tmp_path / 'events/native-launch.json').is_file()
