"""Ground candidate usefulness in native transitions and structure-stable actions."""
from types import SimpleNamespace
from dataclasses import replace
from pathlib import Path
import sys

import networkx as nx
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / 'LLMDroid-Droidbot' / 'droidbot'))
from maestro.goal_selection import GoalCandidate
from maestro.android_bridge import GuidanceSource, snapshot_from_device
from maestro.guidance_evidence import read_guidance_evidence
from maestro.schemas import ActionKind, WidgetSnapshot


def event(name, kind='CLICK'):
    view = {'resource_id': f'app:id/{name}', 'class': 'android.widget.Button', 'visible': True,
            'enabled': True, 'clickable': kind == 'CLICK', 'editable': kind == 'INPUT',
            'long_clickable': kind == 'LONG_CLICK', 'view_str': name, 'bounds': ((0, 0), (50, 50))}
    return SimpleNamespace(view=view, get_action_type=lambda: SimpleNamespace(name=kind),
                           get_event_str=lambda state: f'{state.state_str}:{name}:{kind}')


def state(key, family, events, app='app'):
    return SimpleNamespace(state_str=key, structure_str=family, foreground_activity=f'{app}/.Main',
                           views=tuple({id(e.view): e.view for e in events}.values()),
                           get_possible_input=lambda: tuple(events),
                           find_events_by_widget=lambda _: tuple(events))


def candidate():
    target = WidgetSnapshot('anchor', 'button', 'Log', 'app:id/log',
                            supported_actions=(ActionKind.CLICK, ActionKind.LONG_PRESS))
    return GoalCandidate('run', 'c1', '1', 'navigate to Log', 'states/state_1.json', '1',
                         (target,), target.widget_id)


def test_stagnant_clusters_uses_recent_valid_target_app_sources_only():
    from maestro.guidance_evidence import stagnant_clusters

    def source(cluster, package='app'):
        return SimpleNamespace(foreground_activity=f'{package}/.Main',
                               get_cluster=lambda: SimpleNamespace(get_id=lambda: cluster))
    home, outside, foreign = source(3), source(4), source(5, 'other')
    utg = SimpleNamespace(app=SimpleNamespace(get_package_name=lambda: 'app'),
                          transitions=[(outside, None, None)] * 50 + [(home, None, None)] * 12
                          + [(outside, None, None)] * 4 + [(foreign, None, None)] * 30)
    assert stagnant_clusters(utg, window=46) == frozenset({'3'})
    assert stagnant_clusters(utg, window=40, min_transitions=11) == frozenset()
    assert stagnant_clusters(SimpleNamespace(app=utg.app, transitions=utg.transitions[-41:]),
                             window=41, dominance=0.8) == frozenset()


def test_stagnation_skips_states_without_readable_cluster_or_activity():
    from maestro.guidance_evidence import stagnant_clusters

    valid = SimpleNamespace(foreground_activity='app/.Main',
                            get_cluster=lambda: SimpleNamespace(get_id=lambda: 7))
    invalid = (SimpleNamespace(), SimpleNamespace(foreground_activity='app/.Main', get_cluster=lambda: None))
    utg = SimpleNamespace(app=SimpleNamespace(package_name='app'),
                          transitions=[(s, None, None) for s in invalid] + [(valid, None, None)] * 12)
    assert stagnant_clusters(utg) == frozenset({'7'})


@pytest.mark.parametrize('function,resource,expected', [
    ('cancel operation', 'app:id/anything', True), ('关闭', None, True),
    ('Open records', 'app:id/button_default_negative', True),
    ('any action', 'app:id/negative_button', True), ('filter closed items', 'app:id/search', False),
    ('open dismiss settings', 'app:id/settings', False), ('ignorelist open', None, False),
])
def test_dismiss_action_requires_standalone_prefix_or_negative_resource(function, resource, expected):
    from maestro.guidance_evidence import dismiss_action
    assert dismiss_action(function, resource) is expected


def test_shortlist_prioritizes_escape_and_different_anchors_but_keeps_fallbacks():
    from maestro.guidance_evidence import guidance_shortlist

    base = candidate()
    local = replace(base, candidate_id='local', function='edit item', target_cluster_id='1')
    same_anchor = replace(local, candidate_id='same', function='open row')
    escape = replace(base, candidate_id='escape', function='navigate to other', target_cluster_id='1')
    close = replace(base, candidate_id='close', function='cancel', target_cluster_id='2')
    def summary(resource, stagnant=False, dismiss=False):
        return {'first_entry': False, 'coverage_score': 0, 'exploration_priority': 1,
                'navigation_no_transition_origins': 0, 'in_stagnant_cluster': stagnant,
                'dismiss_action': dismiss, 'unreached_navigation': False,
                'anchor': {'resource_id': resource}}
    data = {'local': summary('app:id/list', True), 'same': summary('app:id/list', True),
            'escape': summary('app:id/exit', True), 'close': summary('app:id/negative', False, True)}
    selected = guidance_shortlist((local, same_anchor, close, escape), data, limit=3)
    assert selected[0][0] == escape
    assert [c.candidate_id for c, _ in selected] == ['escape', 'close', 'local']
    assert len(guidance_shortlist((close,), data)) == 1
    diverse = replace(local, candidate_id='diverse', function='edit other')
    data['diverse'] = summary('app:id/other')
    data['local']['in_stagnant_cluster'] = False
    data['same']['in_stagnant_cluster'] = False
    assert [c.candidate_id for c, _ in guidance_shortlist((local, same_anchor, diverse), data, limit=2)] == ['local', 'diverse']


def test_shortlist_preserves_one_best_unreached_navigation_but_not_exhausted_one():
    from maestro.guidance_evidence import guidance_shortlist

    base = candidate()
    local = replace(base, candidate_id='local', function='edit item')
    nav = replace(base, candidate_id='nav', navigation_identity=('app/.Main','app:id/nav', ('view',)))
    slower = replace(nav, candidate_id='slow', target_cluster_id='2')
    exhausted = replace(nav, candidate_id='exhausted', target_cluster_id='3')
    def summary(priority, route, unreached):
        return {'first_entry': False, 'coverage_score': 0, 'exploration_priority': priority,
                'navigation_no_transition_origins': 0, 'route_actions': route, 'source_rank': route,
                'unreached_navigation': unreached, 'anchor': {'resource_id': 'app:id/nav'}}
    data={'local': summary(1, 1, False), 'nav': summary(3, 2, True),
          'slow': summary(3, 3, True), 'exhausted': summary(4, 1, False)}
    assert [c.candidate_id for c, _ in guidance_shortlist((local, exhausted, slower, nav), data, limit=2)] == ['local', 'nav']
    assert [c.candidate_id for c, _ in guidance_shortlist((local, nav), data, limit=1)] == ['local']


