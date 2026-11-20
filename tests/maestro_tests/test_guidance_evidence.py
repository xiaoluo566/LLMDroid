"""Ground candidate usefulness in native transitions and structure-stable actions."""
from types import SimpleNamespace
from pathlib import Path
import sys

import networkx as nx

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / 'LLMDroid-Droidbot' / 'droidbot'))
from maestro.goal_selection import GoalCandidate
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
