"""Stage A contracts for generic coverage fixes."""

from dataclasses import replace
from types import SimpleNamespace

import pytest

from .test_android_arrival_runtime import page as native_page, view
from .test_goal_selection import Backend
from .test_phase5_frontier_runtime import case, fire, open_hub, screen
from .test_window_chain import chain_pool
from maestro import android_runtime, creation_workflow, guidance_evidence, reactive_form, subtree_frontier
from maestro.android_arrival import candidate_origin
from maestro.android_bridge import CandidatePool, GuidanceSource, snapshot_from_device
from maestro.goal_selection import GoalCandidate, ModelGoalSelector
from maestro.schemas import ActionKind, Budget, GoalStatus, PageSnapshot, WidgetSnapshot


def test_selector_explains_structural_hub_priority():
    candidate = GoalCandidate('run', 'tools', 'page', 'navigate to Tools', 'observation', '1')
    summary = {'candidate_id': 'tools', 'structural_hub': True, 'first_entry': True}
    backend = Backend({'candidate_id': 'tools'})

    choice = ModelGoalSelector(backend).choose_guidance(
        'run', ((candidate, summary),), Budget(), 'request', prefer_current_page=True,
    )

    assert choice.candidate == candidate
    request = backend.requests[0]
    assert request.payload['candidates'] == [summary]
    sentence = next((line for line in request.payload['instruction'].split('。')
                     if 'structural_hub' in line), '')
    assert all(term in sentence for term in (
        'structural_hub', 'first_entry', 'unreached_navigation', 'coverage_score < 0.2',
        'container_creation', 'open_form_submit', 'prefer_current_page',
    ))


@pytest.mark.parametrize('entity,title,submit,cancel,secondary', [
    ('tag', '新标签', '添加', '取消', [('order_picker', '添加到底部')]),
    ('category', '创建类别', '', '转到上一层级', [
        ('order_button', '添加到底部'), ('description_container', '添加描述'),
    ]),
    ('category', '创建类别', 'Save', '返回', [
        ('order_button', 'Add to bottom'), ('description_container', 'Add description'),
    ]),
])
def test_creation_and_reactive_forms_share_one_real_submit(entity, title, submit, cancel, secondary):
    widgets = (
        WidgetSnapshot('outer', 'label', title, bounds=(0, 0, 200, 300)),
        WidgetSnapshot('wrapper', 'label', title, bounds=(20, 0, 150, 40)),
        WidgetSnapshot('title', 'label', title, bounds=(20, 0, 150, 40)),
        WidgetSnapshot('name', 'input'),
        WidgetSnapshot('submit', 'button', submit, 'app:id/apply_button'),
        WidgetSnapshot('cancel', 'button', cancel),
        *(WidgetSnapshot(resource, 'button', label, f'app:id/{resource}')
          for resource, label in secondary),
    )
    before = PageSnapshot('run', 0, 'list')
    page = PageSnapshot('run', 1, 'create', widgets)
    creation = creation_workflow._creation_form(entity, page)
    reactive = reactive_form.detect_reactive_form(before, page)
    assert (creation.title, creation.field, creation.submit, creation.cancel) == widgets[2:6]
    assert reactive.fields == (creation.field,)
    assert reactive.submit == creation.submit


@pytest.mark.parametrize('second_title,second_bounds', [
    ('Create folder', (60, 0, 110, 50)),
    (' New Folder ', (10, 10, 40, 40)),
    ('Create folder', None),
])
def test_creation_rejects_ambiguous_titles(second_title, second_bounds):
    page = PageSnapshot('run', 1, 'create', (
        WidgetSnapshot('title_a', 'label', 'Create folder', bounds=(0, 0, 50, 50)),
        WidgetSnapshot('title_b', 'label', second_title, bounds=second_bounds),
        WidgetSnapshot('name', 'input'),
        WidgetSnapshot('submit', 'button', 'Create'),
    ))
    with pytest.raises(ValueError, match='unambiguous matching creation form'):
        creation_workflow._creation_form('folder', page)