def test_reserved_escape_ranks_before_observed_stagnant_local():
    from maestro.guidance_evidence import guidance_shortlist

    local = replace(candidate(), candidate_id='local', function='edit item', target_cluster_id='1')
    escape = replace(candidate(), candidate_id='escape', function='navigate to region', target_cluster_id='2',
                     navigation_identity=('app/.Main', 'app:id/region', ('view',)))
    base = {'first_entry': False, 'exploration_priority': 1, 'navigation_no_transition_origins': 0,
            'goal_verified': False, 'recent_route_failure': False, 'route_actions': 1, 'source_rank': 1}
    data = {'local': {**base, 'coverage_score': 1, 'in_stagnant_cluster': True},
            'escape': {**base, 'coverage_score': 0, 'in_stagnant_cluster': False}}
    assert [c.candidate_id for c, _ in guidance_shortlist((local, escape), data, limit=2)] == ['escape', 'local']


def test_trusted_navigation_alias_identity_requires_a_unique_real_source_control():
    from maestro.guidance_evidence import attach_navigation_identities, verification_key

    click = event('log')
    click.view['widget'] = object()
    source = state('first page', 'source structure', [click])
    bound = candidate()
    source_rows = (GuidanceSource(bound.candidate_id, source, click.view['widget']),)
    # Native source can be mapped to the exact recorded snapshot control.
    source_widget = snapshot_from_device('run', 0, source).widgets[0]
    bound = replace(bound, widgets=(source_widget,), target_widget_id=source_widget.widget_id)
    (trusted,) = attach_navigation_identities((bound,), source_rows)
    assert trusted.navigation_identity is not None
    alias = replace(trusted, candidate_id='c2', state_id='2', function="navigate to 'Log' tab")
    assert verification_key(trusted) == verification_key(alias)
    assert verification_key(trusted) != verification_key(replace(alias, function='navigate to Control'))

    source.views = (*source.views, dict(source.views[0]))
    (ambiguous,) = attach_navigation_identities((bound,), source_rows)
    assert ambiguous.navigation_identity is None


def test_verified_navigation_cannot_regain_priority_from_native_action_count():
    from maestro.guidance_evidence import GuidanceEvidence

    repeated = GuidanceEvidence('observed_transition', 37)
    assert repeated.priority(verified=True) == 5


def test_destination_evidence_is_exact_and_content_variants_are_not_novel():
    from maestro.android_bridge import GuidanceSource
    from maestro.guidance_evidence import GuidanceEvidence, read_guidance_evidence

    click, long_click = event('log'), event('log', 'LONG_CLICK')
    source = state('home', 'home structure', [click, long_click])
    edit, hold = event('edit'), event('edit', 'LONG_CLICK')
    edit.view['long_clickable'] = True
    hold.view = edit.view
    keyboard = event('ime_action')
    keyboard.view.update(resource_id='keyboard:id/key', package='keyboard')
    generated_touch = event('caption')
    generated_touch.view['clickable'] = False
    reached = state('date 20', 'picker', [edit, edit, hold, keyboard, generated_touch])
    prior = state('date 19', 'picker', [edit])
    other = state('nonmatching', 'other', [event('settings'), event('sort')])
    foreign = state('outside', 'foreign', [event('unknown')], app='other')
    graph = nx.DiGraph()
    for item in (source, reached, prior, other, foreign):
        graph.add_node(item.state_str, state=item)
    graph.add_edge('home', 'date 20', events={click.get_event_str(source): {'event': click}})
    graph.add_edge('home', 'nonmatching', events={long_click.get_event_str(source): {'event': long_click}})
    graph.add_edge('home', 'outside', events={click.get_event_str(source): {'event': click}})
    utg = SimpleNamespace(G=graph, transitions=[(prior, edit, prior)],
                          is_event_explored=lambda *_: False)
    evidence = read_guidance_evidence(utg, (candidate(),), (GuidanceSource('c1', source, object()),))
    assert evidence['c1'] == GuidanceEvidence('observed_transition', 1)


def test_attempted_click_without_valid_transition_is_not_verified_or_untried():
    from maestro.android_bridge import GuidanceSource
    from maestro.guidance_evidence import GuidanceEvidence, read_guidance_evidence

    click, hold = event('log'), event('log', 'LONG_CLICK')
    original = state('home', 'home structure', [click, hold])
    graph = nx.DiGraph()
    graph.add_node('home', state=original)
    source = GuidanceSource('c1', original, object())
    utg = SimpleNamespace(G=graph, transitions=[],
                          is_event_explored=lambda action, _: action is click)
    evidence = read_guidance_evidence(utg, (candidate(),), (source,))
    assert evidence['c1'] == GuidanceEvidence('attempted')


@pytest.mark.parametrize('flag', ('selected', 'checked'))
def test_unidentified_selected_tab_without_a_transition_is_historical_noop(flag):
    click = event('tags')
    original = object()
    click.view.update(resource_id=None, widget=original, text='Tags', **{flag: True})
    source = state('selected tags', 'tabs', [click])
    utg = observed_history(source, [])
    bound = replace(candidate(), function="switch to 'Tags' tab")

    evidence = read_guidance_evidence(utg, (bound,), (GuidanceSource('c1', source, original),))['c1']

    assert evidence.historical_navigation_noop is True


@pytest.mark.parametrize('variant', ('wrong_widget', 'long_press', 'neither_selected_nor_checked'))
def test_selected_tab_noop_requires_click_exact_original_and_selected_state(monkeypatch, variant):
    from maestro import guidance_evidence

    click = event('tags', 'LONG_CLICK' if variant == 'long_press' else 'CLICK')
    original = object()
    click.view.update(resource_id=None, widget=object() if variant == 'wrong_widget' else original,
                      selected=variant != 'neither_selected_nor_checked', checked=False)
    source = state('selected tags', 'tabs', [click])
    utg = observed_history(source, [])
    bound = replace(candidate(), function="switch to 'Tags' tab")
    monkeypatch.setattr(guidance_evidence, '_anchor_events', lambda *_: (click,))

    evidence = read_guidance_evidence(utg, (bound,), (GuidanceSource('c1', source, original),))['c1']

    assert evidence.historical_navigation_noop is False


def test_unidentified_selected_tab_with_an_observed_transition_is_not_a_noop():
    click = event('tags')
    original = object()
    click.view.update(resource_id=None, widget=original, text='Tags', selected=True)
    source = state('selected tags', 'tabs', [click])
    destination = state('changed page', 'detail', [event('detail')])
    utg = observed_history(source, [(source, click, destination)])
    bound = replace(candidate(), function="switch to 'Tags' tab")

    evidence = read_guidance_evidence(utg, (bound,), (GuidanceSource('c1', source, original),))['c1']

    assert evidence.anchor_history == 'observed_transition'
    assert evidence.historical_navigation_noop is False


