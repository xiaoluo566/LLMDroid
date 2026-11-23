"""Read exploration evidence without changing the UTG or autonomous policy."""
from dataclasses import dataclass, replace

from .android_arrival import anchor_problem, candidate_origin
from .android_bridge import _NATIVE_ACTIONS, _declared_actions, _package_name, _widget_bindings
from .goal_selection import (bound_single_step, is_navigation_function, navigation_action_key,
                             step_binding)
from .schemas import ActionKind


@dataclass(frozen=True)
class GuidanceEvidence:
    anchor_history: str = 'unknown'
    untried_destination_actions: int | None = None
    cross_state_history: bool = False
    historical_navigation_noop: bool = False

    def priority(self, verified):
        if verified:
            return 5
        if self.untried_destination_actions:
            return 0
        if self.anchor_history == 'untried':
            return 1
        if self.anchor_history == 'unknown':
            return 2
        return 3 if self.untried_destination_actions is None else 4


def verification_key(candidate):
    native = navigation_action_key(candidate)
    if native is not None:
        return native
    if is_navigation_function(candidate.function):
        return (' '.join(candidate.function.casefold().split()), candidate.target_widget_id,
                bound_single_step(candidate))
    return candidate_origin(candidate)


def attach_navigation_identities(candidates, sources):
    """Derive alias identity from the original app-owned, uniquely bound native event."""
    by_id = {source.candidate_id: source for source in sources}
    result = []
    bindings = {}
    for candidate in candidates:
        source = by_id.get(candidate.candidate_id)
        identity = None
        step = bound_single_step(candidate)
        if source is not None and is_navigation_function(candidate.function) and step is not None:
            kind, target_id = step_binding(step)
            if kind == ActionKind.CLICK:
                state_id = id(source.state)
                if state_id not in bindings:
                    try:
                        bindings[state_id] = tuple(_widget_bindings(source.state))
                    except OSError:
                        bindings[state_id] = ()
                matches = [view for widget, view in bindings[state_id]
                           if widget.widget_id == target_id and view.get('widget') is source.widget]
                if len(matches) == 1:
                    event = next((event for event in source.state.find_events_by_widget(source.widget)
                                  if _native_kind(event) == kind and event.view is matches[0]), None)
                    identity = _navigation_anchor(source.state, event) if event is not None else None
        # Source-less offline callers can provide a trusted identity directly.
        result.append(replace(candidate, navigation_identity=identity) if source is not None else candidate)
    return tuple(result)


def _native_kind(event):
    method = getattr(event, 'get_action_type', None)
    return _NATIVE_ACTIONS.get(getattr(method(), 'name', None)) if callable(method) else None


def _family_action(state, view, kind):
    resource = view.get('resource_id') if isinstance(view, dict) else None
    family = getattr(state, 'structure_str', None)
    if not resource or not family or kind is None:
        return None
    if not view.get('visible') or view.get('password') or view.get('is_password'):
        return None
    package = _package_name(state)
    if view.get('package') not in (None, '', package):
        return None
    if ':id/' in resource and resource.partition(':id/')[0] not in (package, 'android'):
        return None
    return state.foreground_activity, family, resource, view.get('class'), kind


def _text_origin(state, event):
    if _native_kind(event) != ActionKind.TEXT:
        return None
    view_id = (getattr(event, 'view', None) or {}).get('view_str')
    return (state.state_str, view_id) if view_id else None


def _anchor_events(candidate, source):
    events = source.state.find_events_by_widget(source.widget)
    step = bound_single_step(candidate)
    if step:
        required, _ = step_binding(step)
        return tuple(event for event in events if _native_kind(event) == required)
    anchor = next(w for w in candidate.widgets if w.widget_id == candidate.target_widget_id)
    if anchor.supports(ActionKind.TEXT):
        return tuple(event for event in events if _native_kind(event) == ActionKind.TEXT)
    observed = tuple(event for event in events if _native_kind(event) is not None)
    if len({_native_kind(event) for event in observed}) == 1:
        return observed
    return ()


def _navigation_anchor(state, event):
    """Identify unique app-owned navigation controls using the native widget fingerprint."""
    view = getattr(event, 'view', None)
    if not isinstance(view, dict) or _native_kind(event) != ActionKind.CLICK:
        return None
    package = _package_name(state)
    resource, _, name = (view.get('resource_id') or '').partition(':id/')
    if not (package and resource == package and name and view.get('visible')
            and view.get('enabled') and view.get('view_str') and view.get('class')):
        return None
    if view.get('package') not in (None, '', package) or any(
            view.get(flag) for flag in ('editable', 'password', 'is_password')):
        return None
    signature = tuple(view.get(key) for key in ('view_str', 'class', 'text', 'content_description'))
    matches = [row for row in state.views if row.get('resource_id') == view['resource_id']
               and row.get('visible')]
    if len(matches) != 1 or tuple(matches[0].get(key) for key in (
            'view_str', 'class', 'text', 'content_description')) != signature:
        return None
    return state.foreground_activity, view['resource_id'], signature


def live_navigation_controls(state, page):
    """Match stable bridge IDs to native CLICK identities on this observed page."""
    collect = getattr(state, 'get_possible_input', None)
    if page is None or not callable(collect):
        return frozenset()
    events = collect()
    if not isinstance(events, (tuple, list)):
        return frozenset()
    controls = {}
    for event in events:
        identity = _navigation_anchor(state, event)
        if identity is not None:
            controls[id(event.view)] = identity
    return frozenset((widget.widget_id, controls[id(view)])
                     for widget, view in _widget_bindings(state, live=True)
                     if id(view) in controls)