@pytest.mark.parametrize('resource,label,expected', [
    ('primary', 'Add', True),
    ('primary', '添加', True),
    ('primary', 'Add to top', False),
    ('primary', 'Save as template', False),
    ('primary', '开始日期', False),
    ('sort_option', 'Apply', False),
    ('reminder_picker', 'Confirm', False),
    ('promo_button', 'Create', False),
])
def test_submit_classification_rejects_secondary_form_controls(resource, label, expected):
    widget = WidgetSnapshot('control', 'button', label, f'app:id/{resource}')
    assert creation_workflow._is_safe_submit(widget) is expected
    assert reactive_form._is_submit_control(widget) is expected


@pytest.mark.parametrize('control_flag', [None, 'clickable', 'checkable', 'long_clickable'])
def test_only_interactive_containers_inherit_descendant_labels(control_flag):
    wrapper = dict(view('wrapper', ''), clickable=False, temp_id=1, children=[2])
    if control_flag:
        wrapper = dict(wrapper, **{control_flag: True})
    title = dict(view('title', 'New folder'), clickable=False, temp_id=2, parent=1)
    page = snapshot_from_device('run', 1, native_page(wrapper, title))
    labels = {widget.resource_id: widget.text for widget in page.widgets}
    assert labels == {
        'app:id/wrapper': 'New folder' if control_flag else '',
        'app:id/title': 'New folder',
    }


@pytest.mark.parametrize('resource,label,risk', [
    ('pref_calendar', 'Default', True),
    ('calendar_type', '', True),
    (None, 'Calendar system', True),
    (None, '日历 系统默认', True),
    (None, 'گاه‌شماری هجری خورشیدی', True),
    (None, 'التقويم', True),
    (None, 'לוח שנה', True),
    ('tab_calendar', 'Calendar', False),
    ('nav_schedule', 'Schedule', False),
    (None, '日历', False),
])
def test_calendar_preferences_are_risky_and_calendar_tabs_remain_available(resource, label, risk):
    resource_id = f'app:id/{resource}' if resource else None
    assert guidance_evidence.is_external_risk_control(resource_id, label) is risk


@pytest.mark.parametrize('label,dismiss', [
    ('Exit onboarding', True), ('Leave tutorial', True), ('Quit walkthrough', True),
    ('退出新手引导', True), ('Finish tutorial', False), ('Skip forward', False),
    ('Skip track', False), ('Skip to next chapter', False),
])
def test_exit_onboarding_is_a_dismiss_but_content_navigation_is_not(label, dismiss):
    assert guidance_evidence.dismiss_action(label, None) is dismiss


@pytest.mark.parametrize('resource,label,widget_class,eligible', [
    ('progress_indicator', 'Running', 'android.widget.Button', False),
    ('download_progress_bar', 'Download', 'android.widget.Button', False),
    ('loading_bar', '', 'android.widget.Button', False),
    ('status', 'In progress', 'android.widget.ProgressBar', False),
    (None, '- 28分钟前', 'android.widget.Button', False),
    (None, '• 3 hours ago', 'android.widget.Button', False),
    (None, '28 minutes remaining', 'android.widget.Button', True),
    ('history', '28 minutes ago', 'android.widget.Button', True),
    ('progress_report', 'Progress report', 'android.widget.Button', True),
    ('view_progress', 'View progress', 'android.widget.Button', True),
])
def test_follow_up_filters_only_transient_ui_controls(resource, label, widget_class, eligible):
    resource_id = f'app:id/{resource}' if resource else None
    widget = WidgetSnapshot('control', 'button', label, resource_id)
    control = dict(view('control', label, **{'class': widget_class}), resource_id=resource_id)
    state = native_page(control)
    assert (guidance_evidence._follow_up(state, widget, control, ActionKind.CLICK, {}) is not None) is eligible