@pytest.mark.parametrize('live_on_target', (False, True))
def test_unidentified_historical_selected_tab_is_filtered_except_on_its_live_unselected_page(
        monkeypatch, live_on_target):
    from . import test_android_arrival_runtime as fixture
    from maestro.android_bridge import CandidatePool, GuidanceFunction

    case = fixture.AndroidArrivalRuntimeTests()
    case.setUp()
    try:
        click = event('tags')
        original = object()
        click.view.update(resource_id=None, widget=original, text='Tags', selected=True)
        source = state('selected tags', 'tabs', [click])
        source.get_id = lambda: 1
        bound = case.candidate(source, 'c1', "switch to 'Tags' tab")
        original_source = GuidanceSource('c1', source, original)
        pool = CandidatePool((GuidanceFunction('c1', '1', bound.function),), (bound,), (original_source,))
        case.utg.maestro_route_costs = lambda: {1: 2}
        case.utg.transitions = []
        case.utg.G = nx.DiGraph()
        case.utg.G.add_node(source.state_str, state=source)
        case.utg.is_event_explored = lambda *_: False
        live_view = dict(click.view, selected=False)
        live = fixture.page(live_view, fingerprint='live' if live_on_target else 'elsewhere',
                            index=1 if live_on_target else 2)
        case.backend.responses['goal_selection'] = {'candidate_id': 'c1'}
        monkeypatch.setattr('maestro.android_runtime.read_candidate_pool', lambda *_: pool)

        selected = case.runtime.select(case.utg, current_state=live)

        if live_on_target:
            assert selected is not None and selected.candidate_id == 'c1'
            assert case.backend.requests[0].payload['candidates'][0]['current_page'] is True
        else:
            assert selected is None
            assert case.backend.requests == []
            trigger = next(row for row in case.trace() if row['event'] == 'low_growth')
            assert trigger['route_rejections'] == [
                {'candidate_id': 'c1', 'reason': 'historical_anchor_already_selected'}]
    finally:
        case.doCleanups()


def test_text_attempts_are_matched_by_exact_control_even_when_the_value_varies():
    from maestro.android_bridge import GuidanceSource
    from maestro.guidance_evidence import GuidanceEvidence, read_guidance_evidence

    template = event('title', 'INPUT')
    actual = event('title', 'INPUT')
    actual.get_event_str = lambda _: 'typed a specific title'
    source = state('edit', 'editor', [template])
    target = WidgetSnapshot('field', 'input', '', 'app:id/title', supported_actions=(ActionKind.TEXT,))
    bound = GoalCandidate('run', 'c1', '1', 'Enter title', 'state.json', '1', (target,), 'field')
    graph = nx.DiGraph()
    graph.add_node(source.state_str, state=source)
    utg = SimpleNamespace(G=graph, transitions=[(source, actual, source)],
                          is_event_explored=lambda *_: False)
    result = read_guidance_evidence(utg, (bound,), (GuidanceSource('c1', source, object()),))
    assert result['c1'] == GuidanceEvidence('attempted')


def observed_history(source, transitions, *, removed=()):
    graph = nx.DiGraph()
    graph.add_node(source.state_str, state=source)
    for before, action, after in transitions:
        graph.add_node(before.state_str, state=before)
        graph.add_node(after.state_str, state=after)
        if before.state_str != after.state_str and after.state_str not in removed:
            graph.add_edge(before.state_str, after.state_str,
                           events={action.get_event_str(before): {'event': action}})
    return SimpleNamespace(G=graph, transitions=transitions, is_event_explored=lambda *_: False)


def test_navigation_recovers_a_valid_destination_from_an_equivalent_control():
    source = state('different content', 'different structure', [event('log')])
    observed = event('log')
    observed.view['bounds'] = ((51, 0), (101, 50))
    old = state('previous', 'previous structure', [observed])
    destination = state('log page', 'log structure', [event('create note')])
    utg = observed_history(source, [(old, observed, destination)])

    evidence = read_guidance_evidence(utg, (candidate(),), (GuidanceSource('c1', source, object()),))['c1']

    assert evidence.anchor_history == 'observed_transition'
    assert evidence.cross_state_history is True
    assert evidence.untried_destination_actions == 1
    assert evidence.priority(verified=False) == 0


@pytest.mark.parametrize('variant', ('no_change', 'removed_edge', 'conflicting_destinations', 'external_destination'))
def test_navigation_without_a_reliable_historical_destination_has_unknown_novelty(variant):
    source = state('current', 'current structure', [event('log')])
    observed = event('log')
    old = state('older', 'old structure', [observed])
    destination = state('log', 'log structure', [event('create note')],
                        app='other' if variant == 'external_destination' else 'app')
    transitions = [(old, observed, old if variant == 'no_change' else destination)]
    if variant == 'conflicting_destinations':
        transitions.append((old, observed, state('different destination', 'different structure', [event('save')])))
    removed = (destination.state_str,) if variant == 'removed_edge' else ()
    utg = observed_history(source, transitions, removed=removed)

    evidence = read_guidance_evidence(utg, (candidate(),), (GuidanceSource('c1', source, object()),))['c1']

    assert evidence.anchor_history == 'attempted'
    assert evidence.cross_state_history is True
    assert evidence.untried_destination_actions is None
    successful = int(variant == 'conflicting_destinations')
    assert evidence.navigation_success_origins == successful
    assert evidence.navigation_no_transition_origins == 1 - successful


@pytest.mark.parametrize('variant', ('gesture', 'other_activity', 'other_signature', 'different_label',
                                    'duplicate_current', 'duplicate_historical', 'non_navigation'))
def test_cross_state_navigation_requires_unique_equivalent_controls(variant):
    current = event('log')
    observed = event('log', 'LONG_CLICK' if variant == 'gesture' else 'CLICK')
    if variant == 'other_signature':
        observed.view['view_str'] = 'different container'
    if variant == 'different_label':
        observed.view['content_description'] = 'Delete'
    source = state('current', 'same structure', [current, event('log')] if variant == 'duplicate_current' else [current])
    old = state('earlier', 'same structure', [observed, event('log')] if variant == 'duplicate_historical' else [observed])
    if variant == 'other_activity':
        old.foreground_activity = 'app/.Editor'
    destination = state('history', 'history structure', [event('edit')])
    utg = observed_history(source, [(old, observed, destination)])
    bound = replace(candidate(), function='Submit records') if variant == 'non_navigation' else candidate()

    evidence = read_guidance_evidence(utg, (bound,), (GuidanceSource('c1', source, object()),))['c1']

    assert evidence.anchor_history == 'untried'
    assert evidence.cross_state_history is False
    assert evidence.untried_destination_actions is None


