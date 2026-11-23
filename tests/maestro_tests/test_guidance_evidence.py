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