@pytest.mark.parametrize('resource,label,hub', [
    ('navigation_reading_lists', 'Saved', True),
    ('nearby_places', '', True),
    ('device_overview', 'Overview', True),
    (None, '统计', True),
    (None, '阅读清单', True),
    ('tab_settings', 'Dismiss', False),
    ('network', 'Exit onboarding', False),
    ('export_tasks', 'Export tasks', False),
])
def test_structural_hubs_include_generic_modules_and_exclude_dismissals(resource, label, hub):
    resource_id = f'app:id/{resource}' if resource else None
    assert guidance_evidence.is_structural_hub_control(resource_id, label) is hub


def phase7_shortlist(*entries, limit, prefer_current_page=False):
    candidates, summaries = [], {}
    for index, (name, flags) in enumerate(entries):
        candidates.append(GoalCandidate('run', name, name, 'Open detail', 'test',
                                        target_cluster_id=flags.get('cluster', name)))
        summaries[name] = {
            'coverage_score': 0, 'first_entry': False, 'exploration_priority': 4,
            'navigation_no_transition_origins': 0, 'source_rank': index, 'route_actions': 4,
            'goal_verified': False, 'recent_route_failure': False, **flags,
        }
    return tuple(candidate.candidate_id for candidate, _ in guidance_evidence.guidance_shortlist(
        candidates, summaries, limit=limit, prefer_current_page=prefer_current_page))


@pytest.mark.parametrize('qualifying_flags', [
    {'unverified_creation': True, 'exploration_priority': 2},
    {'container_creation': True}, {'open_form_submit': True},
])
def test_shortlist_only_reserves_grounded_creation_slots(qualifying_flags):
    choices = phase7_shortlist(
        ('main', {'coverage_score': 1.0}),
        ('stale_create', {'unverified_creation': True, 'exploration_priority': 4}),
        ('valid_create', {**qualifying_flags, 'route_actions': 5}),
        limit=4,
    )
    assert set(choices) == {'main', 'valid_create'}


def test_observed_shortlist_backfills_healthy_discovery_candidates_with_remaining_slots():
    choices = phase7_shortlist(
        ('observed', {'coverage_score': 1.0}),
        ('ordinary', {}),
        ('hub', {'structural_hub': True, 'exploration_priority': 1}),
        ('unreached', {'unreached_navigation': True}),
        ('new', {'first_entry': True}),
        ('risky', {'first_entry': True, 'external_risk': True}),
        ('scroll', {'first_entry': True, 'scroll_only': True}),
        ('verified', {'first_entry': True, 'goal_verified': True}),
        ('stale', {'unreached_navigation': True, 'stale_ephemeral_anchor': True}),
        limit=4,
    )
    assert choices == ('observed', 'new', 'unreached', 'hub')


@pytest.mark.parametrize(('signature', 'backfilled'), [
    (('hash', 'android.widget.Button', 'Tools', None), True),
    (('opaque-anchor',), False),
])
def test_navigation_backfill_distinguishes_native_evidence_from_legacy_hints(signature, backfilled):
    anchor = WidgetSnapshot('tools', 'button', 'Tools', 'app:id/tools')
    candidate = GoalCandidate(
        'run', 'tools', 'tools-page', 'navigate to Tools', 'observation', '2',
        (anchor,), anchor.widget_id, ('app/.Main', anchor.resource_id, signature),
    )
    observed = GoalCandidate('run', 'main', 'page', 'open details', 'observation', '1')
    local = replace(observed, candidate_id='local')
    base = {'coverage_score': 0, 'exploration_priority': 4, 'navigation_no_transition_origins': 0,
            'goal_verified': False, 'recent_route_failure': False}
    summaries = {
        'main': {**base, 'first_entry': False, 'coverage_score': 1.0,
                 'source_rank': 0, 'route_actions': 4},
        'local': {**base, 'first_entry': False, 'current_page': True, 'anchor_history': 'untried',
                  'source_rank': 1, 'route_actions': 0},
        'tools': {**base, 'first_entry': True, 'source_rank': 2, 'route_actions': 5},
    }

    chosen = guidance_evidence.guidance_shortlist((observed, local, candidate), summaries)

    assert {goal.candidate_id for goal, _ in chosen} == (
        {'main', 'local', 'tools'} if backfilled else {'main', 'local'})