def test_exact_destination_precedes_history_and_zero_requires_an_observed_page():
    current, observed = event('log'), event('log')
    source = state('current', 'current structure', [current])
    old = state('previous', 'previous structure', [observed])
    exact_destination = state('exact', 'exact structure', [])
    old_destination = state('historical', 'historical structure', [event('new')])
    utg = observed_history(source, [(source, current, exact_destination), (old, observed, old_destination)])

    evidence = read_guidance_evidence(utg, (candidate(),), (GuidanceSource('c1', source, object()),))['c1']

    assert evidence.anchor_history == 'observed_transition'
    assert evidence.cross_state_history is False
    assert evidence.untried_destination_actions == 0


def test_unreadable_destination_does_not_count_as_observed_zero(tmp_path):
    current = event('log')
    source = state('current', 'current structure', [current])
    destination = state('exact', 'exact structure', [])
    destination.screenshot_path = str(tmp_path / 'unavailable.png')
    utg = observed_history(source, [(source, current, destination)])

    evidence = read_guidance_evidence(utg, (candidate(),), (GuidanceSource('c1', source, object()),))['c1']

    assert evidence.anchor_history == 'observed_transition'
    assert evidence.untried_destination_actions is None


def test_follow_up_actions_report_named_native_controls_amid_raw_furniture():
    current = event('log')
    source = state('home', 'main', [current])
    field = event('activity_title', 'INPUT')
    field.view.update(text='previously entered value', content_description='Activity title')
    create = event('create_note')
    repeated = event('create_note')
    repeated.view.update(text='New note')
    attempted = event('edit_item')
    tab = event('schedule_button')
    tab.view.update(temp_id=3, parent=2)
    picker = event('start_year')
    picker.view.update(text='2026')
    backdrop = event('touch_outside')
    scrollbar = event('results_container')
    scrollbar.view.update(scrollable=True)
    system_button = event('allow_permission')
    system_button.view.update(resource_id='android:id/allow_permission')
    fallback = event('shown_as_clickable', 'LONG_CLICK')
    fallback.view.update(clickable=True)
    destination = state('log page', 'logs', [field, create, repeated, attempted, tab, picker,
                                           backdrop, scrollbar, system_button, fallback])
    destination.views += ({'temp_id': 2, 'resource_id': 'app:id/bottom_bar'},)
    history = state('earlier log', 'logs', [attempted])
    utg = observed_history(source, [(source, current, destination), (history, attempted, history)])

    evidence = read_guidance_evidence(utg, (candidate(),), (GuidanceSource('c1', source, object()),))['c1']
    examples = [(action.kind, action.resource_id, action.label) for action in evidence.follow_up_actions]

    assert evidence.untried_destination_actions > len(examples)
    assert examples == [(ActionKind.TEXT, 'app:id/activity_title', 'Activity title'),
                        (ActionKind.CLICK, 'app:id/create_note', 'New note')]
    assert len({action.widget_id for action in evidence.follow_up_actions}) == 2


def test_without_a_native_inventory_only_legacy_raw_count_is_available():
    current = event('log')
    source = state('home', 'main', [current])
    destination = state('log page', 'logs', [event('create_note')])
    del destination.get_possible_input
    utg = observed_history(source, [(source, current, destination)])

    evidence = read_guidance_evidence(utg, (candidate(),), (GuidanceSource('c1', source, object()),))['c1']

    assert evidence.untried_destination_actions == 1
    assert evidence.follow_up_actions == ()


def test_text_values_and_unqualified_ids_do_not_turn_into_follow_up_clicks():
    current = event('log')
    source = state('home', 'main', [current])
    title = event('title', 'INPUT')
    title.view.update(clickable=True, text='pre-existing user value')
    focus = event('title')
    focus.view = title.view
    unqualified = event('unqualified')
    unqualified.view.update(resource_id='app')
    destination = state('log page', 'logs', [title, focus, unqualified])
    before = state('another log', 'logs', [title])
    utg = observed_history(source, [(source, current, destination), (before, title, before)])

    evidence = read_guidance_evidence(utg, (candidate(),), (GuidanceSource('c1', source, object()),))['c1']

    assert evidence.untried_destination_actions == 2
    assert evidence.follow_up_actions == ()


@pytest.mark.parametrize('cross_state', (False, True))
def test_novel_follow_up_requires_consistent_destination_evidence(cross_state):
    current, previous = event('log'), event('log')
    source = state('home', 'main', [current])
    origin = state('earlier home', 'previous main', [previous]) if cross_state else source
    click = previous if cross_state else current
    left = state('left log', 'logs', [event('create_note'), event('open_editor')])
    right = state('right log', 'logs', [event('create_note'), event('delete_note')])
    def read():
        return read_guidance_evidence(
            observed_history(source, [(origin, click, left), (origin, click, right)]),
            (candidate(),), (GuidanceSource('c1', source, object()),))['c1']

    evidence = read()

    assert evidence.cross_state_history is cross_state
    assert [action.resource_id for action in evidence.follow_up_actions] == ['app:id/create_note']
    assert evidence.untried_destination_actions == 2

    right.structure_str = 'a different destination family'
    conflict = read()

    assert conflict.follow_up_actions == ()
    assert conflict.untried_destination_actions is None


def test_cross_state_follow_up_uses_valid_navigation_despite_other_origins_without_edges():
    clicks = [event('schedule_button') for _ in range(4)]
    source, prior, stalled, invalidated = (
        state(name, 'main', [click])
        for name, click in zip(('current', 'previous', 'no change', 'removed'), clicks)
    )
    schedule = state('schedule page', 'schedule', [event('plan_activity'), event('filter_button')])
    stale_destination = state('invalidated observation', 'another structure', [event('exit')])
    utg = observed_history(source, [
        (prior, clicks[1], schedule),
        (stalled, clicks[2], stalled),
        (stalled, clicks[2], stalled),
        (invalidated, clicks[3], stale_destination),
    ], removed=(stale_destination.state_str,))
    target = replace(candidate().widgets[0], text='Schedule', resource_id='app:id/schedule_button')
    bound = replace(candidate(), function='navigate to Schedule', widgets=(target,))

    evidence = read_guidance_evidence(utg, (bound,), (GuidanceSource('c1', source, object()),))['c1']

    assert evidence.anchor_history == 'observed_transition'
    assert evidence.cross_state_history is True
    assert evidence.untried_destination_actions == 2
    assert [action.resource_id for action in evidence.follow_up_actions] == [
        'app:id/filter_button', 'app:id/plan_activity']
    assert evidence.navigation_success_origins == 1
    assert evidence.navigation_no_transition_origins == 2


def test_concrete_follow_up_examples_are_bounded_and_stable():
    current = event('log')
    source = state('home', 'main', [current])
    buttons = [event(f'create_item_{index}') for index in range(12)]
    destination = state('log page', 'logs', list(reversed(buttons)))

    def read():
        return read_guidance_evidence(
            observed_history(source, [(source, current, destination)]),
            (candidate(),), (GuidanceSource('c1', source, object()),))['c1']

    first = read()
    destination = state('log page', 'logs', buttons)
    second = read()

    assert first.untried_destination_actions == second.untried_destination_actions == 12
    assert len(first.follow_up_actions) == 3
    assert first.follow_up_actions == second.follow_up_actions


