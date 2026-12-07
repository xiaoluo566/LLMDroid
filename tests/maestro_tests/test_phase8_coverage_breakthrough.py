"""Phase 8 regression tests for bounded Android coverage recovery."""

import json
from dataclasses import replace
from types import SimpleNamespace
from unittest.mock import Mock, call

import pytest

from maestro import android_oracle, android_runtime, guidance_evidence, reactive_form, subtree_frontier
from maestro.android_bridge import snapshot_from_device
from maestro.creation_workflow import matches_confirmed_entry
from maestro.goal_selection import navigation_action_key
from maestro.schemas import ActionKind, ActionProposal, ExecutionRecord, GoalState, PageSnapshot, WidgetSnapshot

from . import test_reactive_form as forms
from .test_android_arrival_runtime import view
from .test_guidance_evidence import _shortlist_summary
from .test_phase5_frontier_runtime import case, fire, open_hub, screen
from .test_phase6_coverage_breakthrough import navigation_candidate


def snapshot(runtime, native):
    return snapshot_from_device(runtime.run_id, runtime.version, native)


def test_back_preflight_allows_dynamic_ticks_but_rejects_ancestor_hubs(case, monkeypatch):
    hub = screen('hub', view('branch', 'Branch'))
    leaf = screen('leaf', index=3)
    runtime = open_hub(case, monkeypatch, hub)
    fire(case, hub, leaf, 'branch')
    event = runtime.prepare(leaf)
    assert event.name == 'BACK'
    bind = Mock(wraps=android_runtime.bind_event)
    monkeypatch.setattr(android_runtime, 'bind_event', bind)

    tick = screen('ticked', family=leaf.structure_str, activity=leaf.foreground_activity)
    assert runtime.preflight(event, tick)
    assert not runtime.preflight(event, hub)
    assert not runtime.preflight(event, screen(
        'hub-ticked', family=hub.structure_str, activity=hub.foreground_activity))
    assert not runtime.preflight(event, screen('leaf', activity='app/.Other'))
    assert not runtime.preflight(event, screen('leaf', activity='outside/.Leaf'))
    assert not runtime.preflight(event, None)
    runtime._before_activity = None
    assert runtime.preflight(event, tick)
    bind.assert_not_called()


DISMISS_LABELS = (
    '我会考虑一下', '以后再说', '下次再说', '不，谢谢', '不了',
    'No thanks', 'Maybe next time', 'Skip for now', 'Got it',
)


@pytest.mark.parametrize('label', DISMISS_LABELS)
def test_dismiss_labels_are_excluded_from_forward_selection(case, label):
    native = screen('modal', view('action', label), view('tool', 'Tool'))
    actions = subtree_frontier.discover_frontier_actions(
        native, snapshot(case.runtime, native), case.runtime.utg, frozenset())
    assert guidance_evidence.dismiss_action(label, None)
    assert not guidance_evidence.is_structural_hub_control('app:id/settings', label)
    assert [action.label for action in actions] == ['Tool']


def test_noop_back_uses_live_dismiss_and_resumes_queued_sibling(case, monkeypatch):
    hub = screen('hub', view('branch', 'Branch'), view('sibling', 'Sibling'))
    modal = screen(
        'modal', view('cancel', ''), view('decline', 'No thanks'),
        dict(view('safe_label', 'Got it'), visible=False),
        view('risky', 'Close and share'), dict(view('inactive', 'Close'), enabled=False),
        activity='app/.Modal', index=3,
    )
    runtime = open_hub(case, monkeypatch, hub)
    fire(case, hub, modal, 'branch')
    fire(case, modal, modal, 'BACK')

    planned = runtime._frontier_session.active_action
    assert (planned.kind, planned.label, planned.category) == (ActionKind.CLICK, 'No thanks', 'back')
    assert runtime._frontier_session.tried_backtrack_dismiss_ids == {planned.widget_id}
    fire(case, modal, hub, 'decline')
    assert not runtime._frontier_session.tried_backtrack_dismiss_ids
    assert () not in runtime._attempted_follow_ups
    assert runtime.prepare(hub).view['resource_id'] == 'app:id/sibling'