def test_shortlist_two_sibling_limit_yields_to_another_short_route():
    sibling = {'cluster': 'shared', 'anchor': {'resource_id': 'app:id/item'},
               'route_actions': 1, 'exploration_priority': 3, 'coverage_score': 2.0}
    choices = phase7_shortlist(
        ('remote', {'route_actions': 6, 'coverage_score': 3.0}),
        ('sibling_1', sibling), ('sibling_2', sibling), ('sibling_3', sibling),
        ('alternate', {'exploration_priority': 4}),
        limit=3,
    )
    assert choices == ('sibling_1', 'sibling_2', 'alternate')


def runtime_page(runtime, state):
    return snapshot_from_device(runtime.run_id, runtime.version, state)


def test_frontier_deprioritizes_promo_without_treating_it_as_external_risk(case):
    runtime = case.runtime
    native = screen('hub', view('aaa_promo_action', 'Tools'), view('zzz_details', 'Details'))
    actions = subtree_frontier.discover_frontier_actions(
        native, runtime_page(runtime, native), case.case.utg, frozenset())

    details, promo = actions
    assert [details.label, promo.label] == ['Details', 'Tools']
    assert promo.low_value_promo and not promo.external_risk
    assert not details.low_value_promo


@pytest.mark.parametrize('status', ['FAIL', 'UNKNOWN'])
@pytest.mark.parametrize('mode', ['retry', 'chain'])
def test_failed_primary_aliases_are_excluded_only_in_this_window(case, monkeypatch, status, mode):
    case.select(monkeypatch, first_entry=True)
    runtime, utg = case.runtime, case.case.utg
    failed = runtime.candidate
    runtime.finish(status, 'Unverified result')
    alias = replace(case.candidate, candidate_id='alias', function='switch to Schedule tab')
    duplicate_origin = replace(case.candidate, candidate_id='same-origin', navigation_identity=None)
    pool = CandidatePool((), (alias, duplicate_origin), (
        GuidanceSource(alias.candidate_id, case.origin, case.origin.views[0]['widget']),
    ))
    monkeypatch.setattr(android_runtime, 'read_candidate_pool', lambda *_: pool)
    runtime._guidance_retry_used = True
    runtime._guidance_retry_reason = 'selection_failed'
    runtime._guidance_budget = Budget(events_left=9, model_calls_left=3)
    runtime._window_live_fallback_used = True
    before = len(case.backend.requests)

    assert runtime.select(utg, current_state=case.origin, **{mode: True}) is None

    assert len(case.backend.requests) == before
    assert runtime._window_failed_candidates == {
        guidance_evidence.verification_key(failed), candidate_origin(failed),
    }
    case.backend.responses['goal_selection'] = {'candidate_id': 'alias'}
    assert runtime.select(utg, current_state=case.origin).candidate_id == 'alias'
    assert runtime._window_failed_candidates == frozenset()


@pytest.mark.parametrize(('status', 'attempted', 'live'), [
    ('UNKNOWN', False, False), ('FAIL', True, True), ('BLOCKED', True, False),
])
def test_non_attempted_or_non_primary_failure_does_not_exclude_candidate(case, monkeypatch, status, attempted, live):
    case.select(monkeypatch, first_entry=True)
    runtime = case.runtime
    if live:
        runtime._live_frontier_action = object()
    runtime.finish(status, 'Interrupted', mark_attempted=attempted)
    assert not getattr(runtime, '_window_failed_candidates', frozenset())