def test_follow_up_excludes_dismiss_and_negative_controls():
    current = event('tag_page')
    source = state('home', 'main', [current])
    cancel = event('buttonDefaultNegative')
    cancel.view.update(text='取消', resource_id='app:id/buttonDefaultNegative')
    close_btn = event('close_panel')
    close_btn.view.update(text='Close', resource_id='app:id/close_panel')
    create = event('create_note')
    create.view.update(text='Create note')
    destination = state('tag dialog', 'dialog', [cancel, close_btn, create])
    utg = observed_history(source, [(source, current, destination)])

    evidence = read_guidance_evidence(utg, (candidate(),), (GuidanceSource('c1', source, object()),))['c1']

    assert [action.resource_id for action in evidence.follow_up_actions] == ['app:id/create_note']
    assert [(a.kind, a.label) for a in evidence.follow_up_actions] == [(ActionKind.CLICK, 'Create note')]


@pytest.mark.parametrize('name,label', [
    ('empty_view', '该时期无统计数据'),
    ('empty_view', 'No data'),
    ('placeholder_text', 'Nothing to show'),
    ('empty_state', 'Summary'),
    ('results_panel', 'Nothing to show'),
], ids=['empty-zh', 'empty-en', 'placeholder', 'resource-only', 'label-only'])
def test_destination_actions_exclude_clickable_placeholders(name, label):
    from maestro.guidance_evidence import _destination_actions

    placeholder = event(name)
    placeholder.view.update(resource_id=f'example.app:id/{name}', text=label)
    business = event('configure_statistics')
    business.view.update(resource_id='example.app:id/configure_statistics', text='Configure statistics')
    destination = state('statistics', 'statistics', [placeholder, business], app='example.app')

    _, actions = _destination_actions(destination, set())

    assert [(action.kind, action.resource_id, action.label) for action in actions.values()] == [
        (ActionKind.CLICK, 'example.app:id/configure_statistics', 'Configure statistics'),
    ]


def test_shortlist_promotes_best_unreached_navigation_first_only_when_stagnant():
    from maestro.guidance_evidence import guidance_shortlist

    base = candidate()
    local = replace(base, candidate_id='local', function='edit item', target_cluster_id='1')
    nav_route = replace(base, candidate_id='nav_route', function='navigate to Archive',
                        target_cluster_id='2', navigation_identity=('app/.Main', 'app:id/archive', ('view',)))
    nav_live = replace(base, candidate_id='nav_live', function='navigate to Misc',
                       target_cluster_id='3', navigation_identity=('app/.Main', 'app:id/misc', ('view',)))
    def summary(priority, route, current_page=False, unreached=False, stagnant_flag=False):
        return {'first_entry': False, 'coverage_score': 0, 'exploration_priority': priority,
                'navigation_no_transition_origins': 0, 'route_actions': route, 'source_rank': route,
                'current_page': current_page, 'in_stagnant_cluster': stagnant_flag,
                'unreached_navigation': unreached, 'anchor': {'resource_id': 'app:id/nav'}}
    data = {
        'local': summary(1, 1, stagnant_flag=False),
        'nav_route': summary(3, 1, current_page=False, unreached=True),
        'nav_live': summary(3, 1, current_page=True, unreached=True),
    }

    assert [c.candidate_id for c, _ in guidance_shortlist((local, nav_route, nav_live), data, limit=2)] == [
        'local', 'nav_live']
    assert [c.candidate_id for c, _ in guidance_shortlist(
        (local, nav_route, nav_live), data, limit=2, stagnant=True)] == ['nav_live', 'local']


def test_shortlist_and_comparison_deprioritize_anchor_missing_cluster_with_fallback():
    from maestro.guidance_evidence import _comparison_candidate, guidance_shortlist

    base = candidate()
    missing_local = replace(base, candidate_id='missing', function='confirm tutorial', target_cluster_id='1')
    other_local = replace(base, candidate_id='other', function='edit item', target_cluster_id='2')
    missing_nav = replace(base, candidate_id='missing_nav', function='navigate to Control',
                          target_cluster_id='1', navigation_identity=('app/.Main', 'app:id/control', ('view',)))
    def summary(anchor_missing=False, resource='app:id/btn', route=1):
        return {'first_entry': False, 'coverage_score': 0, 'exploration_priority': 1,
                'navigation_no_transition_origins': 0, 'goal_verified': False, 'recent_route_failure': False,
                'in_stagnant_cluster': False, 'dismiss_action': False, 'unreached_navigation': False,
                'anchor_missing_cluster': anchor_missing, 'route_actions': route, 'source_rank': route,
                'anchor': {'resource_id': resource}}
    data = {
        'missing': summary(anchor_missing=True, resource='app:id/tut', route=1),
        'other': summary(anchor_missing=False, resource='app:id/edit', route=3),
        'missing_nav': summary(anchor_missing=False, resource='app:id/control', route=2),
    }

    ordered = [c.candidate_id for c, _ in guidance_shortlist((missing_local, other_local, missing_nav), data, limit=3)]
    assert ordered[-1] == 'missing'
    assert [c.candidate_id for c, _ in guidance_shortlist((missing_local,), data, limit=2)] == ['missing']
    comp = _comparison_candidate([(missing_local, data['missing']), (other_local, data['other'])], ())
    assert comp is not None and comp[0].candidate_id == 'other'


def test_comparison_candidate_excludes_same_navigation_with_different_view_str():
    from maestro.guidance_evidence import _comparison_candidate

    base = candidate()
    observed_nav = replace(base, candidate_id='obs', function="navigate to 'Misc'",
                           navigation_identity=('app/.Main', 'app:id/misc_button',
                                                ('hash-a', 'android.widget.LinearLayout', None, None)))
    frag_dup = replace(base, candidate_id='dup', function="navigate to 'Misc'", state_id='130',
                       navigation_identity=('app/.Main', 'app:id/misc_button',
                                            ('hash-b', 'android.widget.LinearLayout', None, None)))
    distinct = replace(base, candidate_id='control', function="navigate to 'Control'", state_id='15',
                       navigation_identity=('app/.Main', 'app:id/control_button',
                                            ('hash-c', 'android.widget.LinearLayout', None, None)))
    def summary(score, route, first=False):
        return {'first_entry': first, 'coverage_score': score, 'exploration_priority': 1,
                'goal_verified': False, 'recent_route_failure': False,
                'anchor_missing_cluster': False, 'route_actions': route, 'source_rank': route}

    picked = _comparison_candidate(
        [(observed_nav, summary(0.4, 2)), (frag_dup, summary(0, 1, first=True)), (distinct, summary(0, 5, first=True))],
        [(observed_nav, summary(0.4, 2))],
    )
    assert picked is not None and picked[0].candidate_id == 'control'