@pytest.mark.parametrize('fresh_variant', ['occluded', 'moved', 'changed'])
def test_dismiss_preflight_still_requires_a_live_click(case, monkeypatch, fresh_variant):
    hub = screen('hub', view('branch', 'Branch'), view('sibling', 'Sibling'))
    root = dict(view('root', '', temp_id=0, parent=-1), clickable=False)
    content = dict(view('content', '', temp_id=1, parent=0, children=[2]), clickable=False)
    exit_button = dict(view('exit', 'No thanks', temp_id=2, parent=1), bounds=[[40, 40], [60, 60]])
    modal = screen('modal', root, content, exit_button, index=3)
    modal.width = modal.height = 100
    runtime = open_hub(case, monkeypatch, hub)
    fire(case, hub, modal, 'branch')
    fire(case, modal, modal, 'BACK')
    event = runtime.prepare(modal)
    assert event.view is exit_button
    if fresh_variant == 'occluded':
        overlay = dict(view('overlay', '', temp_id=3, parent=0, children=[4]),
                       bounds=[[0, 0], [100, 100]])
        overlay_label = dict(view('message', 'Modal', temp_id=4, parent=3), clickable=False)
        fresh = screen('modal', dict(root), dict(content), dict(exit_button), overlay, overlay_label)
        fresh.width = fresh.height = 100
        assert next(widget for widget in snapshot(runtime, fresh).widgets
                    if widget.resource_id == 'app:id/exit').input_occluded
    elif fresh_variant == 'moved':
        fresh = screen('modal', dict(exit_button, bounds=[[60, 40], [80, 60]]))
    else:
        fresh = screen('modal', dict(exit_button, text='Subscribe'))
    assert not runtime.preflight(event, fresh)


def test_nonclosing_dismiss_is_tried_once_before_frontier_stops(case, monkeypatch):
    hub = screen('hub', view('branch', 'Branch'), view('sibling', 'Sibling'))
    modal = screen('modal', view('exit', 'No thanks'), index=3)
    runtime = open_hub(case, monkeypatch, hub)
    fire(case, hub, modal, 'branch')
    fire(case, modal, modal, 'BACK')
    fire(case, modal, modal, 'exit')
    assert runtime._frontier_session is None
    assert case.records('frontier_finished')[-1]['reason'] == 'frontier_backtrack_did_not_return'


@pytest.mark.parametrize('label', [
    'Facebook', 'Twitter', 'Instagram', 'YouTube', 'LinkedIn', 'TikTok', 'Reddit', 'Telegram',
    'Discord', 'GitHub', 'Learn more', 'Read more', 'More info', 'Help center', 'Feedback',
    'Contact us', 'Tell a friend', 'Invite friends', 'Refer a friend', 'Import list', 'Export list',
    'Export data', 'Import data', 'Open in browser', '了解详情', '了解更多', '查看帮助',
    '帮助与反馈', '意见反馈', '联系我们', '告诉朋友', '邀请好友', '推荐给朋友', '粉丝专页',
    '导入列表', '导出列表', '导入数据', '导出数据', '在浏览器中打开', '社交网络',
])
def test_external_risk_checks_labels_and_resource_names(label):
    assert guidance_evidence.is_external_risk_control(None, label)
    assert guidance_evidence.is_external_risk_control(f'app:id/{label.lower().replace(" ", "_")}')


@pytest.mark.parametrize('label', ['Details', 'View details', '查看详情', 'Data'])
def test_ordinary_detail_and_data_controls_are_safe(label):
    assert not guidance_evidence.is_external_risk_control('app:id/data', label)


def test_external_follow_up_preserves_queue_and_attempt_history(case, monkeypatch):
    hub = screen('hub', view('branch', 'Branch'), view('sibling', 'Sibling'))
    outside = screen('outside', activity='outside/.Chooser')
    runtime = open_hub(case, monkeypatch, hub)
    session = runtime._frontier_session
    abandoned = session.active_action.family_action
    assert abandoned

    fire(case, hub, outside, 'branch')

    recovered = runtime._frontier_session
    assert recovered is not None and recovered.pending_rescan
    assert recovered.external_recoveries == 1
    assert recovered.total_actions == session.total_actions + 1
    assert recovered.frames == session.frames
    assert recovered.active_action is None and not recovered.pending_backtrack
    assert runtime.state.budget == runtime._guidance_budget
    assert abandoned in runtime._attempted_follow_ups
    completed, = case.records('follow_up_finished')
    assert completed['status'] == 'UNKNOWN' and completed['evidence_ref']
    assert case.records('goal_finished')[0]['status'] == 'PASS'
    assert not runtime.uncertain_write
    assert runtime.prepare(hub).view['resource_id'] == 'app:id/sibling'