@pytest.mark.parametrize(('activity', 'expected_depth'), [
    ('app/.Main', 0), ('app/.Middle', 1), ('app/.Inner', 2),
])
def test_changed_backtrack_reanchors_matching_activity_across_stack(case, monkeypatch, activity, expected_depth):
    root = screen('root', view('branch', 'Branch'), view('root_spare', 'Root spare'), activity='app/.Main')
    middle = screen('middle', view('detail', 'Detail'), view('middle_spare', 'Middle spare'),
                    activity='app/.Middle', index=3)
    inner = screen('inner', view('row', 'Row'), view('z_inner_spare', 'Inner spare'),
                   activity='app/.Inner', index=4)
    leaf = screen('leaf', activity='app/.Inner', index=5)
    spare = ('root_spare', 'middle_spare', 'z_inner_spare')[expected_depth]
    after_back = screen('back-tick', view(spare, 'Spare'), activity=activity, index=6)
    runtime = open_hub(case, monkeypatch, root)
    fire(case, root, middle, 'branch')
    fire(case, middle, inner, 'detail')
    fire(case, inner, leaf, 'row')
    assert len(runtime._frontier_session.frames) == 3

    fire(case, leaf, after_back, 'BACK')

    assert runtime._frontier_session is not None
    frames = runtime._frontier_session.frames
    assert len(frames) == expected_depth + 1
    assert frames[-1].hub_state_id == 'back-tick'
    assert frames[-1].hub_structure == after_back.structure_str
    assert runtime.prepare(after_back).view is after_back.views[0]


@pytest.mark.parametrize(('target', 'same_structure'), [
    ('absent', False), ('unresourced', False), ('retained', True),
])
def test_prepare_recovers_from_same_activity_tick(case, monkeypatch, target, same_structure):
    entry = view('entry', 'Entry')
    if target == 'unresourced':
        entry = dict(view('unused', 'Tools'), resource_id=None)
    sibling = view('sibling', 'Sibling')
    hub = screen('hub', entry, sibling)
    runtime = open_hub(case, monkeypatch, hub)
    session = runtime._frontier_session
    active = session.active_action
    if target == 'unresourced':
        assert not active.resource_id
    if target == 'retained':
        fresh = screen('tick', dict(entry), family=hub.structure_str)
        runtime._frontier_session = replace(session, frames=[replace(session.frames[0], queue=())])
    else:
        fresh = screen('tick', dict(sibling), family=hub.structure_str if same_structure else 'changed')

    event = runtime.prepare(fresh)

    assert event is not None and event.view is fresh.views[0]
    assert runtime._frontier_session.dynamic_rescans == 1
    assert runtime._frontier_session.frames[-1].hub_state_id == 'tick'
    assert runtime._frontier_session.frames[-1].hub_structure == fresh.structure_str
    assert (active.family_action in runtime._attempted_follow_ups) is (target != 'retained')
    assert case.records('follow_up_finished')[-1]['status'] == 'BLOCKED'


@pytest.mark.parametrize('recovery_block', ['no_queue_or_structure', 'different_activity', 'rescan_cap'])
def test_prepare_tick_rescan_fails_closed(case, monkeypatch, recovery_block):
    hub = screen('hub', view('entry', 'Entry'), view('sibling', 'Sibling'))
    runtime = open_hub(case, monkeypatch, hub)
    session = runtime._frontier_session
    if recovery_block == 'no_queue_or_structure':
        runtime._frontier_session = replace(session, frames=[replace(session.frames[0], queue=())])
    elif recovery_block == 'rescan_cap' and hasattr(session, 'dynamic_rescans'):
        runtime._frontier_session = replace(session, dynamic_rescans=3)
    activity = 'app/.Other' if recovery_block == 'different_activity' else 'app/.Main'
    fresh = screen('tick', view('sibling', 'Sibling'), activity=activity)
    assert runtime.prepare(fresh) is None
    assert runtime._frontier_session is None