def test_shortlist_separates_anchor_missing_state_cluster_and_scroll_only():
    from maestro.guidance_evidence import guidance_shortlist

    base = candidate()
    other_click = replace(base, candidate_id='other_click', function='open stats', target_cluster_id='2')
    same_cluster_click = replace(base, candidate_id='same_cluster_click', function='open timer', target_cluster_id='1')
    other_scroll = replace(base, candidate_id='other_scroll', function='swipe through statistics pages',
                           target_cluster_id='3')
    same_state_local = replace(base, candidate_id='same_state_local', function='tap tutorial container',
                               target_cluster_id='1')

    def summary(priority, resource, *, missing_state=False, missing_cluster=False, scroll_only=False):
        return {
            'first_entry': False, 'coverage_score': 0, 'exploration_priority': priority,
            'navigation_no_transition_origins': 0, 'goal_verified': False, 'recent_route_failure': False,
            'in_stagnant_cluster': False, 'dismiss_action': False, 'unreached_navigation': False,
            'anchor_missing_state': missing_state, 'anchor_missing_cluster': missing_cluster,
            'scroll_only': scroll_only, 'route_actions': 2, 'source_rank': 1,
            'anchor': {'resource_id': resource},
        }

    data = {
        'same_state_local': summary(1, 'app:id/tut', missing_state=True, missing_cluster=True),
        'other_scroll': summary(2, 'app:id/pager', scroll_only=True),
        'same_cluster_click': summary(1, 'app:id/timer', missing_state=False, missing_cluster=True),
        'other_click': summary(2, 'app:id/stats'),
    }
    pool = (same_state_local, other_scroll, same_cluster_click, other_click)
    assert [c.candidate_id for c, _ in guidance_shortlist(pool, data, limit=4)] == [
        'other_click', 'same_cluster_click', 'other_scroll', 'same_state_local']
    assert [c.candidate_id for c, _ in guidance_shortlist(pool, data, limit=3)] == [
        'other_click', 'same_cluster_click', 'other_scroll']


@pytest.mark.parametrize('later_ids,present,expected', [
    ([2, 3], False, True), ([2, 3], True, False), ([2], False, False),
    ([2, 3, 4, 5], True, False),
])
def test_stale_ephemeral_anchor_requires_two_later_absent_states(later_ids, present, expected):
    from maestro.guidance_evidence import stale_ephemeral_anchor
    from . import test_android_arrival_runtime as fixture

    original = fixture.page(fixture.view('overlay', 'Welcome'), index=1)
    snap = snapshot_from_device('run', 0, original)
    c = GoalCandidate('run', 'overlay', '1', 'open tutorial', 'states/state_1.json', '1',
                      snap.widgets, snap.widgets[0].widget_id)
    later = [fixture.page(*( [fixture.view('overlay', 'Welcome')] if present and n == later_ids[-1]
                             else [fixture.view('other', 'Other')] ), index=n) for n in later_ids]
    cluster = SimpleNamespace(get_id=lambda: 1, get_states=lambda: [original, *later])
    assert stale_ephemeral_anchor(c, GuidanceSource('overlay', original, None), (cluster,)) is expected


def test_shortlist_demotes_stale_and_prefers_low_visit_within_tier():
    from maestro.guidance_evidence import guidance_shortlist
    base = candidate()
    ids = ('stale', 'missing', 'high', 'low')
    pool = tuple(replace(base, candidate_id=k, function=f'open {k}', target_cluster_id=str(i))
                 for i, k in enumerate(ids))
    def summary(k):
        return {'first_entry': False, 'coverage_score': 0, 'exploration_priority': 1,
                'navigation_no_transition_origins': 0, 'in_stagnant_cluster': False,
                'dismiss_action': False, 'unreached_navigation': False, 'route_actions': 1,
                'source_rank': 1, 'anchor': {'resource_id': 'app:id/' + k},
                'anchor_missing_state': k == 'missing', 'stale_ephemeral_anchor': k == 'stale',
                'low_visit_cluster': k == 'low'}
    ordered = [c.candidate_id for c, _ in guidance_shortlist(pool, {k: summary(k) for k in ids}, limit=4)]
    assert ordered[:2] == ['low', 'high']
    assert set(ordered[2:]) == {'stale', 'missing'}


def test_dismiss_action_recognizes_back_and_onboarding_without_matching_business_actions():
    from maestro.guidance_evidence import dismiss_action

    cases = (
        ('go back', None, True),
        ('navigate back', None, True),
        ('return to previous screen', None, True),
        ('back to previous', None, True),
        ('转到上一层级', None, True),
        ('返回', None, True),
        ('skip onboarding', None, True),
        ("defer account creation / I'll think about it", None, True),
        ('continue without location permission', None, True),
        ('stay logged in / continue', None, True),
        ('Next', 'app:id/skip_button', True),
        ('Back', 'app:id/navigate_up', True),
        ('navigate to Tools', 'app:id/tab_tools', False),
        ('open backorder list', None, False),
    )
    mismatches = [(function, resource, expected) for function, resource, expected in cases
                  if dismiss_action(function, resource) is not expected]
    assert mismatches == []


def _shortlist_summary(*, route, score=0, priority=1, **flags):
    return {'first_entry': False, 'coverage_score': score, 'exploration_priority': priority,
            'navigation_no_transition_origins': 0, 'goal_verified': False, 'recent_route_failure': False,
            'current_page': route == 0, 'route_actions': route, 'source_rank': route,
            'anchor_history': 'observed_transition' if score else 'untried', **flags}


@pytest.mark.parametrize('flag', ['dismiss_action', 'route_failed_cluster'])
def test_shortlist_does_not_let_downweighted_observed_scores_hide_business_candidates(flag):
    from maestro.guidance_evidence import guidance_shortlist

    base = candidate()
    blocked = replace(base, candidate_id='blocked', function='open old panel', target_cluster_id='1')
    reports = replace(base, candidate_id='reports', function='open reports', target_cluster_id='2')
    settings = replace(base, candidate_id='settings', function='edit settings', target_cluster_id='3')
    summaries = {
        'blocked': _shortlist_summary(route=5, score=8, priority=5, **{flag: True}),
        'reports': _shortlist_summary(route=1),
        'settings': _shortlist_summary(route=2),
    }

    picked = guidance_shortlist((blocked, reports, settings), summaries, limit=2)

    assert [item.candidate_id for item, _ in picked] == ['reports', 'settings']