@pytest.mark.parametrize('restriction, recovers', [
    ('one_prior_recovery', True), ('recovery_limit', False), ('empty_queue', False),
    ('event_budget', False), ('backtrack_limit', False),
])
def test_external_recovery_is_bounded(case, monkeypatch, restriction, recovers):
    hub = screen('hub', view('branch', 'Branch'), view('sibling', 'Sibling'))
    runtime = open_hub(case, monkeypatch, hub)
    session = runtime._frontier_session
    if restriction == 'empty_queue':
        session = replace(session, frames=[replace(session.frames[0], queue=())])
    elif restriction == 'event_budget':
        runtime.state = replace(runtime.state, budget=replace(runtime.state.budget, events_left=2))
    elif restriction == 'backtrack_limit':
        session = replace(session, backtracks=subtree_frontier.MAX_BACKTRACKS)
    else:
        session = replace(session, external_recoveries=1 if recovers else 2)
    runtime._frontier_session = session

    fire(case, hub, screen('outside', activity='outside/.Chooser'), 'branch')

    if recovers:
        assert runtime._frontier_session.external_recoveries == 2
    else:
        assert runtime.state is None and runtime._frontier_session is None


@pytest.mark.parametrize('delay', [0, 0.5])
def test_missing_destination_recaptures_and_persists_third_observation(case, monkeypatch, delay):
    hub = screen('hub', view('branch', 'Branch'))
    observed = screen('settled', index=3)
    runtime = open_hub(case, monkeypatch, hub)
    runtime._to_state_recapture_delay = delay
    event = runtime.prepare(hub)
    assert runtime.preflight(event, hub)
    sleep = Mock()
    monkeypatch.setattr(android_runtime.time, 'sleep', sleep)
    collect = Mock(side_effect=[OSError('temporary capture failure'), None, observed])
    event_log = SimpleNamespace(
        tag='recaptured', from_state=hub, to_state=None, dispatched=True,
        device=SimpleNamespace(get_current_state=collect), save_views=Mock(),
    )
    event_path = case.case.output / 'events' / 'event_recaptured.json'
    event_log.save2dir = Mock(side_effect=lambda: event_path.write_text(
        json.dumps({'start_state': hub.state_str, 'stop_state': event_log.to_state.state_str}),
        encoding='utf-8'))

    runtime.on_event_result(event, event_log)

    assert collect.call_count == android_runtime.MAX_TO_STATE_RECAPTURES == 3
    assert sleep.call_args_list == ([call(0.5), call(1.0), call(1.5)] if delay else [])
    assert event_log.to_state is observed
    event_log.save2dir.assert_called_once()
    event_log.save_views.assert_called_once()
    assert case.records('to_state_recaptured')[-1]['attempt'] == 3
    assert case.records('execution_record')[-1]['record']['execution_status'] == 'OBSERVED'


def test_progress_settling_stays_at_two_fixed_delay_captures(case, monkeypatch):
    runtime = case.runtime
    runtime._to_state_recapture_delay = 0.5
    progress = dict(view('loading', '', **{'class': 'android.widget.ProgressBar'}), clickable=False)
    loading = screen('loading', progress)
    collect = Mock(return_value=loading)
    event_log = SimpleNamespace(device=SimpleNamespace(get_current_state=collect), to_state=loading)
    sleep = Mock()
    monkeypatch.setattr(android_runtime.time, 'sleep', sleep)

    assert runtime._settle_follow_up_progress(event_log, loading) is loading

    assert collect.call_count == 2
    assert sleep.call_args_list == [call(0.5), call(0.5)]


@pytest.mark.parametrize('observed, expected, prior, matches', [
    (' work ', 'Work', (), True), ('#work', 'Work', (), True),
    ('WORK (4)', 'Work', (), True), ('#strasse【2】', 'Straße', (), True),
    (' #work ', 'Work', (' #WORK ',), False), ('work', 'Work', ('WORK', None), False),
    ('Work in progress', 'Work', (), False), ('  ', 'Work', (), False), ('work', '', (), False),
])
def test_creation_uses_casefold_with_exact_match_boundaries(observed, expected, prior, matches):
    assert matches_confirmed_entry(observed, expected, prior) is matches