@pytest.mark.parametrize('capped', [False, True])
def test_undispatched_tick_queues_rescan_for_the_next_prepare(case, monkeypatch, capped):
    hub = screen('hub', view('entry', 'Entry'), view('sibling', 'Sibling'))
    runtime = open_hub(case, monkeypatch, hub)
    session = runtime._frontier_session
    if capped and hasattr(session, 'dynamic_rescans'):
        runtime._frontier_session = replace(session, dynamic_rescans=3)
    event = runtime.prepare(hub)
    updated = screen('tick', view('sibling', 'Sibling'), family=hub.structure_str)
    assert not runtime.preflight(event, updated)

    case.report(event, updated, updated, 'undispatched-tick', dispatched=False)

    assert case.records('follow_up_finished')[-1]['status'] == 'BLOCKED'
    assert not runtime.uncertain_write
    if capped:
        assert runtime._frontier_session is None
        assert runtime.prepare(updated) is None
        return
    assert runtime._frontier_session is not None and runtime._frontier_session.pending_rescan
    assert runtime._frontier_session.dynamic_rescans == 1
    assert session.active_action.family_action in runtime._attempted_follow_ups
    assert runtime.state.goal_id.endswith(':rescan')
    assert runtime.prepare(updated).view is updated.views[0]
    assert not runtime._frontier_session.pending_rescan


@pytest.mark.parametrize('change', ['feed', 'activity', 'bounds', 'selected', 'duplicate', 'overlay', 'missing'])
def test_navigation_preflight_refreshes_only_identical_live_tab(case, monkeypatch, change):
    event = case.select(monkeypatch, first_entry=True)
    runtime = case.runtime
    before = runtime.before
    target = view('schedule', 'Schedule', selected=change == 'selected')
    if change == 'bounds':
        target['bounds'] = [[5, 5], [55, 55]]
    views = [target, view('feed_item', 'Loaded')]
    if change == 'duplicate':
        views.append(view('schedule', 'Schedule'))
    if change == 'overlay':
        views.append(view('search_field', '', editable=True, **{'class': 'android.widget.EditText'}))
    if change == 'missing':
        views.remove(target)
    activity = 'app/.Other' if change == 'activity' else 'app/.Main'
    fresh = screen('loaded-feed', *views, activity=activity, index=1)

    assert runtime.preflight(event, fresh) is (change == 'feed')

    if change == 'feed':
        assert runtime.before == runtime_page(runtime, fresh)
        assert runtime.before.state_version == before.state_version
        row, = case.records('navigation_preflight_refreshed')
        assert row['action_id'] == runtime.pending[1].action_id
        assert (row['previous_page'], row['observed_page']) == (case.origin.state_str, fresh.state_str)
        case.report(event, fresh, case.destination('opened'), 'after-refresh')
        assert case.records('goal_finished')[-1]['status'] == 'PASS'
        assert runtime._before_activity is None
    else:
        assert runtime.before is before
        assert not case.records('navigation_preflight_refreshed')