def test_shortlist_reserves_live_untried_business_slot_alongside_observed_routes_and_creation():
    from maestro.guidance_evidence import guidance_shortlist

    base = candidate()
    observed = (
        replace(base, candidate_id='reports', function='open reports', target_cluster_id='2'),
        replace(base, candidate_id='settings', function='edit settings', target_cluster_id='3'),
    )
    creation = replace(base, candidate_id='create', function='create category', target_cluster_id='4')
    live = replace(base, candidate_id='tools', function='navigate to Tools', target_cluster_id='1')
    summaries = {
        'reports': _shortlist_summary(route=5, score=8),
        'settings': _shortlist_summary(route=6, score=7),
        'create': _shortlist_summary(route=2, unverified_creation=True, container_creation=True),
        'tools': _shortlist_summary(route=0, in_stagnant_cluster=True),
    }

    picked = guidance_shortlist((*observed, creation, live), summaries, limit=3, stagnant=True)
    ids = {item.candidate_id for item, _ in picked}

    assert len(picked) == 3
    assert {'create', 'tools'} <= ids
    assert ids & {'reports', 'settings'}


def test_shortlist_prefers_current_page_actions_over_higher_scored_remote_actions_on_request():
    from maestro.guidance_evidence import guidance_shortlist

    base = candidate()
    remote = replace(base, candidate_id='reports', function='open reports', target_cluster_id='2')
    live = replace(base, candidate_id='tools', function='navigate to Tools', target_cluster_id='1')
    summaries = {'reports': _shortlist_summary(route=6, score=8),
                 'tools': _shortlist_summary(route=0, score=1)}

    picked = guidance_shortlist((remote, live), summaries, limit=2, prefer_current_page=True)

    assert [item.candidate_id for item, _ in picked] == ['tools', 'reports']


@pytest.mark.parametrize('flag', ['dismiss_action', 'route_failed_cluster', 'scroll_only'])
def test_comparison_candidate_skips_downweighted_or_scroll_only_actions(flag):
    from maestro.guidance_evidence import _comparison_candidate

    base = candidate()
    blocked = replace(base, candidate_id='blocked', function='open old panel', target_cluster_id='2')
    healthy = replace(base, candidate_id='reports', function='open reports', target_cluster_id='3')
    ranked = ((blocked, _shortlist_summary(route=1, **{flag: True})),
              (healthy, _shortlist_summary(route=6)))

    picked = _comparison_candidate(ranked, ())

    assert picked is not None and picked[0] == healthy


def test_comparison_candidate_prefers_live_untried_action_over_remote_first_entry():
    from maestro.guidance_evidence import _comparison_candidate

    base = candidate()
    remote = replace(base, candidate_id='remote', function='navigate to Reports', target_cluster_id='2',
                     navigation_identity=('app/.Main', 'app:id/reports', ('view',)))
    live = replace(base, candidate_id='live', function='open tools', target_cluster_id='1')
    ranked = ((remote, _shortlist_summary(route=6, first_entry=True)),
              (live, _shortlist_summary(route=0)))

    picked = _comparison_candidate(ranked, ())

    assert picked is not None and picked[0] == live


def test_dismiss_action_recognizes_account_deferral_and_previous_page():
    from maestro.guidance_evidence import dismiss_action

    labels = ('stay signed in / create account', 'stay logged in', 'consider it later',
              'remind me later', 'navigate to previous page')
    assert [label for label in labels if not dismiss_action(label, None)] == []


def test_shortlist_isolates_downweighted_zero_score_candidates_when_business_is_available():
    from maestro.guidance_evidence import guidance_shortlist

    base = candidate()
    dismiss = replace(base, candidate_id='dismiss', function='skip onboarding', target_cluster_id='1')
    failed = replace(base, candidate_id='failed', function='open old panel', target_cluster_id='2')
    business = replace(base, candidate_id='business', function='edit settings', target_cluster_id='3')
    extra = replace(base, candidate_id='extra', function='open billing', target_cluster_id='4')
    summaries = {
        'dismiss': _shortlist_summary(route=0, dismiss_action=True),
        'failed': _shortlist_summary(route=4, route_failed_cluster=True),
        'business': _shortlist_summary(route=1),
        'extra': _shortlist_summary(route=2),
    }

    fallback = guidance_shortlist((dismiss, failed), summaries, limit=3)
    assert {item.candidate_id for item, _ in fallback} == {'dismiss', 'failed'}
    filtered = guidance_shortlist((dismiss, failed, business), summaries, limit=3)
    assert [item.candidate_id for item, _ in filtered] == ['business', 'dismiss']
    capped = guidance_shortlist((dismiss, failed, business, extra), summaries, limit=2)
    assert [item.candidate_id for item, _ in capped] == ['business', 'extra']


def test_post_restart_unreachable_states_isolates_one_way_cold_start_prefix():
    from maestro.guidance_evidence import post_restart_unreachable_states

    launcher = state('s0', 'launcher', (), app='launcher')
    onboard1 = state('s1', 'onboarding-start', ())
    onboard2 = state('s2', 'onboarding-setup', ())
    main_a = state('s3', 'main', ())
    details = state('s4', 'details', ())
    main_b = state('s5', 'main', ())
    graph = nx.DiGraph()
    graph.add_nodes_from((page.state_str, {'state': page}) for page in
                         (launcher, onboard1, onboard2, main_a, details, main_b))
    graph.add_edges_from(zip(('s0', 's1', 's2', 's3'), ('s1', 's2', 's3', 's4')))

    def cluster(index, *members):
        return SimpleNamespace(get_id=lambda: index, get_states=lambda: members)

    clusters = (cluster(1, onboard1), cluster(2, onboard2), cluster(3, main_a, main_b),
                cluster(4, details))
    utg = SimpleNamespace(G=graph, clusters=clusters)
    landings = frozenset({main_b.state_str})

    assert post_restart_unreachable_states(utg, landings, 'app', utg.clusters) == frozenset({
        onboard1.state_str, onboard2.state_str,
    })

    graph.add_edge(main_a.state_str, onboard2.state_str)
    assert post_restart_unreachable_states(utg, landings, 'app', utg.clusters) == frozenset({
        onboard1.state_str,
    })

    utg.clusters = (*clusters[:2], cluster(3, main_a), clusters[3], cluster(5, main_b))
    assert post_restart_unreachable_states(utg, landings, 'app', utg.clusters) == frozenset()