@pytest.mark.parametrize('change, expected', [
    ('exact', 'PASS'), ('rehashed', 'PASS'), ('wrong_value', 'FAIL'), ('ambiguous', 'UNKNOWN'),
    ('moved', 'UNKNOWN'), ('non_editable', 'UNKNOWN'), ('resource_present', 'UNKNOWN'),
    ('resource_rehashed', 'UNKNOWN'), ('no_bounds', 'UNKNOWN'),
])
def test_text_oracle_recovers_only_unique_resource_less_editables(change, expected):
    bounds = (1, 2, 30, 40)
    original = WidgetSnapshot('field', 'editable', 'Prompt',
                              'app:id/field' if change == 'resource_rehashed' else None,
                              bounds=None if change == 'no_bounds' else bounds)
    before = PageSnapshot('run', 1, 'before', (original,))
    action = ActionProposal('input', ActionKind.TEXT, 'field', 1, value='Value')
    state = GoalState('run', 'goal', 1)
    rule = android_oracle.propose_rule(action, state, before)
    updated = replace(original, widget_id='field' if change == 'exact' else 'rehashed', text='Value')
    if change == 'moved':
        updated = replace(updated, bounds=(2, 2, 30, 40))
    if change == 'non_editable':
        updated = replace(updated, widget_type='label')
    if change == 'resource_present':
        updated = replace(updated, resource_id='app:id/field')
    if change == 'wrong_value':
        updated = replace(updated, text='Different')
    widgets = (updated, replace(updated, widget_id='duplicate')) if change == 'ambiguous' else (updated,)
    after = PageSnapshot('run', 2, 'after', widgets)

    executed = state.with_pending_action(action).apply_execution(
        ExecutionRecord(action.action_id, True, 1, 2, 'OBSERVED'))
    verdict = android_oracle.assess(rule, executed, after, 'event')

    assert verdict.status == expected


@pytest.mark.parametrize('field_id, field_label, heading, submit', [
    ('field', 'Password', '', 'Continue'), ('passcode', '', '', 'Next'),
    ('pin', '', '', 'OK'), ('field', 'Captcha', '', 'Submit'),
    ('field', 'Verification code', '', 'Continue'), ('field', '验证码', '', '继续'),
    ('field', 'Name', 'Show password', 'Next'), ('field', 'Name', 'Hide password', 'Next'),
    ('field', 'Name', '显示密码', 'Next'), ('field', 'Name', 'Sign up', 'Continue'),
    ('field', 'Name', 'Create account', 'Next'), ('field', 'Name', '登录/加入服务', '继续'),
    ('field', 'Name', '', 'Register'), ('field', 'Name', '', 'Log in'),
    ('field', 'Name', '', 'Sign in'), ('field', 'Name', '', '注册'),
])
def test_reactive_form_excludes_authentication(field_id, field_label, heading, submit, case):
    title = dict(view('heading', heading, **{'class': 'android.widget.TextView'}), clickable=False)
    page = screen('form', view(field_id, field_label, editable=True), title, view('action', submit))
    assert reactive_form.detect_reactive_form(snapshot(case.runtime, case.origin),
                                              snapshot(case.runtime, page)) is None


@pytest.mark.parametrize('label', [
    'Add', 'Save', 'Create', 'Apply', 'Next', 'Continue', 'Submit', 'OK',
    '添加', '保存', '确定', '完成', '应用',
])
def test_regular_local_forms_still_allow_generic_submit_labels(case, label):
    page = screen('form', view('title', 'Name', editable=True),
                  view('pin_note', 'Pin note'), view('action', label))
    assert reactive_form.detect_reactive_form(snapshot(case.runtime, case.origin),
                                              snapshot(case.runtime, page)) is not None


