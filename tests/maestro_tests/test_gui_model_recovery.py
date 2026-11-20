"""Exercise failed GUI jobs without Android or a real model provider."""
from concurrent.futures import Future
import json
from pathlib import Path
import sys
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / 'LLMDroid-Droidbot'))

from droidbot.policy import llm_agent
from droidbot.policy.llm_agent import LLMAgent, QuestionMode, QuestionPayload


def completion(content):
    return SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content=content))],
                           usage=None, model='test-model')


@pytest.fixture
def agent(tmp_path, monkeypatch):
    (tmp_path / 'config.json').write_text(json.dumps({'AppName': 'App', 'Description': 'App',
                                                     'ApiKey': 'fake'}), encoding='utf-8')
    monkeypatch.chdir(tmp_path)
    create = Mock()
    client = SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=create)))
    openai = Mock(return_value=client)
    monkeypatch.setattr(llm_agent, 'OpenAI', openai)
    monkeypatch.setattr(llm_agent.time, 'sleep', Mock())
    worker = LLMAgent(SimpleNamespace(output_dir=str(tmp_path), package_name='sample.app'), Mock())
    return worker, create, openai


@pytest.mark.parametrize('bad_reply', [TimeoutError('server detail'), None, completion(None),
                                      completion('malformed'), completion('[]')])
def test_gui_request_exhaustion_is_bounded(agent, bad_reply):
    worker, create, openai = agent
    create.side_effect = [bad_reply] * 6
    with pytest.raises(RuntimeError, match='GUI model request'):
        worker._LLMAgent__get_response('summary')
    assert create.call_count == 2
    assert openai.call_args.kwargs['max_retries'] == 0
    assert openai.call_args.kwargs['timeout'] == 60


def test_worker_recovers_from_failure_and_processes_next_summary(agent, monkeypatch):
    worker, create, _ = agent
    create.side_effect = [TimeoutError(), TimeoutError(), completion('{"Overview": "ready"}')]
    results = []

    def overview(payload):
        results.append(worker._LLMAgent__get_response('summary'))

    monkeypatch.setattr(worker, '_LLMAgent__ask_for_overview', overview)
    for _ in range(2):
        worker.push_to_queue(QuestionPayload(QuestionMode.OVERVIEW))
    assert worker.wait_until_queue_empty(timeout=3)
    assert worker.is_child_thread_alive()
    assert results == [{'Overview': 'ready'}]
    assert create.call_count == 3


@pytest.mark.parametrize('mode,handler', [(QuestionMode.GUIDE, 'guidance'),
                                           (QuestionMode.TEST_FUNCTION, 'test_function')])
def test_failed_foreground_job_releases_waiting_caller(agent, monkeypatch, mode, handler):
    worker, _, _ = agent
    future = Future()
    worker.set_future(future)
    monkeypatch.setattr(worker, '_LLMAgent__ask_for_' + handler, Mock(side_effect=KeyError('bad reply')))
    worker.push_to_queue(QuestionPayload(mode))
    with pytest.raises(RuntimeError, match='GUI model request'):
        future.result(timeout=2)
    assert worker.wait_until_queue_empty(timeout=2)


def test_wait_for_summaries_returns_while_job_is_still_pending(agent, monkeypatch):
    from threading import Event

    worker, _, _ = agent
    release = Event()
    entered = Event()

    def overview(payload):
        entered.set()
        release.wait(timeout=2)

    monkeypatch.setattr(worker, '_LLMAgent__ask_for_overview', overview)
    worker.push_to_queue(QuestionPayload(QuestionMode.OVERVIEW))
    try:
        assert entered.wait(timeout=1)
        assert worker.wait_until_queue_empty(timeout=0) is False
    finally:
        release.set()
    assert worker.wait_until_queue_empty(timeout=2)