def test_post_restart_unreachable_states_preserves_main_hub_clusters_when_failed_route_landed_on_leaf():
    from maestro.guidance_evidence import post_restart_unreachable_states

    launcher = state('s0', 'launcher', (), app='launcher')
    onboard1 = state('s1', 'onboarding-start', ())
    main = state('s2', 'main', ())
    categories = state('s3', 'categories', ())
    leaf = state('s4', 'leaf-onboarding', ())
    subleaf = state('s5', 'subleaf', ())
    graph = nx.DiGraph()
    graph.add_nodes_from((page.state_str, {'state': page}) for page in
                         (launcher, onboard1, main, categories, leaf, subleaf))
    graph.add_edges_from([
        ('s0', 's1'), ('s1', 's2'), ('s2', 's3'), ('s2', 's4'), ('s4', 's5'), ('s0', 's2'),
    ])
    start1 = SimpleNamespace(intent='am start app/.Main', is_start_event=lambda: True)
    start2 = SimpleNamespace(intent='am start app/.Main', is_start_event=lambda: True)

    def cluster(index, *members):
        return SimpleNamespace(get_id=lambda: index, get_states=lambda: members)

    clusters = (cluster(1, onboard1), cluster(2, main), cluster(3, categories), cluster(4, leaf, subleaf))
    utg = SimpleNamespace(
        G=graph,
        clusters=clusters,
        transitions=[(launcher, start1, onboard1), (launcher, start2, main)],
    )

    unreachable = post_restart_unreachable_states(utg, frozenset({leaf.state_str}), 'app', utg.clusters)

    assert unreachable == frozenset({onboard1.state_str})


def test_shortlist_places_container_creation_and_open_form_submit_ahead_of_observed_routes_outside_retry():
    from maestro.guidance_evidence import guidance_shortlist

    base = candidate()
    observed = replace(base, candidate_id='onboarding', function='start onboarding', target_cluster_id='2')
    create_tag = replace(base, candidate_id='create_tag', function='create a tag', target_cluster_id='3')
    save_cat = replace(base, candidate_id='save_cat', function='save category', target_cluster_id='4')
    live = replace(base, candidate_id='live_nav', function='navigate to Schedule', target_cluster_id='1')
    summaries = {
        'onboarding': _shortlist_summary(route=6, score=8),
        'create_tag': _shortlist_summary(route=6, unverified_creation=True, container_creation=True),
        'save_cat': _shortlist_summary(route=7, open_form_submit=True),
        'live_nav': _shortlist_summary(route=0, score=3),
    }

    normal = guidance_shortlist((observed, create_tag, save_cat, live), summaries, limit=4, prefer_current_page=False)
    retry = guidance_shortlist((observed, create_tag, save_cat, live), summaries, limit=4, prefer_current_page=True)

    assert {item.candidate_id for item, _ in normal[:2]} == {'create_tag', 'save_cat'}
    assert retry[0][0].candidate_id == 'live_nav'


def test_dismiss_action_covers_compound_skip_or_consider_later_phrases():
    from maestro.guidance_evidence import dismiss_action

    assert [phrase for phrase in ('skip forward', 'skip track', 'skip to next chapter')
            if dismiss_action(phrase, None)] == []
    assert [phrase for phrase in ('skip or consider account creation later', 'skip for now',
                                  'skip this step', 'skip account setup', 'consider signing up later')
            if not dismiss_action(phrase, None)] == []


def test_post_restart_unreachable_states_activates_from_cold_starts_and_prunes_superseded_branch():
    from maestro.guidance_evidence import post_restart_unreachable_states

    launcher0 = state('s0', 'launcher', (), app='launcher')
    launcher1 = state('s66', 'launcher', (), app='launcher')
    onboard1 = state('s1', 'onboarding', ())
    tut_step = state('s3', 'tutorial', ())
    dead_cat = state('s5', 'dead-category', ())
    dismiss_tut = state('s16', 'dismiss-tut', ())
    main_hub = state('s10', 'main-hub', ())
    live_cat = state('s17', 'live-category', ())
    graph = nx.DiGraph()
    graph.add_nodes_from((page.state_str, {'state': page}) for page in (
        launcher0, launcher1, onboard1, tut_step, dead_cat, dismiss_tut, main_hub, live_cat,
    ))
    graph.add_edges_from([
        ('s0', 's1'), ('s1', 's3'), ('s3', 's5'),
        ('s3', 's16'), ('s16', 's10'), ('s10', 's17'), ('s10', 's3'),
        ('s66', 's10'),
    ])
    start1 = SimpleNamespace(intent='am start app/.Main', is_start_event=lambda: True)
    start2 = SimpleNamespace(intent='am start app/.Main', is_start_event=lambda: True)

    def cluster(index, *members):
        return SimpleNamespace(get_id=lambda: index, get_states=lambda: members)

    utg = SimpleNamespace(
        first_state=launcher0,
        G=graph,
        clusters=(cluster(1, onboard1, dead_cat, main_hub, live_cat),),
        transitions=[(launcher0, start1, onboard1), (launcher1, start2, main_hub)],
    )

    unreachable = post_restart_unreachable_states(utg, frozenset(), 'app', utg.clusters)

    assert {'s1', 's5'} <= unreachable
    assert 's10' not in unreachable
    assert 's17' not in unreachable


def test_shortlist_promotes_live_unreached_nav_deduplicates_singleton_nav_and_breaks_ties_by_untried_count():
    from maestro.guidance_evidence import guidance_shortlist

    base = candidate()
    shared_nav = ('app/.Main', 'app:id/control_button', ('h1', 'android.widget.LinearLayout', '', None))
    alias_nav = ('app/.Main', 'app:id/control_button', ('h2', 'android.widget.LinearLayout', '', None))
    live_unreached = replace(
        base, candidate_id='live_unreached', function="navigate to 'Miscellaneous'", target_cluster_id='1',
        navigation_identity=('app/.Main', 'app:id/misc_button', ('h0', 'android.widget.LinearLayout', '', None)),
    )
    visited_b = replace(
        base, candidate_id='visited_b', function="navigate to 'Control'", target_cluster_id='2',
        navigation_identity=shared_nav,
    )
    visited_b_zh = replace(
        base, candidate_id='visited_b_zh', function="navigate to '控制'", target_cluster_id='3',
        navigation_identity=alias_nav,
    )
    visited_a = replace(
        base, candidate_id='visited_a', function='open get started', target_cluster_id='4',
    )
    distinct_c = replace(
        base, candidate_id='distinct_c', function='open settings', target_cluster_id='5',
    )
    summaries = {
        'live_unreached': _shortlist_summary(
            route=0, score=0, priority=3, unreached_navigation=True, untried_destination_actions=None,
        ),
        'visited_b': _shortlist_summary(
            route=0, score=3.0, priority=0, untried_destination_actions=23,
        ),
        'visited_b_zh': _shortlist_summary(
            route=0, score=3.0, priority=0, untried_destination_actions=23,
        ),
        'visited_a': _shortlist_summary(
            route=0, score=3.0, priority=0, untried_destination_actions=11,
        ),
        'distinct_c': _shortlist_summary(
            route=4, score=0.5, priority=0, untried_destination_actions=5,
        ),
    }

    picked = guidance_shortlist(
        (live_unreached, visited_a, visited_b, visited_b_zh, distinct_c),
        summaries, limit=4, stagnant=True,
    )

    assert [item.candidate_id for item, _ in picked] == [
        'live_unreached', 'visited_b', 'visited_a', 'distinct_c',
    ]