@pytest.mark.parametrize('outcome', ['closed', 'still_open', 'changed_value'])
def test_reactive_form_keeps_rehashed_field_value_and_closure_verified(case, monkeypatch, outcome):
    def editor(fingerprint, value):
        return screen(fingerprint, dict(view('field', value, editable=True), resource_id=None,
                                        content_description='' if value != 'Name' else 'Name'),
                      view('save', 'Save'), index=3)

    hub = screen('hub', view('edit', 'Edit'), view('sibling', 'Sibling'))
    opened = editor('opened', 'Name')
    filled = editor('filled', 'Example')
    runtime = open_hub(case, monkeypatch, hub)
    forms.configure_data(case, monkeypatch, ['Example'])
    assert snapshot(runtime, opened).widgets[0].widget_id != snapshot(runtime, filled).widgets[0].widget_id

    fire(case, hub, opened, 'edit')
    assert forms.execute(case, opened, filled, 'type-name').text == 'Example'
    submit = runtime.prepare(filled)
    assert submit is not None and runtime.preflight(submit, filled)
    if outcome == 'changed_value':
        assert not runtime.preflight(submit, editor('filled', 'Different'))
    else:
        result = hub if outcome == 'closed' else editor('validation-error', 'Example')
        case.report(submit, filled, result, 'save')
        assert case.records('reactive_form_finished')[-1]['status'] == (
            'PASS' if outcome == 'closed' else 'UNKNOWN')


@pytest.mark.parametrize('different_key', ['same', 'activity', 'submit', 'label'])
def test_frontier_attempts_each_reactive_form_key_once(case, monkeypatch, different_key):
    def editor(fingerprint, *, activity='app/.Editor', submit='save', label='Save'):
        button = dict(view('submit', label), resource_id=None) if submit is None else view(submit, label)
        return screen(fingerprint, view('name', 'Name', editable=True), button, activity=activity)

    hub = screen('hub', view('first', 'First'), view('second', 'Second'), view('sibling', 'Sibling'))
    initial = editor('initial', submit=None if different_key == 'label' else 'save')
    filled = screen('filled', view('name', 'Example', editable=True), dict(initial.views[1]),
                    activity=initial.foreground_activity)
    reopened = editor('reopened', **{
        'same': {}, 'activity': {'activity': 'app/.Other'}, 'submit': {'submit': 'apply'},
        'label': {'submit': None, 'label': 'Apply'},
    }[different_key])
    runtime = open_hub(case, monkeypatch, hub)
    forms.configure_data(case, monkeypatch, ['Example'])
    fire(case, hub, initial, 'first')
    assert fire(case, initial, filled, 'name').text == 'Example'
    assert forms.execute(case, filled, hub, 'save').view is filled.views[1]
    fire(case, hub, reopened, 'second')

    assert len(case.records('reactive_form_detected')) == (1 if different_key == 'same' else 2)
    if different_key == 'same':
        assert runtime.prepare(reopened).name == 'BACK'


@pytest.mark.parametrize('resource, label, structural', [
    ('pref_metronome', 'Metronome', False), ('pref_grid_style', 'Grid style', False),
    ('pref_progress_type', 'Progress type', False), ('settings', 'Select metronome', False),
    ('settings', 'Confirm metronome sound selection', False), ('settings', 'Select grid style', False),
    ('settings', 'Set number of concurrent activities', False), ('settings', '设置每行显示数量', False),
    ('settings', '选择网格', False), ('settings', '确认选择', False), ('settings', '切换样式', False),
    ('settings', 'Cancel', False), ('data', 'Data', False), ('options', '设置', True),
    ('options', '应用设置', True), ('options', '通用', True),
    ('entry', 'Open Logging settings', True), ('entry', 'Open settings', True),
    ('entry', 'Navigate to More', True), ('entry', 'Navigate to Tools', True),
    ('entry', 'Create category', True), ('entry', '创建分类', True),
    *(('entry', label, True) for label in (
        'More', 'Menu', 'Drawer', 'Explore', 'Discover', 'Search', 'History', 'Bookmarks', 'Favorites',
        '更多', '菜单', '探索', '发现', '搜索', '历史', '收藏', '书签',
    )),
])
def test_structural_hubs_distinguish_navigation_from_leaf_settings(resource, label, structural):
    assert guidance_evidence.is_structural_hub_control(f'app:id/{resource}', label) is structural