@pytest.mark.parametrize(('cost', 'events', 'fresh_work', 'target', 'expected'), [
    (10, 12, False, 'Tools', True),
    (11, 12, False, 'Tools', False),
    (10, 11, False, 'Tools', False),
    (10, 12, True, 'Tools', False),
    (10, 12, False, 'Share', False),
    (10, 12, False, 'Info', False),
])
def test_window_chain_relaxes_radius_only_for_healthy_high_value_routes(
        case, monkeypatch, cost, events, fresh_work, target, expected):
    case.select(monkeypatch, first_entry=True)
    runtime, utg = case.runtime, case.case.utg
    runtime.finish('BLOCKED', 'First goal ended')
    runtime._guidance_budget = Budget(events_left=events, model_calls_left=2)
    remote = screen('remote', view('module', target), index=4)
    function = f'navigate to {target}' if target != 'Info' else 'Open details'
    candidate = case.case.candidate(remote, 'remote', function, cluster='4')
    chain_pool(case, monkeypatch, (candidate,), route_costs={4: cost})
    source = GuidanceSource(candidate.candidate_id, remote, remote.views[0]['widget'])
    monkeypatch.setattr(android_runtime, 'read_candidate_pool',
                        lambda *_: CandidatePool((), (candidate,), (source,)))
    monkeypatch.setattr(android_runtime, 'read_guidance_evidence', lambda *_: {
        candidate.candidate_id: guidance_evidence.GuidanceEvidence('untried'),
    })
    monkeypatch.setattr(runtime, '_destination_has_fresh_work', lambda *_: fresh_work)
    case.backend.responses['goal_selection'] = {'candidate_id': candidate.candidate_id}
    current = screen('origin', index=3)

    selected = runtime.select(utg, current_state=current, chain=True)

    assert bool(selected) is expected
    if expected:
        assert selected.candidate_id == candidate.candidate_id
        summary, = case.backend.requests[-1].payload['candidates']
        assert summary['route_actions'] == 10
        assert summary['structural_hub']


def test_window_chain_allows_only_two_live_fallbacks_on_distinct_pages(case, monkeypatch):
    case.select(monkeypatch, first_entry=True)
    runtime = case.runtime
    runtime.finish('BLOCKED', 'First goal ended')
    runtime._guidance_budget = Budget(events_left=10, model_calls_left=2)
    monkeypatch.setattr(android_runtime, 'read_candidate_pool', lambda *_: CandidatePool((), ()))
    first = screen('first', view('detail', 'Details'), index=2)
    second = screen('second', view('detail', 'Details'), index=2)
    third = screen('third', view('detail', 'Details'), index=3)

    def select(native):
        return runtime.select(case.case.utg, current_state=native, chain=True)

    assert select(first) is not None
    runtime.finish('BLOCKED', 'First live action ended')
    assert select(first) is None
    assert select(second) is not None
    runtime.finish('BLOCKED', 'Second live action ended')
    assert select(third) is None
    assert runtime._window_live_fallback_used
    assert runtime._window_live_fallback_states == {'first', 'second'}


@pytest.mark.parametrize(('entity', 'already_verified', 'unlocks'), [
    ('category', False, True), ('category', True, False), ('reminder', False, False),
])
def test_verified_container_reopens_hubs_and_only_forgets_launcher_clicks(
        case, monkeypatch, entity, already_verified, unlocks):
    case.select(monkeypatch, first_entry=True)
    runtime = case.runtime
    runtime.state = runtime.state._updated(status=GoalStatus.PASS)
    runtime.candidate = replace(runtime.candidate, function=f'create a {entity}')
    runtime.creation_progress = SimpleNamespace()
    if already_verified:
        runtime._verified_entities.add(entity)
    runtime._frontier_exhausted_hubs.add('1')
    runtime._frontier_hub_visits['1'] = 3
    hub = screen('hub', view('fab_launch', 'Create'), view('new_item', 'New'),
                 view('pref_settings', 'Settings'))
    identities = {action.resource_id: action.family_action for action in
                  subtree_frontier.discover_frontier_actions(
                      hub, runtime_page(runtime, hub), case.case.utg, frozenset())}
    runtime._attempted_follow_ups = frozenset(identities.values())

    runtime.finish('PASS', 'Verified result')

    assert entity in runtime._verified_entities
    assert bool(runtime._frontier_exhausted_hubs) is not unlocks
    assert bool(runtime._frontier_hub_visits) is not unlocks
    assert runtime._attempted_follow_ups == (
        {identities['app:id/pref_settings']} if unlocks else set(identities.values()))
    assert [row['entity'] for row in case.records('container_entity_unlocked_hubs')] == (
        [entity] if unlocks else [])