def test_success_keeps_gui_usage_accounting(agent, tmp_path):
    worker, create, _ = agent
    reply = completion('```json\n{"Overview": "ready"}\n```')
    reply.usage = SimpleNamespace(model_dump=lambda: {'prompt_tokens': 3, 'completion_tokens': 2})
    create.return_value = reply
    assert worker._LLMAgent__get_response('summary') == {'Overview': 'ready'}
    assert json.loads((tmp_path / 'token-usage.jsonl').read_text(encoding='utf-8')) == {
        'model': 'test-model', 'usage': {'prompt_tokens': 3, 'completion_tokens': 2}}


@pytest.mark.parametrize('clusters,wait_seconds,start_navigation', [((), 0, False), (('ready',), 3, True)])
def test_maestro_guidance_does_not_block_on_pending_summaries(clusters, wait_seconds, start_navigation):
    from droidbot.policy.utg_based_policy import Mode, UtgBasedInputPolicy

    policy = UtgBasedInputPolicy.__new__(UtgBasedInputPolicy)
    policy.logger = Mock()
    policy.maestro_runtime = Mock(early_guidance_ready=Mock(return_value=True))
    policy._live_state = Mock()
    policy._UtgBasedInputPolicy__cv_monitor = None
    policy._UtgBasedInputPolicy__current_mode = Mode.EXPLORE
    worker = Mock(wait_until_queue_empty=Mock(return_value=False),
                  maestro_ranked_clusters=Mock(return_value=clusters))
    policy._UtgBasedInputPolicy__llm_agent = worker
    policy._UtgBasedInputPolicy__prepare_for_navigate = navigate = Mock()
    policy._UtgBasedInputPolicy__switch_mode()
    worker.wait_until_queue_empty.assert_called_once_with(timeout=wait_seconds)
    assert navigate.called is start_navigation


@pytest.mark.parametrize('phase', ['navigation', 'test_function'])
def test_failed_legacy_request_returns_to_exploration_without_marking_function(phase):
    from droidbot.policy.llm_agent import GUIRequestError
    from droidbot.policy.utg_based_policy import UtgBasedInputPolicy

    policy = UtgBasedInputPolicy.__new__(UtgBasedInputPolicy)
    policy.logger = Mock()
    policy.maestro_runtime = None
    policy._UtgBasedInputPolicy__llm_agent = Mock()
    policy._UtgBasedInputPolicy__total_guide_times = 0
    policy._UtgBasedInputPolicy__executed_steps = 0
    policy.current_state = Mock()
    future = Future()
    future.set_exception(GUIRequestError('GUI model request failed'))
    policy._UtgBasedInputPolicy__future = future
    policy._UtgBasedInputPolicy__reset_future = Mock()
    policy._UtgBasedInputPolicy__prepare_back_to_explore = recover = Mock()
    handler = (policy._UtgBasedInputPolicy__prepare_for_navigate if phase == 'navigation'
               else policy._UtgBasedInputPolicy__prepare_test_function)
    handler()
    recover.assert_called_once_with(mark_tested=False)


def test_invalid_rank_keeps_previous_clusters_available(agent, monkeypatch):
    worker, _, _ = agent
    clusters = [Mock(get_id=Mock(return_value=i), to_description=Mock(return_value='<page/>')) for i in range(6)]
    worker._LLMAgent__top_valued_cluster = clusters[:5]
    worker._LLMAgent__utg.find_cluster_by_id.side_effect = lambda idx: {i: c for i, c in enumerate(clusters)}.get(idx)
    good = {'Overview': 'page', 'Function List': {}}
    monkeypatch.setattr(worker, '_LLMAgent__get_response', Mock(side_effect=[
        {**good, 'Top5': [1, 999]}, {**good, 'Top5': ['State5', 1]}]))
    payload = QuestionPayload(QuestionMode.OVERVIEW, cluster=clusters[5])
    with pytest.raises(RuntimeError, match='GUI model request'):
        worker._LLMAgent__ask_for_overview(payload)
    assert worker.maestro_ranked_clusters() == tuple(clusters[:5])
    worker._LLMAgent__ask_for_overview(payload)
    assert worker.maestro_ranked_clusters() == tuple(clusters[i] for i in (5, 1, 0, 2, 3, 4))