@pytest.mark.parametrize('cost, hub, entry, unreached, creation, excluded, allowed', [
    (5, False, False, False, True, '', True), (6, False, True, False, True, '', False),
    (7, False, False, True, False, '', False), (6, True, False, False, True, '', False),
    (6, True, False, True, False, '', True), (10, True, True, False, False, '', True),
    (11, True, True, False, False, '', False), (4, True, False, False, False, '', False),
    *((10, True, True, False, False, risk, False) for risk in (
        'external_risk', 'dismiss_action', 'scroll_only', 'route_failed_cluster',
        'stale_ephemeral_anchor', 'anchor_missing_state',
    )),
])
def test_extended_route_requires_high_value_and_long_route_navigation(
        cost, hub, entry, unreached, creation, excluded, allowed):
    candidate = SimpleNamespace(candidate_id='candidate')
    summary = dict.fromkeys((
        'external_risk', 'dismiss_action', 'scroll_only', 'route_failed_cluster',
        'stale_ephemeral_anchor', 'anchor_missing_state', 'open_form_submit',
    ), False)
    summary.update(route_actions=cost, structural_hub=hub, first_entry=entry,
                   unreached_navigation=unreached, container_creation=creation)
    if excluded:
        summary[excluded] = True

    result = android_runtime.AndroidRuntime._extended_chain_candidates(
        (candidate,), {candidate.candidate_id: summary})

    assert result == ((candidate,) if allowed else ())


@pytest.mark.parametrize('resource, label', [
    ('free_trial', 'Continue'), ('a_banner', 'Premium'), ('a_banner', 'Free trial'),
    ('a_banner', 'Subscribe'), ('a_banner', 'Subscription'), ('a_banner', 'Upgrade'),
    ('a_banner', 'Sign in'), ('a_banner', 'Log in'), ('a_banner', 'Create account'),
    ('a_banner', '免费试用'), ('a_banner', '高级功能'), ('a_banner', '高级版'),
    ('a_banner', '升级'), ('a_banner', '订阅'), ('a_banner', '会员'),
    ('a_banner', '登录/加入服务'), ('a_banner', '注册'),
])
def test_frontier_demotes_paid_and_account_controls_by_label_or_resource(case, resource, label):
    native = screen('hub', view(resource, label), view('z_feature', 'Checks'))
    actions = subtree_frontier.discover_frontier_actions(
        native, snapshot(case.runtime, native), case.runtime.utg, frozenset())
    assert [(action.label, action.low_value_promo) for action in actions] == [
        ('Checks', False), (label, True),
    ]


def test_frontier_limits_and_planner_timeout():
    assert subtree_frontier.MAX_SIBLINGS_BY_DEPTH == (10, 4, 2)
    assert subtree_frontier.MAX_SUBTREE_ACTIONS == 20
    assert subtree_frontier.FrontierPlanner(Mock()).timeout_seconds == 15.0
    assert subtree_frontier.FrontierPlanner(Mock(), timeout_seconds=2.0).timeout_seconds == 2.0


def test_frontier_demotes_account_banner_after_free_transit():
    gateway = subtree_frontier.FrontierAction(
        ActionKind.CLICK, 'gateway', 'app:id/gateway', 'Tools', (), False, False, 'transit')
    promo = replace(gateway, widget_id='promo', label='Premium', category='click', low_value_promo=True)

    assert subtree_frontier.rank_frontier_actions_heuristic((promo, gateway)) == (gateway, promo)


@pytest.mark.parametrize('dispatches, exhausted, verified', [
    (1, False, False), (1, True, True), (2, False, True),
])
def test_navigation_dispatch_limits_still_apply(case, monkeypatch, dispatches, exhausted, verified):
    event = case.select(monkeypatch, first_entry=True)
    runtime = case.runtime
    candidate, source = navigation_candidate(case)
    key = navigation_action_key(candidate)
    runtime._navigation_dispatch_counts[key] = dispatches - 1
    case.report(event, case.origin, case.origin, 'unchanged-navigation')
    if exhausted:
        runtime._frontier_exhausted_hubs.add(candidate.target_cluster_id)
    _, summaries, _ = runtime._rank_guidance(
        (candidate,), snapshot(runtime, case.origin), case.origin.get_id(), {},
        {candidate.candidate_id: 0}, {}, case.origin, sources=(source,),
    )
    assert runtime._navigation_dispatch_counts[key] == dispatches
    assert summaries[candidate.candidate_id]['goal_verified'] is verified


def test_shortlist_reserves_priority_three_unreached_navigation(case):
    current, _ = navigation_candidate(case)
    remote = replace(current, candidate_id='remote', target_cluster_id='2',
                     function='Open records', navigation_identity=None)
    summaries = {
        current.candidate_id: _shortlist_summary(route=0, priority=3, unreached_navigation=True),
        remote.candidate_id: _shortlist_summary(route=4, score=10, priority=0),
    }

    picked = guidance_evidence.guidance_shortlist((remote, current), summaries, limit=2, stagnant=True)

    assert [candidate for candidate, _ in picked] == [current, remote]