def live_navigation_matches(candidate, page, controls):
    """Reuse only the original single-click navigation on an equivalent live control."""
    if (page is None or candidate.run_id != page.run_id
            or navigation_action_key(candidate) is None
            or (candidate.target_widget_id, candidate.navigation_identity) not in controls):
        return False
    return anchor_problem(candidate, page, ((ActionKind.CLICK, candidate.target_widget_id),)) is None


def _destination_count(state, attempted):
    try:
        bindings = tuple(_widget_bindings(state, live=True))
    except OSError:
        return None
    return len({key for widget, view in bindings
                for kind in _declared_actions(view).intersection(widget.allowed_actions)
                if (key := _family_action(state, view, kind)) and key not in attempted})


def _exact_destinations(utg, state, events, text_origins):
    action_ids = {event.get_event_str(state) for event in events}
    return tuple(node for node, edge in utg.G[state.state_str].items()
                 if _package_name(utg.G.nodes[node]['state']) == _package_name(state)
                 and (action_ids.intersection(edge.get('events', ()))
                      or (text_origins and any(_text_origin(state, item['event']) in text_origins
                                              for item in edge.get('events', {}).values()))))


def _remaining_actions(utg, reached, attempted, destinations):
    for node in reached:
        if node not in destinations:
            destinations[node] = _destination_count(utg.G.nodes[node]['state'], attempted)
    counts = tuple(destinations[node] for node in reached)
    best = max((count for count in counts if count is not None), default=None)
    return None if best == 0 and None in counts else best


def _related_navigation(utg, state, event, history, attempted, destinations):
    runs = history.get(_navigation_anchor(state, event), {})
    origins = [nodes for origin, nodes in runs.items() if origin != state.state_str]
    if not origins:
        return GuidanceEvidence('untried')
    reached = set().union(*origins)
    pages = [utg.G.nodes[node]['state'] for node in reached]
    families = {(page.foreground_activity, getattr(page, 'structure_str', None)) for page in pages}
    if len(families) != 1:
        return GuidanceEvidence('attempted', cross_state_history=True)
    return GuidanceEvidence('observed_transition', _remaining_actions(utg, reached, attempted, destinations),
                            cross_state_history=True)


def _candidate_evidence(utg, candidate, source, attempted, text_attempts, history, destinations):
    state = source.state
    if state.state_str not in utg.G:
        return GuidanceEvidence()
    events = _anchor_events(candidate, source)
    if not events:
        return GuidanceEvidence()
    text_origins = {key for event in events if (key := _text_origin(state, event))}
    reached = _exact_destinations(utg, state, events, text_origins)
    if reached:
        return GuidanceEvidence('observed_transition', _remaining_actions(utg, reached, attempted, destinations))
    if len(events) == 1 and is_navigation_function(candidate.function):
        event, = events
        if (_navigation_anchor(state, event) is not None and event.view.get('widget') is source.widget
                and event.view.get('selected') is True):
            return GuidanceEvidence(historical_navigation_noop=True)
    if text_origins.intersection(text_attempts) or any(utg.is_event_explored(event, state) for event in events):
        return GuidanceEvidence('attempted')
    if len(events) == 1 and is_navigation_function(candidate.function):
        return _related_navigation(utg, state, events[0], history, attempted, destinations)
    return GuidanceEvidence('untried')


def read_guidance_evidence(utg, candidates, sources):
    """Use native action keys for transitions and stable structure for novelty."""
    if not sources:
        return {}
    attempted, text_attempts, history = set(), set(), {}
    for state, event, destination in utg.transitions:
        key = _family_action(state, getattr(event, 'view', None), _native_kind(event))
        if key:
            attempted.add(key)
        if key := _text_origin(state, event):
            text_attempts.add(key)
        if anchor := _navigation_anchor(state, event):
            nodes = history.setdefault(anchor, {}).setdefault(state.state_str, set())
            edge = utg.G.get_edge_data(state.state_str, destination.state_str, default={})
            if (_package_name(destination) == _package_name(state)
                    and event.get_event_str(state) in edge.get('events', ())):
                nodes.add(destination.state_str)
    by_id = {source.candidate_id: source for source in sources}
    destinations = {}
    return {candidate.candidate_id: _candidate_evidence(
                utg, candidate, by_id[candidate.candidate_id], attempted, text_attempts, history, destinations)
            for candidate in candidates if candidate.candidate_id in by_id}


def guidance_shortlist(candidates, summaries, limit=5):
    ranked = [(c, summaries[c.candidate_id]) for c in candidates]
    if any(s['exploration_priority'] <= 2 for _, s in ranked):
        ranked = [(c, s) for c, s in ranked if s['exploration_priority'] <= 2]
    chosen, clusters = [], set()
    navigation_count = 0
    while ranked and len(chosen) < limit:
        preserve_non_navigation = navigation_count >= 2 and any(
            not is_navigation_function(c.function) for c, _ in ranked)
        eligible = (i for i, (c, _) in enumerate(ranked)
                    if not preserve_non_navigation or not is_navigation_function(c.function))
        best = min(eligible, key=lambda i: (
            ranked[i][1]['exploration_priority'], ranked[i][0].target_cluster_id in clusters, i))
        candidate, summary = ranked.pop(best)
        chosen.append((candidate, summary))
        clusters.add(candidate.target_cluster_id)
        navigation_count += is_navigation_function(candidate.function)
    return tuple(chosen)
