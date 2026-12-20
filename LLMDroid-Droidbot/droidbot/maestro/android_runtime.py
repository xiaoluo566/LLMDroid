"""Connect MAESTRO decisions to the original DroidBot policy and EventLog."""
import inspect
import json
import logging
import os
import shutil
import time
from collections import Counter
from dataclasses import asdict, replace
from pathlib import Path
from uuid import uuid4

from .android_arrival import anchor_problem, arrival_problem, candidate_origin
from .android_bridge import OccludedActionError, _key_event_class, bind_event, read_candidate_pool, snapshot_from_device
from .android_oracle import AndroidOracle, ModelAndroidOracle, assess, propose_rule
from .arrival_bridge import MAX_ARRIVAL_BRIDGE_STEPS, ArrivalBridgePlanner
from .cooperation import Feedback, collaborate_once, merge_assessment, refresh_observation
from .creation_workflow import (assess_creation, begin_creation, creation_entity,
                                creation_stage_ready, form_submit_entity, is_container_entity,
                                matches_confirmed_entry, plan_submission, shows_creation_title)
from .decision_backend import ResponseFormatError
from .goal_agent import GoalObservation, ModelGoalOracle
from .goal_selection import (FrozenGoal, GoalCandidate, GoalSelectionOutcome, ModelGoalSelector,
                             _is_timeout_error, bound_single_step,
                             candidate_is_already_satisfied, deduplicate_candidates,
                             is_navigation_function, navigation_action_key,
                             stable_navigation_identity, step_binding)
from .guidance_evidence import (FollowUpAction, GuidanceEvidence, _control_name, attach_navigation_identities,
                               cluster_state_counts, dismiss_action, effective_route_cost, guidance_shortlist,
                               is_external_risk_control, is_structural_hub_control,
                               live_navigation_controls, live_navigation_matches, post_restart_unreachable_states,
                               read_guidance_evidence, stale_ephemeral_anchor, stagnant_clusters, verification_key)
from .guidance_follow_up import GuidanceFollowUp, is_commit_control, live_click_identity, live_follow_up_actions
from .goal_oracle import (NO_GOAL_RULE, GoalAssessment, freeze_goal_contract,
                          evaluate_goal, apply_goal_assessment)
from .filter_workflow import (ModelFilterPlanner, append_filter_stage,
                              observe_filter_stage, assess_filter_goal)
from .visual_evidence import inspect_tutorial_overlay
from .model_data import ModelDataAgent
from .planner import FixedGoalPlanner
from .reactive_form import (_is_search_input, _is_submit_control, advance_reactive_form, assess_reactive_form,
                            begin_reactive_form, detect_reactive_form, reactive_form_ready)
from .schemas import (ActionKind, ActionProposal, Budget, DecisionKind, ExecutionRecord,
                      GoalSpec, GoalState, GoalStatus, PageSnapshot, WidgetSnapshot)
from .session import create_goal_state
from .subtree_frontier import (MAX_BACKTRACKS, MAX_DYNAMIC_RESCANS, MAX_FRONTIER_DEPTH, MAX_SCROLLS_PER_FRAME,
                               MAX_SIBLINGS_BY_DEPTH, MAX_SUBTREE_ACTIONS, STALL_BREAKER_LIMIT,
                               FrontierAction, FrontierFrame, FrontierPlanner, SubtreeFrontierSession,
                               _form_submit_widget_ids, discover_frontier_actions,
                               is_frontier_action_live, is_frontier_dismiss, is_menu_launcher_control,
                               is_peer_tab_switch)
from .trace import JsonlTrace


MAX_WINDOW_GOALS = 5
MAX_TO_STATE_RECAPTURES = 3
TO_STATE_RECAPTURE_DELAY_SECONDS = 0.5
_READ_ONLY_ACTIONS = frozenset({
    ActionKind.CLICK, ActionKind.LONG_PRESS, ActionKind.BACK,
    ActionKind.SWIPE_UP, ActionKind.SWIPE_DOWN, ActionKind.SWIPE_LEFT, ActionKind.SWIPE_RIGHT,
})


_HISTORICAL_NAVIGATION_NOOP = 'historical_anchor_already_selected'
_READONLY_MISSING_TO_STATE_REASON = 'Post-action UI observation unavailable after read-only action'


def _has_active_overlay(page):
    return page is not None and (
        any(widget.supports(ActionKind.TEXT) and not widget.input_occluded and _is_search_input(widget)
            for widget in page.widgets)
        or bool(_form_submit_widget_ids(page))
    )


def _is_launcher_identity(identity):
    # Click and long-press families carry the resource ID. Text origins do not.
    if len(identity) == 7 and identity[0] == 'labeled':
        resource = identity[3]
    elif len(identity) == 5:
        resource = identity[2]
    else:
        return False
    tokens = set(_control_name((resource or '').rpartition('/')[2]).split())
    return (bool(tokens & {'fab', 'add', 'create', 'new'})
            and not tokens & {'setting', 'settings', 'pref', 'prefs', 'preference', 'preferences'})


def observed_record(action_id, before, event_log, after):
    dispatched = event_log.dispatched
    status = ('NOT_DISPATCHED' if not dispatched else
              'EXECUTION_UNKNOWN' if after is None else 'OBSERVED')
    return ExecutionRecord(action_id, dispatched, before, after, status)


def verified_event_ref(output, event_log):
    event_file = output / 'events' / f'event_{event_log.tag}.json'
    try:
        data = json.loads(event_file.read_text(encoding='utf-8'))
    except (OSError, ValueError):
        return None
    if (not isinstance(data, dict)
            or data.get('start_state') != event_log.from_state.state_str
            or data.get('stop_state') != event_log.to_state.state_str):
        return None
    return event_file.relative_to(output).as_posix()


class TracedBackend:
    def __init__(self, backend, trace):
        self.backend, self.trace = backend, trace

    def complete(self, request):
        role = {'goal_selection': 'Planner', 'planner_stage': 'Planner',
                'arrival_bridge': 'Planner', 'planner_frontier': 'Planner',
                'oracle': 'Oracle', 'goal_oracle': 'Oracle'}.get(request.role, 'Data')
        details = {key: request.payload[key] for key in
                   ('state_version', 'current_subgoal', 'constraints', 'allow_recapture')
                   if key in request.payload}
        if 'candidates' in request.payload:
            details['candidates'] = request.payload['candidates']
            if request.role == 'goal_selection':
                details['candidate_ids'] = [item['candidate_id'] for item in request.payload['candidates']]
        self.trace.write(role, 'request', request_id=request.request_id, **details)
        try:
            response = self.backend.complete(request)
        except Exception as error:
            self.trace.write(role, 'request_failed', request_id=request.request_id,
                             error_type=type(error).__name__)
            raise
        self.trace.write(role, 'response', request_id=request.request_id, proposal=response.data,
                         input_tokens=response.input_tokens, output_tokens=response.output_tokens)
        return response


class AndroidRuntime:
    def __init__(self, app, backend):
        self.app = app
        self.output = Path(app.output_dir)
        self.run_id = uuid4().hex
        stream = JsonlTrace(self.output / 'maestro-trace.jsonl')
        self._stream = stream
        self.data = ModelDataAgent(TracedBackend(backend, self))
        self.planner = FixedGoalPlanner()
        self.oracle = ModelAndroidOracle(TracedBackend(backend, self))
        self.goal_agent = ModelGoalOracle(TracedBackend(backend, self), timeout_seconds=8.0)
        self.goal_observations = ()
        self.filter_planner = ModelFilterPlanner(TracedBackend(backend, self))
        self.observer = AndroidOracle()
        self.version = 0
        self.state = None
        self.pending = None
        self._before_activity = None
        self._before_structure = None
        self._dispatch_block = None
        self.feedback = None
        self.passed = []
        self.uncertain_write = False
        self.canary = os.environ.get('LLMDROID_MAESTRO_CANARY') == '1'
        self.max_canary_goals = int(os.environ.get('LLMDROID_MAESTRO_CANARY_GOALS', '1'))
        if not 1 <= self.max_canary_goals <= 5:
            raise ValueError('Canary goal limit must be between 1 and 5')
        self.canary_goals = 0
        self.utg = None
        self.candidate = None
        self._guidance_pending = None
        self._guidance_budget = None
        self._guidance_retry_used = False
        self._guidance_retry_reason = None
        self._guidance_excluded = frozenset()
        self._window_failed_candidates = frozenset()
        self._non_pass_attempted_origins = set()
        self._guidance_missing_anchor_clusters = frozenset()
        self._guidance_missing_anchor_states = frozenset()
        self._persistent_missing_states: dict[str, int] = {}
        self._cluster_anchor_missing_counts = Counter()
        self._external_exit_controls: set[tuple] = set()
        self._follow_up_options = ()
        self._active_follow_up = None
        self._attempted_follow_ups = frozenset()
        self._failed_guidance_routes = frozenset()
        self._recent_failed_guidance_routes = frozenset()
        self._route_failed_clusters = {}
        self._route_failed_origins = {}
        self._restart_landing_states = set()
        self._verified_functions = frozenset()
        self._verified_widget_controls: set[tuple] = set()
        self._verified_navigation_identities = set()
        self._last_sources_by_id = {}
        self._navigation_dispatch_counts = Counter()
        self._verified_entities = set()
        self._planned_form_passed = False
        self._unavailable_targets = {}
        self._arrival_bridge_steps = 0
        self._arrival_bridge_attempted = frozenset()
        self.goal_contract = None
        self.filter_progress = None
        self.creation_progress = None
        self.reactive_form_progress = None
        self._reactive_form_parent_goal_id = None
        self._planned_form_passed = False
        self.visual_evidence = None
        self._window_goals_completed = 0
        self._window_chain_pending = False
        self._window_last_goal_passed = False
        self._window_dispatched_any = False
        self._window_zero_novelty_goals = 0
        self._window_live_fallback_used = False
        self._window_live_fallback_states = set()
        self._goal_dispatched = False
        self._goal_novelty = False
        self._live_frontier_action = None
        self._frontier_seen_activities = set()
        self._frontier_seen_structures = set()
        self._frontier_seen_resources = set()
        self._frontier_seen_states = set()
        self._frontier_hub_visits = Counter()
        self._frontier_exhausted_hubs = set()
        self._frontier_session = None
        self._attempted_reactive_forms: set[tuple[str, str]] = set()
        self._frontier_root_cluster = None
        self.frontier_planner = FrontierPlanner(TracedBackend(backend, self))
        self._frontier_planner_paused = False
        self._to_state_recapture_delay = TO_STATE_RECAPTURE_DELAY_SECONDS
        self.arrival_bridge_planner = ArrivalBridgePlanner(TracedBackend(backend, self))
        self.selector = ModelGoalSelector(
            TracedBackend(backend, self), selection_hint=(
                'For this connectivity canary prioritize a function on the current page that exercises '
                'text input. If none is available, choose a function leading to an editable form or search. '
                'Select only from the provided real candidates.'
                if self.canary else ''))
        self.canary_fired = self.canary_finished = False
        self.write('Runner', 'start', package=app.package_name, mode='real_android',
                   protocol='early_guidance_canary' if self.canary else 'original_low_growth')

    def early_guidance_ready(self, device_state):
        return self.canary and not self.canary_fired and self._belongs(device_state)

    def write(self, role, event, **details):
        state = self.state
        context = dict(run_id=self.run_id)
        if state is not None:
            context.update(goal_id=state.goal_id, step=state.current_subgoal,
                           budget=asdict(state.budget))
        elif self._guidance_pending is not None:
            context.update(goal_id=self._guidance_pending.goal_id,
                           budget=asdict(self._guidance_pending.budget))
        if self._active_follow_up is not None:
            context.setdefault('parent_goal_id', self._active_follow_up.parent_goal_id)
            context.setdefault('follow_up_step', self._active_follow_up.step)
        elif self._reactive_form_parent_goal_id is not None:
            context.setdefault('parent_goal_id', self._reactive_form_parent_goal_id)
        context.update(details)
        self._stream.write(role, event, **context)

    def select(self, utg, clusters=None, current_state=None, *, current_state_id=None,
               retry=False, chain=False):
        self.utg = utg
        costs = getattr(utg, 'maestro_route_costs', None)
        compact = not self.canary and callable(costs)
        retry_reason = self._guidance_retry_reason if retry else None
        if retry and (not compact or not self._guidance_retry_used or retry_reason is None):
            return None
        if chain:
            if not compact or self._guidance_budget is None:
                return None
            self._window_chain_pending = False
        if not retry and not chain:
            self._guidance_budget = Budget(model_calls_left=16) if compact else None
            self._frontier_planner_paused = False
            self._guidance_retry_used = False
            self._guidance_excluded = frozenset()
            self._window_failed_candidates = frozenset()
            self._guidance_missing_anchor_clusters = frozenset()
            self._guidance_missing_anchor_states = frozenset()
            self._recent_failed_guidance_routes = self._failed_guidance_routes
            self._failed_guidance_routes = frozenset()
            self._window_goals_completed = 0
            self._window_chain_pending = False
            self._window_last_goal_passed = False
            self._window_dispatched_any = False
            self._window_zero_novelty_goals = 0
            self._window_live_fallback_used = False
            self._window_live_fallback_states.clear()
        self._guidance_retry_reason = None
        self._arrival_bridge_steps = 0
        self._arrival_bridge_attempted = frozenset()
        try:
            params = inspect.signature(read_candidate_pool).parameters.values()
            accepts_all_clusters = any(
                p.name == 'include_all_clusters' or p.kind == inspect.Parameter.VAR_KEYWORD
                for p in params
            )
        except (TypeError, ValueError):
            accepts_all_clusters = False
        pool = (read_candidate_pool(self.run_id, utg, self.app.package_name, clusters,
                                    include_all_clusters=compact)
                if accepts_all_clusters
                else read_candidate_pool(self.run_id, utg, self.app.package_name, clusters))
        candidates = tuple(candidate for candidate in pool.candidates
                           if candidate.target_widget_id is not None)
        candidates = attach_navigation_identities(candidates, pool.sources)
        grounded_count = len(candidates)
        source_ranks = {c.candidate_id: rank for rank, c in enumerate(candidates, 1)}
        ambiguous_ids = compact and len(source_ranks) != grounded_count
        current = current_state if current_state is not None else getattr(utg, 'last_state', None)
        page = None
        if self._belongs(current):
            try:
                page = snapshot_from_device(self.run_id, self.version, current)
                self._record_observed_novelty(current, page)
            except (OSError, ValueError) as error:
                self.write('Planner', 'selection_observation_unavailable', error_type=type(error).__name__)
        candidates, deferred = self._available_candidates(candidates, page)
        if chain or retry:
            candidates = tuple(c for c in candidates
                               if verification_key(c) not in self._window_failed_candidates
                               and candidate_origin(c) not in self._window_failed_candidates)
        summaries, route_rejections = (), ()
        stagnant = stagnant_clusters(utg) if compact and not ambiguous_ids else frozenset()
        if compact and not ambiguous_ids:
            if current_state_id is None and page is not None:
                current_state_id = current.get_id()
            evidence = read_guidance_evidence(utg, candidates, pool.sources)
            candidates, summaries, route_rejections = self._rank_guidance(
                candidates, page, current_state_id, costs(), source_ranks, evidence, current, stagnant,
                sources=pool.sources, clusters=clusters)
        candidates, duplicates = deduplicate_candidates(candidates)
        deduplicated_count = len(candidates)
        if page is not None:
            satisfied = tuple(c for c in candidates if candidate_is_already_satisfied(c, page))
            for candidate in satisfied:
                self.write('Planner', 'goal_already_satisfied', candidate_id=candidate.candidate_id,
                           function=candidate.function, state_id=page.state_id,
                           target_widget_id=candidate.target_widget_id, counted_as_success=False)
            candidates = tuple(c for c in candidates if c not in satisfied)
        coverage_candidate_count = first_entry_candidate_count = 0
        if compact and not ambiguous_ids:
            if chain:
                chain_pool = candidates
                candidates = tuple(
                    c for c in candidates
                    if summaries[c.candidate_id]['route_actions'] <= 3
                    and not summaries[c.candidate_id]['stale_ephemeral_anchor']
                    and not summaries[c.candidate_id]['anchor_missing_state']
                    and not summaries[c.candidate_id]['anchor_missing_cluster']
                    and not summaries[c.candidate_id]['route_failed_cluster']
                    and not summaries[c.candidate_id]['external_risk']
                    and not summaries[c.candidate_id]['dismiss_action']
                    and not summaries[c.candidate_id]['scroll_only']
                    and not (summaries[c.candidate_id]['in_stagnant_cluster']
                             and not is_navigation_function(c.function))
                    and not (
                        c.target_cluster_id in self._frontier_exhausted_hubs
                        and not (
                            is_navigation_function(c.function)
                            or summaries[c.candidate_id]['first_entry']
                            or summaries[c.candidate_id]['unreached_navigation']
                            or summaries[c.candidate_id]['container_creation']
                            or summaries[c.candidate_id]['open_form_submit']
                            or summaries[c.candidate_id]['unverified_creation']
                        )
                    )
                    and (summaries[c.candidate_id]['coverage_score'] > 0
                         or summaries[c.candidate_id]['first_entry']
                         or summaries[c.candidate_id]['unreached_navigation']
                         or summaries[c.candidate_id]['container_creation']
                         or summaries[c.candidate_id]['open_form_submit']
                         or summaries[c.candidate_id]['unverified_creation']
                         or summaries[c.candidate_id]['low_visit_cluster'])
                )
                fresh_destination = self._destination_has_fresh_work(current, page, stagnant, clusters)
                if fresh_destination:
                    candidates = tuple(
                        c for c in candidates
                        if summaries[c.candidate_id]['route_actions'] == 0
                        and (not is_navigation_function(c.function)
                             or summaries[c.candidate_id]['first_entry']
                             or summaries[c.candidate_id]['unreached_navigation'])
                    )
                elif not candidates and self._guidance_budget.events_left >= 12:
                    candidates = self._extended_chain_candidates(chain_pool, summaries)
                high_impact = tuple(
                    c for c in candidates
                    if (summaries[c.candidate_id]['coverage_score'] > 0
                        or summaries[c.candidate_id]['first_entry']
                        or summaries[c.candidate_id]['unreached_navigation']
                        or summaries[c.candidate_id]['container_creation']
                        or summaries[c.candidate_id]['open_form_submit']
                        or summaries[c.candidate_id]['unverified_creation'])
                )
                if high_impact:
                    candidates = high_impact
                if not candidates:
                    if (self.state is None and self._guidance_pending is None
                            and self._guidance_budget.events_left >= 10
                            and page is not None and current_state_id is not None
                            and len(self._window_live_fallback_states) < 2
                            and page.state_id not in self._window_live_fallback_states):
                        fallback = self._activate_live_frontier(current, page, current_state_id, allow_transit=True)
                        if fallback is not None:
                            return fallback
                    self.write('Planner', 'window_chain_skipped', reason=(
                        'fresh_destination_preserved' if fresh_destination else 'no_eligible_chain_candidates'))
                    return None
            coverage_candidate_count = sum(summaries[c.candidate_id]['coverage_score'] > 0
                                           for c in candidates)
            first_entry_candidate_count = sum(summaries[c.candidate_id]['first_entry']
                                              for c in candidates)
            summaries = guidance_shortlist(
                candidates, summaries, stagnant=bool(stagnant),
                prefer_current_page=bool(retry),
            )
            candidates = tuple(c for c, _ in summaries)
        self.canary_fired = self.canary
        trigger = ('window_chain' if chain else 'guidance_retry' if retry
                   else 'canary_trigger' if self.canary else 'low_growth')
        self.write('Policy', trigger, retry_reason=retry_reason,
                   stagnant_clusters=sorted(stagnant),
                   candidate_count=len(candidates), grounded_candidate_count=grounded_count,
                   guidance_candidate_count=len(pool.functions),
                   deduplicated_candidate_count=deduplicated_count,
                   coverage_candidate_count=coverage_candidate_count,
                   first_entry_candidate_count=first_entry_candidate_count,
                   deferred_candidates=deferred,
                   route_rejections=route_rejections,
                   duplicate_candidates=[{'discarded_candidate_id': discarded.candidate_id,
                                          'kept_candidate_id': kept.candidate_id}
                                         for discarded, kept in duplicates],
                   rejected_candidates=[asdict(item) for item in pool.rejected])
        if ambiguous_ids:
            self.write('Planner', 'selection_rejected', reason='duplicate_candidate_ids')
            return None
        if compact and not chain and not self._window_live_fallback_used and page is not None:
            needs_fallback = (not candidates if not retry else not any(
                summary['current_page'] and not summary['goal_verified']
                and not summary['dismiss_action'] and not summary['scroll_only']
                for _, summary in summaries))
            if needs_fallback and current_state_id is not None:
                fallback = self._activate_live_frontier(current, page, current_state_id)
                if fallback is not None:
                    return fallback
        if not candidates:
            only_historical_noops = route_rejections and all(
                entry['reason'] == _HISTORICAL_NAVIGATION_NOOP for entry in route_rejections)
            self.write('Planner', 'selection_empty', reason=(
                'all_bound_candidates_already_satisfied' if deduplicated_count else
                'all_bound_historical_navigation_noop' if only_historical_noops and not deferred else
                'no_current_route_candidates' if route_rejections else
                'bound_candidates_deferred' if deferred else 'no_bound_function_candidates'))
            self.canary_finished = self.canary
            return None
        if compact:
            return self._choose_guidance(summaries, evidence, chain=chain, prefer_current_page=bool(retry))
        selector = self.selector
        if self.canary and getattr(utg, 'last_state', None) is not None:
            selector = ModelGoalSelector(self.selector.backend, selection_hint=(
                self.selector.selection_hint + f' Current UTG state ID: {utg.last_state.get_id()}.'))
        selected = selector.select(self.run_id, candidates, Budget(),
                                   f'{self.run_id}:{uuid4().hex}')
        if selected.selection is None and selected.validation_error:
            self.write('Planner', 'plan_rejected', request_id=selected.request_id,
                       reason=selected.validation_error)
            repair = ModelGoalSelector(selector.backend, selection_hint=(
                selector.selection_hint + ' Previous plan rejected: ' + selected.validation_error
                + '. Return a corrected plan using the original function target.'))
            selected = repair.select(self.run_id, candidates, selected.budget,
                                     f'{self.run_id}:{uuid4().hex}')
        if selected.selection is None:
            self.write('Planner', 'selection_rejected', reason=selected.error,
                       request_id=selected.request_id, validation_error=selected.validation_error)
            self.canary_finished = self.canary
            return None
        self._activate_goal(selected)
        return selected.selection.candidate

    @staticmethod
    def _extended_chain_candidates(candidates, summaries):
        high_impact = ('first_entry', 'unreached_navigation', 'container_creation', 'open_form_submit')
        excluded = ('external_risk', 'dismiss_action', 'scroll_only', 'route_failed_cluster',
                    'stale_ephemeral_anchor', 'anchor_missing_state', 'anchor_missing_cluster')
        return tuple(candidate for candidate in candidates
                     if ((summary := summaries[candidate.candidate_id])['route_actions'] <= 5
                         or (summary['route_actions'] <= 10 and summary['structural_hub']
                             and (summary['first_entry'] or summary['unreached_navigation'])))
                     and any(summary[key] for key in high_impact)
                     and not any(summary.get(key) for key in excluded))

    def _destination_has_fresh_work(self, current, page, stagnant, clusters):
        """Preserve newly unlocked low-visit subtrees that still have live untried clicks."""
        if current is None or page is None or not self._belongs(current):
            return False
        cluster_id = self._observed_cluster_id(current, clusters)
        if (cluster_id is None or cluster_id in stagnant
                or cluster_id in self._frontier_exhausted_hubs):
            return False
        if cluster_state_counts(self.utg, clusters).get(cluster_id, 0) > 3:
            return False
        return bool(live_follow_up_actions(current, page, self.utg, self._attempted_follow_ups))

    def _observed_cluster_id(self, current, clusters=None):
        if current is None:
            return None
        current_id = getattr(current, 'state_str', None)
        for group in (clusters or (), getattr(self.utg, 'clusters', ()) or ()):
            for cluster in group:
                get_id = getattr(cluster, 'get_id', None)
                get_states = getattr(cluster, 'get_states', None)
                if not callable(get_id) or not callable(get_states):
                    continue
                states = get_states() or ()
                if any(state is current or (current_id and getattr(state, 'state_str', None) == current_id)
                       for state in states):
                    return str(get_id())
        if callable(getattr(current, 'get_cluster', None)):
            cluster = current.get_cluster()
            if cluster is not None and callable(getattr(cluster, 'get_id', None)):
                return str(cluster.get_id())
        return None

    def _record_observed_novelty(self, state, page):
        if page is None or not self._belongs(state):
            return False
        activity = state.foreground_activity
        structure = getattr(state, 'structure_str', None)
        resources = {widget.resource_id for widget in page.widgets
                     if widget.resource_id and widget.resource_id.partition(':')[0] == self.app.package_name}
        novel = bool(activity not in self._frontier_seen_activities
                     or (structure and structure not in self._frontier_seen_structures)
                     or page.state_id not in self._frontier_seen_states
                     or resources - self._frontier_seen_resources)
        self._frontier_seen_activities.add(activity)
        if structure:
            self._frontier_seen_structures.add(structure)
        self._frontier_seen_states.add(page.state_id)
        self._frontier_seen_resources.update(resources)
        return novel

    def _activate_live_frontier(self, state, page, state_id, *, allow_transit=True):
        budget = self._guidance_budget
        if budget.events_left <= 0:
            return None
        actions = discover_frontier_actions(
            state, page, self.utg, self._attempted_follow_ups, allow_search=budget.model_calls_left > 0,
            allow_transit=allow_transit, exhausted_hubs=self._frontier_exhausted_hubs,
        )
        actions = tuple(action for action in self._screened_frontier_actions(actions, state, page)
                        if not action.external_risk)
        if not actions:
            return None
        top = actions[0]
        cluster = self._observed_cluster_id(state) or str(state_id)
        candidate = GoalCandidate(
            self.run_id, f'live-frontier-{state_id}', str(state_id),
            f"explore live screen '{top.label or top.category}'", f'states/state_{state_id}.json',
            cluster, page.widgets, top.widget_id,
        )
        request_id = f'{self.run_id}:{uuid4().hex}'
        frozen = FrozenGoal(
            GoalSpec(f'{request_id}:{candidate.candidate_id}', candidate.function, (self._frontier_step(top),)),
            candidate, request_id,
        )
        self._activate_goal(GoalSelectionOutcome(budget, frozen))
        self._live_frontier_action = top
        self._window_live_fallback_used = True
        self._window_live_fallback_states.add(page.state_id)
        self.write('Planner', 'live_frontier_fallback_activated', state_id=str(state_id),
                   live_action_count=len(actions))
        return candidate

    def _live_same_cluster_click_matches(self, candidate, current_state, page, sources_by_id, clusters=None):
        if (page is None or not self._belongs(current_state) or candidate.run_id != page.run_id
                or is_navigation_function(candidate.function)
                or bound_single_step(candidate) != f'click:{candidate.target_widget_id}'):
            return False
        source = sources_by_id.get(candidate.candidate_id)
        source_state = getattr(source, 'state', None)
        if getattr(source_state, 'foreground_activity', None) != current_state.foreground_activity:
            return False
        current_cluster = self._observed_cluster_id(current_state, clusters)
        if current_cluster is None or current_cluster != candidate.target_cluster_id:
            return False
        widget = next((widget for widget in page.widgets if widget.widget_id == candidate.target_widget_id), None)
        if (widget is None or not widget.resource_id
                or not widget.resource_id.startswith(f'{self.app.package_name}:id/')):
            return False
        return (sum(view.get('resource_id') == widget.resource_id
                    for view in current_state.views if view.get('visible')) == 1
                and not is_commit_control(widget, candidate.function)
                and not dismiss_action(candidate.function, widget.resource_id)
                and anchor_problem(candidate, page, ((ActionKind.CLICK, candidate.target_widget_id),)) is None)

    def _rank_guidance(self, candidates, page, current_id, costs, source_ranks, evidence, current=None,
                       stagnant=None, *, sources=(), clusters=None):
        if stagnant is None:
            stagnant = stagnant_clusters(self.utg)
        all_clusters = clusters if clusters is not None else getattr(self.utg, 'clusters', ())
        sources_by_id = {source.candidate_id: source for source in sources}
        self._last_sources_by_id = sources_by_id
        cluster_counts = cluster_state_counts(self.utg, clusters)
        unreachable_states = post_restart_unreachable_states(
            self.utg, self._restart_landing_states, self.app.package_name, clusters=all_clusters,
            current_state_str=getattr(current, 'state_str', None) if self._belongs(current) else None,
        )
        summaries, ranked, rejected = {}, [], []
        active_overlay = _has_active_overlay(page)
        try:
            controls = live_navigation_controls(current, page) if not active_overlay else frozenset()
        except (OSError, ValueError):
            controls = frozenset()
        for candidate in candidates:
            rank = source_ranks[candidate.candidate_id]
            state_id = int(candidate.state_id)
            present = page is not None and (
                state_id == current_id or (not active_overlay and live_navigation_matches(candidate, page, controls))
                or self._live_same_cluster_click_matches(candidate, current, page, sources_by_id, clusters=all_clusters)
            )
            step = bound_single_step(candidate) if present else None
            operations = (step_binding(step),) if step else ()
            problem = anchor_problem(candidate, page, operations) if present else None
            cost = 0 if present else costs.get(state_id)
            value = evidence.get(candidate.candidate_id, GuidanceEvidence())
            navigation_key = navigation_action_key(candidate)
            key = navigation_key or candidate_origin(candidate)
            if not present and value.historical_navigation_noop:
                problem = _HISTORICAL_NAVIGATION_NOOP
            if key in self._guidance_excluded or verification_key(candidate) in self._guidance_excluded:
                problem = 'failed_in_guidance'
            if problem or cost is None:
                rejected.append({'candidate_id': candidate.candidate_id,
                                 'reason': problem or 'no_known_utg_path'})
                continue
            anchor = next(w for w in candidate.widgets if w.widget_id == candidate.target_widget_id)
            source = sources_by_id.get(candidate.candidate_id)
            target_state = getattr(source, 'state', None)
            target_activity = getattr(target_state if target_state is not None else
                                      (current if present else None), 'foreground_activity', None)
            entity = creation_entity(candidate.function)
            submit_entity = form_submit_entity(candidate.function, candidate.widgets, candidate.target_widget_id)
            follow_up = value.follow_up_actions
            widget_control = ('wid', target_activity, anchor.widget_id)
            verified = (
                verification_key(candidate) in self._verified_functions
                or (navigation_key is not None and candidate.navigation_identity is not None
                    and stable_navigation_identity(candidate.navigation_identity)
                    in self._verified_navigation_identities)
                or (navigation_key is not None and (
                    self._navigation_dispatch_counts[navigation_key] >= 2
                    or (self._navigation_dispatch_counts[navigation_key] >= 1
                        and candidate.target_cluster_id in self._frontier_exhausted_hubs)
                ))
            )
            if (not verified and not follow_up and target_activity
                    and widget_control in self._verified_widget_controls
                    and bound_single_step(candidate) == f'click:{anchor.widget_id}'
                    and not is_container_entity(entity or '')
                    and all(not item or item in self._verified_entities for item in (entity, submit_entity))):
                verified = True
            recent_route_failure = not present and key in self._recent_failed_guidance_routes
            failed_cluster_count = self._route_failed_clusters.get(candidate.target_cluster_id)
            source_state_str = getattr(getattr(source, 'state', None), 'state_str', None)
            unreachable_after_restart = bool(not present and source_state_str and source_state_str in unreachable_states)
            origin_degree_limit = self._route_failed_origins.get(candidate_origin(candidate))
            current_origin_degree = (
                self._origin_in_degree(candidate, source)
                if not present and origin_degree_limit is not None else None
            )
            unrecovered_failed_origin = bool(
                not present and origin_degree_limit is not None
                and (current_origin_degree is None or current_origin_degree <= origin_degree_limit)
            )
            route_failed_cluster = bool(
                unreachable_after_restart
                or unrecovered_failed_origin
                or (not present and failed_cluster_count is not None
                    and cluster_counts.get(candidate.target_cluster_id, 0) <= failed_cluster_count)
            )
            is_dismiss = dismiss_action(candidate.function, anchor.resource_id)
            known_external_exit = (
                key in self._external_exit_controls
                or candidate_origin(candidate) in self._external_exit_controls
                or verification_key(candidate) in self._external_exit_controls
                or self._known_external_widget(target_activity, anchor)
            )
            external_risk = known_external_exit or is_external_risk_control(
                anchor.resource_id, candidate.function, anchor.text)
            non_pass_attempted = (not is_navigation_function(candidate.function)
                                  and candidate_origin(candidate) in self._non_pass_attempted_origins)
            deprioritized = (
                verified or recent_route_failure or route_failed_cluster or non_pass_attempted or known_external_exit
            )
            priority = value.priority(deprioritized)
            unvisited_module = bool(target_activity and target_activity not in self._frontier_seen_activities)
            saturated_hub = bool(candidate.target_cluster_id
                                 and self._frontier_hub_visits[candidate.target_cluster_id] >= 2)
            score = 0 if (deprioritized or is_dismiss) else len(follow_up) / effective_route_cost(cost)
            if unvisited_module:
                score *= 1.25
            if saturated_hub:
                score *= 0.5
            if external_risk:
                score *= 0.25
            first_entry = bool(navigation_key and not deprioritized and not is_dismiss
                               and value.anchor_history == 'untried')
            nav_exempt = is_navigation_function(candidate.function) and candidate.navigation_identity is not None
            missing_state_count = self._persistent_missing_states.get(candidate.state_id)
            persistent_missing_state = (
                missing_state_count is not None
                and cluster_counts.get(candidate.target_cluster_id, 0) <= missing_state_count
            )
            anchor_missing_state = bool(
                not present and not nav_exempt
                and (candidate.state_id in self._guidance_missing_anchor_states or persistent_missing_state)
            )
            anchor_missing_cluster = anchor_missing_state or (
                not present and not nav_exempt
                and candidate.target_cluster_id in self._guidance_missing_anchor_clusters
            )
            stale_anchor = bool(
                not present and stale_ephemeral_anchor(
                    candidate, sources_by_id.get(candidate.candidate_id), all_clusters)
            )
            scroll_only = bool(
                anchor.allowed_actions
                and all(kind.value.startswith('SWIPE_') for kind in anchor.allowed_actions)
            )
            in_stagnant = candidate.target_cluster_id in stagnant
            open_form_submit = bool(
                submit_entity and submit_entity not in self._verified_entities
                and not deprioritized and not is_dismiss and not scroll_only
                and not stale_anchor and not anchor_missing_state
            )
            unverified_creation = bool(
                entity and entity not in self._verified_entities
                and not deprioritized and not is_dismiss and not scroll_only
                and not stale_anchor and not anchor_missing_state
            )
            container_creation = bool(unverified_creation and is_container_entity(entity))
            visits = cluster_counts.get(candidate.target_cluster_id)
            low_visit = bool(
                visits is not None and visits <= 3
                and not is_navigation_function(candidate.function)
                and not in_stagnant and not is_dismiss and not scroll_only
                and not stale_anchor and not anchor_missing_state and not anchor_missing_cluster
                and priority <= 1
            )
            summaries[candidate.candidate_id] = {
                'candidate_id': candidate.candidate_id, 'function': candidate.function[:240],
                'source_rank': rank, 'route_actions': cost, 'current_page': present,
                'anchor_history': value.anchor_history, 'goal_verified': verified,
                'cross_state_history': value.cross_state_history,
                'navigation_success_origins': value.navigation_success_origins,
                'navigation_no_transition_origins': value.navigation_no_transition_origins,
                'untried_destination_actions': value.untried_destination_actions,
                'exploration_priority': priority,
                'recent_route_failure': recent_route_failure,
                'route_failed_cluster': route_failed_cluster,
                'coverage_score': score,
                'unvisited_module': unvisited_module,
                'saturated_hub': saturated_hub,
                'external_risk': external_risk,
                'structural_hub': is_structural_hub_control(anchor.resource_id, candidate.function, anchor.text),
                'first_entry': first_entry,
                'in_stagnant_cluster': in_stagnant,
                'unreached_navigation': bool(navigation_key and not deprioritized and not is_dismiss
                                             and value.anchor_history == 'attempted'
                                             and value.navigation_success_origins == 0
                                             and value.untried_destination_actions is None),
                'anchor_missing_cluster': anchor_missing_cluster,
                'anchor_missing_state': anchor_missing_state,
                'stale_ephemeral_anchor': stale_anchor,
                'low_visit_cluster': low_visit,
                'scroll_only': scroll_only,
                'dismiss_action': is_dismiss,
                'open_form_submit': open_form_submit,
                'unverified_creation': unverified_creation,
                'container_creation': container_creation,
                'follow_up_actions': [{'kind': action.kind.value, 'resource_id': action.resource_id,
                                       'label': action.label} for action in follow_up],
                'anchor': {'id': anchor.widget_id, 'type': anchor.widget_type,
                           'text': anchor.text[:120], 'resource_id': anchor.resource_id,
                           'supported_actions': [kind.value for kind in anchor.allowed_actions]},
            }
            ranked.append((-score, priority, cost, rank, candidate))
        return tuple(candidate for _, _, _, _, candidate in sorted(ranked)), summaries, rejected

    def _choose_guidance(self, summaries, evidence, *, chain=False, prefer_current_page=False):
        choice = self.selector.choose_guidance(self.run_id, summaries, self._guidance_budget,
                                               f'{self.run_id}:{uuid4().hex}',
                                               prefer_current_page=prefer_current_page)
        if choice.candidate is None and choice.timed_out and choice.budget.model_calls_left > 0:
            self.write('Planner', 'guidance_choice_timeout_retry', reason=choice.error,
                       request_id=choice.request_id)
            choice = self.selector.choose_guidance(self.run_id, summaries, choice.budget,
                                                   f'{self.run_id}:{uuid4().hex}',
                                                   prefer_current_page=prefer_current_page)
        if choice.candidate is None:
            retryable = choice.budget != self._guidance_budget
            self._guidance_budget = choice.budget
            if chain:
                self.write('Planner', 'window_chain_skipped', reason=choice.error,
                           request_id=choice.request_id)
            elif retryable and not self._guidance_retry_used:
                self._guidance_retry_reason = 'selection_failed'
                self.write('Planner', 'guidance_choice_rejected', reason=choice.error,
                           request_id=choice.request_id)
            else:
                self.write('Planner', 'selection_rejected', reason=choice.error,
                           request_id=choice.request_id)
            return None
        self._frontier_planner_paused = False
        self._guidance_budget = choice.budget
        if chain:
            self.write('Planner', 'window_chain_started', candidate_id=choice.candidate.candidate_id,
                       function=choice.candidate.function, request_id=choice.request_id)
        self._guidance_pending, self.candidate = choice, choice.candidate
        self._follow_up_options = ()
        selected_summary = next(summary for candidate, summary in summaries
                                if candidate.candidate_id == choice.candidate.candidate_id)
        preview_contract = None
        if choice.candidate.target_widget_id is not None:
            try:
                preview_contract = freeze_goal_contract(
                    choice.candidate, choice.goal_id,
                    PageSnapshot(self.run_id, 0, choice.candidate.state_id, choice.candidate.widgets),
                )
            except ValueError:
                preview_contract = None
        follow_up_goal = (is_navigation_function(choice.candidate.function)
                          or (preview_contract is not None
                              and preview_contract.kind in {'open_view', 'tutorial_list'}))
        if follow_up_goal and selected_summary['coverage_score'] > 0:
            selected_evidence = evidence[choice.candidate.candidate_id]
            self._follow_up_options = tuple(item for item in selected_evidence.follow_up_actions
                                            if item.kind == ActionKind.CLICK
                                            and item.widget_id != choice.candidate.target_widget_id)
        step = bound_single_step(choice.candidate)
        if step is None:
            self.write('Planner', 'goal_selected', source=choice.source(), steps=(),
                       planning='at_arrival')
        else:
            frozen = self.selector._freeze((choice.candidate,),
                                           {'candidate_id': choice.candidate.candidate_id,
                                            'subgoals': [step]}, choice.request_id)
            self._activate_goal(GoalSelectionOutcome(choice.budget, frozen))
        return choice.candidate

    def _activate_goal(self, selected, *, trace_event='goal_selected', **details):
        self.state = selected.create_state(self.version)
        self.candidate = selected.selection.candidate
        self._guidance_pending = None
        self.goal_contract = None
        self.filter_progress = None
        self.creation_progress = None
        self.reactive_form_progress = None
        self._reactive_form_parent_goal_id = None
        self._goal_dispatched = False
        self._goal_novelty = False
        self._live_frontier_action = None
        self._planned_form_passed = False
        self.visual_evidence = None
        self.canary_goals += 1
        self.passed = []
        self.goal_observations = ()
        self.write('Planner', trace_event, source=dict(self.state.goal_source),
                   steps=self.state.subgoals, **details)

    def claim_guidance_retry(self):
        if self._guidance_retry_reason and not self._guidance_retry_used and not self.uncertain_write:
            self._guidance_retry_used = True
            return True
        return False

    def claim_window_chain(self):
        if (self._guidance_budget is None
                or self.uncertain_write
                or self._window_chain_pending
                or self._frontier_session is not None
                or not (self._window_last_goal_passed or self._window_dispatched_any)
                or self._window_goals_completed >= MAX_WINDOW_GOALS
                or self._window_zero_novelty_goals >= 2
                or self._guidance_retry_reason is not None
                or self._guidance_budget.events_left < 6
                or self._guidance_budget.model_calls_left < 2):
            return False
        self._window_chain_pending = True
        return True

    def _available_candidates(self, candidates, page):
        ready, deferred = [], []
        for candidate in candidates:
            origin = candidate_origin(candidate)
            prior = self._unavailable_targets.get(origin)
            if prior is not None:
                reason, operations = prior
                if page is None or anchor_problem(candidate, page, operations):
                    deferred.append({'candidate_id': candidate.candidate_id, 'reason': reason})
                    continue
                self._unavailable_targets.pop(origin)
            ready.append(candidate)
        return tuple(ready), deferred

    def arrival_problem(self, device_state):
        if self.candidate is None or (self.state is None and self._guidance_pending is None):
            return 'goal_not_selected'
        if not self._belongs(device_state):
            return 'foreground_outside_test_app'
        try:
            version = self.state.state_version if self.state else self.version
            page = snapshot_from_device(self.run_id, version, device_state)
        except (OSError, ValueError):
            return 'navigation_observation_unavailable'
        if self.state is None:
            return anchor_problem(self.candidate, page, ())
        return arrival_problem(self.candidate, page, self.state.subgoals)

    def live_navigation_available(self, device_state):
        """Confirm the selected original navigation is actionable on this live page."""
        if self.candidate is None or self.uncertain_write or not self._belongs(device_state):
            return False
        try:
            version = self.state.state_version if self.state else self.version
            page = snapshot_from_device(self.run_id, version, device_state)
            allow_navigation = not _has_active_overlay(page) or self.candidate.state_id == str(device_state.get_id())
            navigation_matches = allow_navigation and live_navigation_matches(
                self.candidate, page, live_navigation_controls(device_state, page))
        except (OSError, ValueError):
            return False
        return ((navigation_matches
                 or self._live_same_cluster_click_matches(self.candidate, device_state, page, self._last_sources_by_id))
                and not candidate_is_already_satisfied(self.candidate, page))

    def block_navigation(self, reason):
        if self.candidate is not None:
            origin = candidate_origin(self.candidate)
            if reason.startswith('goal_anchor_'):
                steps = self.state.subgoals if self.state else ()
                self._unavailable_targets[origin] = (reason, tuple(step_binding(step) for step in steps))
            if (self._guidance_budget is not None and
                    (self.state is None or not self.state.observed_action_ids)):
                self._guidance_budget = self.state.budget if self.state else self._guidance_budget
                key = navigation_action_key(self.candidate) or origin
                self._guidance_excluded |= {key}
                if reason == 'goal_anchor_missing':
                    state_id = self.candidate.state_id
                    cluster_id = self.candidate.target_cluster_id
                    self._guidance_missing_anchor_states |= {state_id}
                    self._guidance_missing_anchor_clusters |= {cluster_id}
                    known_count = cluster_state_counts(self.utg).get(cluster_id, 0)
                    self._persistent_missing_states[state_id] = max(
                        self._persistent_missing_states.get(state_id, 0), known_count)
                    self._cluster_anchor_missing_counts[cluster_id] += 1
                    if known_count > 0 and self._cluster_anchor_missing_counts[cluster_id] >= 2:
                        self._route_failed_clusters[cluster_id] = max(
                            self._route_failed_clusters.get(cluster_id, 0), known_count)
                if reason == 'utg_paths_exhausted':
                    self._failed_guidance_routes |= {key}
                    cluster_counts = cluster_state_counts(self.utg)
                    known_count = cluster_counts.get(self.candidate.target_cluster_id, 0)
                    if known_count > 0:
                        self._route_failed_clusters[self.candidate.target_cluster_id] = max(
                            self._route_failed_clusters.get(self.candidate.target_cluster_id, 0),
                            known_count,
                        )
                    origin_key = candidate_origin(self.candidate)
                    origin_degree = self._origin_in_degree(self.candidate)
                    if origin_degree is not None:
                        previous_degree = self._route_failed_origins.get(origin_key)
                        self._route_failed_origins[origin_key] = (
                            max(previous_degree, origin_degree) if previous_degree is not None else origin_degree
                        )
                    landing = getattr(self.utg, 'last_state', None)
                    landing_str = getattr(landing, 'state_str', None)
                    if self._belongs(landing) and isinstance(landing_str, str) and landing_str:
                        self._restart_landing_states.add(landing_str)
                self._guidance_retry_reason = reason
        self.finish('BLOCKED', reason, mark_attempted=False)

    def _origin_in_degree(self, candidate, source=None):
        """Return the incoming edge count for candidate's origin state in UTG, if known."""
        graph = getattr(self.utg, 'G', None)
        if graph is None or not hasattr(graph, 'in_degree'):
            return None
        source_state_str = getattr(getattr(source, 'state', None), 'state_str', None)
        if isinstance(source_state_str, str) and source_state_str in graph:
            return int(graph.in_degree(source_state_str))
        try:
            target_state_id = int(candidate.state_id)
        except (TypeError, ValueError):
            return None
        for node, data in graph.nodes(data=True):
            state = data.get('state') if isinstance(data, dict) else None
            get_id = getattr(state, 'get_id', None)
            if callable(get_id) and get_id() == target_state_id:
                return int(graph.in_degree(node))
        return None

    def plan_arrival_bridge(self, device_state):
        if (self.candidate is None or self.uncertain_write or not self._belongs(device_state)
                or self._arrival_bridge_steps >= MAX_ARRIVAL_BRIDGE_STEPS):
            return None
        version = self.state.state_version if self.state else self.version
        try:
            snapshot = snapshot_from_device(self.run_id, version, device_state)
        except (OSError, ValueError):
            return None
        budget = (self._guidance_budget if self._guidance_budget is not None
                  else self.state.budget if self.state is not None else Budget())
        if budget.model_calls_left <= 0:
            return None
        source_overview = ''
        for cluster in getattr(self.utg, 'clusters', ()) or ():
            if callable(getattr(cluster, 'get_id', None)) and str(cluster.get_id()) == self.candidate.target_cluster_id:
                if callable(getattr(cluster, 'to_json', None)):
                    data = cluster.to_json(reanalysis=False)
                    if isinstance(data, dict) and isinstance(data.get('Overview'), str):
                        source_overview = data['Overview']
                break
        attempted = tuple(sorted(self._arrival_bridge_attempted))
        outcome = self.arrival_bridge_planner.plan(
            self.run_id, snapshot, self.candidate, budget, f'{self.run_id}:{uuid4().hex}:bridge',
            source_overview=source_overview, attempted_steps=attempted,
        )
        if outcome.budget is not None:
            budget = outcome.budget
        if outcome.action is None and outcome.timed_out and budget.model_calls_left > 0:
            self.write('Planner', 'arrival_bridge_timeout_retry', reason=outcome.error,
                       request_id=outcome.request_id)
            outcome = self.arrival_bridge_planner.plan(
                self.run_id, snapshot, self.candidate, budget, f'{self.run_id}:{uuid4().hex}:bridge',
                source_overview=source_overview, attempted_steps=attempted,
            )
            if outcome.budget is not None:
                budget = outcome.budget
        if self._guidance_budget is not None:
            self._guidance_budget = budget
        if self.state is not None:
            self.state = self.state._updated(budget=budget)
        if outcome.action is None:
            return None
        try:
            kind, widget_id = step_binding(outcome.action)
            action = ActionProposal(f'{self.run_id}:bridge:{self._arrival_bridge_steps + 1}',
                                    kind, widget_id, snapshot.state_version)
            transient = create_goal_state(
                self.run_id, GoalSpec(self.candidate.candidate_id, self.candidate.function, (outcome.action,)),
                snapshot.state_version, budget,
            ).with_pending_action(action)
            event = bind_event(action, device_state, snapshot, transient)
        except (ValueError, KeyError, OccludedActionError):
            self._arrival_bridge_attempted |= {outcome.action}
            return None
        self._arrival_bridge_steps += 1
        self._arrival_bridge_attempted |= {outcome.action}
        self.write('Planner', 'arrival_bridge_planned', action=outcome.action,
                   bridge_step=self._arrival_bridge_steps, request_id=outcome.request_id)
        return event

    def finish(self, status, reason, *, mark_attempted=True, evidence_ref=None, keep_frontier=False):
        if self._guidance_budget is not None and self.state is not None:
            self._guidance_budget = self.state.budget
        if self._reactive_form_parent_goal_id is not None:
            action = self.state.last_action if self.state is not None else None
            self.write('Oracle', 'reactive_form_finished', status=status, reason=reason,
                       action_id=action.action_id if action is not None else None,
                       evidence_ref=evidence_ref)
            self._reactive_form_parent_goal_id = None
        elif self._active_follow_up is not None:
            action = self.state.last_action if self.state is not None else None
            self.write('Oracle', 'follow_up_finished', status=status, reason=reason,
                       action_id=action.action_id if action is not None else None,
                       evidence_ref=evidence_ref)
            self._active_follow_up = None
        else:
            self._finish_function(status, reason, mark_attempted)
        if not keep_frontier:
            self._stop_frontier(reason)
        self._follow_up_options = ()
        self._arrival_bridge_steps = 0
        self._arrival_bridge_attempted = frozenset()
        self.state, self.pending, self.feedback = None, None, None
        self._guidance_pending = None
        self._dispatch_block = None
        self._before_activity = None
        self._before_structure = None
        self.candidate, self.goal_contract = None, None
        self.filter_progress, self.creation_progress = None, None
        self.reactive_form_progress, self.visual_evidence = None, None
        self._planned_form_passed = False
        self._live_frontier_action = None
        self.goal_observations = ()
        self.canary_finished = self.canary and self.canary_goals >= self.max_canary_goals
        if self.canary and not self.canary_finished:
            self.canary_fired = False

    def _finish_function(self, status, reason, mark_attempted):
        if status == 'PASS' and (self.state is None or self.state.status != GoalStatus.PASS):
            raise ValueError('Goal PASS requires a verified goal assessment')
        if (status == 'PASS' and self._before_activity and self._live_frontier_action is not None
                and self._live_frontier_action.kind == ActionKind.CLICK):
            self._verified_widget_controls.add(
                ('wid', self._before_activity, self._live_frontier_action.widget_id))
        if status == 'PASS' and self.candidate is not None:
            if (self._before_activity
                    and self.state.subgoals == (f'click:{self.candidate.target_widget_id}',)):
                self._verified_widget_controls.add(
                    ('wid', self._before_activity, self.candidate.target_widget_id))
            self._non_pass_attempted_origins.discard(candidate_origin(self.candidate))
            self._verified_functions |= {verification_key(self.candidate)}
            if (navigation_action_key(self.candidate) is not None
                    and self.candidate.navigation_identity is not None):
                self._verified_navigation_identities.add(
                    stable_navigation_identity(self.candidate.navigation_identity)
                )
            if (self.creation_progress is not None or self.reactive_form_progress is not None
                    or self._planned_form_passed):
                entity = (creation_entity(self.candidate.function)
                          or form_submit_entity(self.candidate.function, self.candidate.widgets,
                                                self.candidate.target_widget_id))
                if entity:
                    was_new = entity not in self._verified_entities
                    self._verified_entities.add(entity)
                    if was_new and is_container_entity(entity):
                        self._frontier_exhausted_hubs.clear()
                        self._frontier_hub_visits.clear()
                        self._attempted_follow_ups = frozenset(
                            identity for identity in self._attempted_follow_ups if not _is_launcher_identity(identity))
                        self.write('Planner', 'container_entity_unlocked_hubs', entity=entity)
            if self._guidance_budget is not None:
                self._guidance_excluded |= {verification_key(self.candidate)}
        if self._guidance_budget is not None:
            if (self.candidate is not None and self._live_frontier_action is None
                    and mark_attempted and status in {'FAIL', 'UNKNOWN'}):
                origin = candidate_origin(self.candidate)
                self._window_failed_candidates |= {
                    verification_key(self.candidate), origin,
                }
                if (not is_navigation_function(self.candidate.function)
                        and (self._goal_dispatched or (self.state is not None and self.state.observed_action_ids))):
                    self._non_pass_attempted_origins.add(origin)
            self._window_last_goal_passed = status == 'PASS'
            if self._goal_dispatched or self._window_last_goal_passed:
                self._window_goals_completed += 1
                if not self._goal_novelty:
                    self._window_zero_novelty_goals += 1
        if self.state is not None:
            self.write('Graph', 'goal_finished', status=status, reason=reason)
            source = dict(self.state.goal_source)
            if self.utg is not None and mark_attempted and self._live_frontier_action is None:
                for cluster in self.utg.clusters:
                    if str(cluster.get_id()) == source.get('cluster'):
                        cluster.update_tested_function(source['function'])
                        self.write('Planner', 'function_attempted', cluster_id=source['cluster'],
                                   function=source['function'])
                        break
        elif self._guidance_pending is not None:
            self.write('Graph', 'goal_finished', status=status, reason=reason)

    def _belongs(self, device_state):
        return (device_state is not None
                and (device_state.foreground_activity or '').partition('/')[0] == self.app.package_name)

    def prepare(self, device_state):
        try:
            return self._prepare(device_state)
        except Exception as error:
            self._failed_stage('preparation', error)
            return None

    def _failed_stage(self, stage, error):
        if stage == 'execution callback':
            self.uncertain_write = True
        reason = f'{stage} failed: {type(error).__name__}'
        logging.getLogger('droidbot').error('MAESTRO %s', reason)
        try:
            self.finish('UNKNOWN', reason)
        except Exception as trace_error:
            logging.getLogger('droidbot').error('MAESTRO trace failed: %s', type(trace_error).__name__)
            self.state, self.pending, self.feedback = None, None, None

    def _prepare(self, device_state):
        if self.state is None and self._guidance_pending is None:
            return None
        if not self._belongs(device_state):
            session = self._frontier_session
            if (session is not None and session.pending_rescan and session.external_back_steps < 2
                    and session.backtracks < MAX_BACKTRACKS and session.total_actions < MAX_SUBTREE_ACTIONS
                    and self.state is not None
                    and self.state.goal_id == f'{session.parent_goal_id}:external-rescan'
                    and self.state.budget.events_left > 0 and self._outside_app(device_state)):
                return self._prepare_external_back(device_state)
            self.finish('UNKNOWN', 'Foreground activity is outside the tested app')
            return None
        version = self.state.state_version if self.state else self.version
        snapshot = snapshot_from_device(self.run_id, version, device_state)
        self._record_observed_novelty(device_state, snapshot)
        if self._frontier_session is not None and self._frontier_session.pending_rescan:
            self._frontier_session = replace(
                self._frontier_session, pending_rescan=False, pending_search_enter_widget=None,
                external_back_steps=0,
            )
            self.state = None
            self._route_frontier_result(self._guidance_budget, device_state, snapshot, None)
            if self.state is None:
                return None
        if self._active_follow_up is not None and not self._follow_up_is_live(device_state, snapshot):
            reason = 'The follow-up target or its destination changed before preparation'
            self._recover_follow_up_before_prepare(device_state, snapshot, reason)
            if self.state is None:
                return None
        if (self._live_frontier_action is not None and self.reactive_form_progress is None
                and not self._frontier_action_is_live(device_state, snapshot, self._live_frontier_action)):
            self.finish('BLOCKED', 'The grounded live target changed before preparation', mark_attempted=False)
            return None
        if self.candidate is not None and candidate_is_already_satisfied(self.candidate, snapshot):
            self.write('Planner', 'goal_already_satisfied', candidate_id=self.candidate.candidate_id,
                       function=self.candidate.function, state_id=snapshot.state_id,
                       target_widget_id=self.candidate.target_widget_id, counted_as_success=False)
            self.finish('SKIPPED', 'The navigation goal is already satisfied; no repeated click')
            return None
        if self._guidance_pending is not None and not self._plan_at_arrival(snapshot):
            return None
        if (self.creation_progress is not None
                and not creation_stage_ready(self.creation_progress, self.state, snapshot)):
            self.finish('UNKNOWN', 'The confirmed creation form changed before the planned action')
            return None
        if (self.reactive_form_progress is not None
                and not reactive_form_ready(self.reactive_form_progress, self.state, snapshot)):
            if self._finish_failed_reactive_form(
                    'UNKNOWN', 'The confirmed reactive form changed before the planned action', device_state, snapshot):
                return self._prepare(device_state)
            return None
        if self.candidate is not None and self.goal_contract is None:
            problem = arrival_problem(self.candidate, snapshot, self.state.subgoals)
            if problem:
                self.write('Planner', 'goal_preparation_blocked', reason=problem,
                           target_widget_id=self.candidate.target_widget_id,
                           observed_page=snapshot.state_id)
                self.block_navigation(problem)
                return None
            self.goal_contract = freeze_goal_contract(self.candidate, self.state.goal_id, snapshot)
            self.write('Oracle', 'goal_rule_frozen', contract=asdict(self.goal_contract))
        device = getattr(device_state, 'device', None)
        if device is not None and not getattr(getattr(device, 'droidbot_ime', None), 'connected', False):
            step = self.state.current_subgoal or self.state.subgoals[0]
            transport_constraint = (step, 'ascii_only', 'true')
            if transport_constraint not in self.state.input_constraints:
                self.state = self.state._updated(
                    input_constraints=self.state.input_constraints + (transport_constraint,))
        prior_feedback = self.feedback
        outcome = collaborate_once(self.state, snapshot, self.planner, self.data, feedback=prior_feedback)
        self.feedback = None
        self.state = outcome.state
        step = self.state.current_subgoal or ''
        if (outcome.result.kind != DecisionKind.ACTION and outcome.result.reason == '角色提案未通过校验'
                and step.startswith('generate:') and self.state.budget.model_calls_left > 0):
            widget_id, _, variable_name = step.partition(':')[2].partition('=')
            self.write('Data', 'proposal_repair_retry', step=step, reason=outcome.result.reason)
            repair_feedback = Feedback(
                uuid4().hex, self.run_id, self.state.goal_id,
                self.state.last_action.action_id if self.state.last_action else 'repair',
                self.state.state_version, 'DATA_FAILURE',
                f'Must return action.widget_id={widget_id} and variable.name={variable_name} satisfying constraints',
                ('maestro-trace.jsonl',),
                constraints=getattr(prior_feedback, 'constraints', ()),
            )
            self.state = self.state._updated(status=GoalStatus.ACTIVE)
            # Graph feedback needs a dispatched action. This correction belongs to Data alone.
            repair_data = self.data.with_proposal_feedback(repair_feedback)
            outcome = collaborate_once(self.state, snapshot, self.planner, repair_data)
            self.state = outcome.state
        if outcome.result.kind != DecisionKind.ACTION:
            if self._finish_failed_reactive_form('UNKNOWN', outcome.result.reason, device_state, snapshot):
                return self._prepare(device_state)
            return None
        action = outcome.result.action
        try:
            event = bind_event(action, device_state, snapshot, self.state)
            if self._active_follow_up is None and self._guidance_budget is None:
                self.state = self.state._updated(budget=self.state.budget.consume_model_call())
                rule = self.oracle.propose_rule(action, self.state, snapshot).rule
            else:
                rule = propose_rule(action, self.state, snapshot)
        except Exception as error:
            if self._finish_failed_reactive_form(
                    'UNKNOWN', f'Action or Oracle rejected: {type(error).__name__}', device_state, snapshot):
                return self._prepare(device_state)
            return None
        self.pending = (event, action, rule)
        self.before = snapshot
        self._before_activity = device_state.foreground_activity
        self._before_structure = getattr(device_state, 'structure_str', None)
        # InputManager consumes this callback before sending the event.
        self.write('Data', 'action_proposed', action=asdict(action))
        self.write('Oracle', 'rule_frozen', action_id=action.action_id, rule=asdict(rule))
        return event

    def _outside_app(self, device_state):
        activity = getattr(device_state, 'foreground_activity', None)
        return isinstance(activity, str) and bool(activity.strip()) and not self._belongs(device_state)

    def _prepare_external_back(self, device_state):
        session = self._frontier_session
        action = ActionProposal(f'{self.run_id}:extback:{self.version}', ActionKind.BACK, 'android:back',
                                self.state.state_version)
        self.state = self.state.with_pending_action(action)
        self._guidance_budget = self.state.budget
        self._frontier_session = replace(session, external_back_steps=session.external_back_steps + 1)
        state_id = getattr(device_state, 'state_str', None) or 'external'
        self.before = PageSnapshot(self.run_id, self.state.state_version, state_id, ())
        self._before_activity = device_state.foreground_activity
        event = _key_event_class()(name='BACK')
        rule = propose_rule(action, self.state, self.before)
        self.pending = (event, action, rule)
        self.write('Data', 'action_proposed', action=asdict(action))
        self.write('Oracle', 'rule_frozen', action_id=action.action_id, rule=asdict(rule))
        return event

    def _plan_at_arrival(self, snapshot):
        choice = self._guidance_pending
        problem = anchor_problem(choice.candidate, snapshot, ())
        if problem:
            self.block_navigation(problem)
            return False
        observed = replace(choice.candidate, widgets=snapshot.widgets)
        plan_request_id = f'{choice.request_id}:arrival'
        selected = self.selector.select(self.run_id, (observed,), choice.budget,
                                        plan_request_id, role='planner_stage')
        if selected.selection is None and selected.timed_out and selected.budget.model_calls_left > 0:
            self.write('Planner', 'arrival_plan_timeout_retry', reason=selected.error,
                       request_id=plan_request_id)
            retry_request_id = f'{choice.request_id}:arrival:retry'
            selected = self.selector.select(self.run_id, (observed,), selected.budget,
                                            retry_request_id, role='planner_stage')
            plan_request_id = retry_request_id
        self._guidance_budget = selected.budget
        if selected.selection is None:
            self.write('Planner', 'plan_rejected', reason=selected.error,
                       validation_error=selected.validation_error, request_id=plan_request_id)
            self.block_navigation('arrival_plan_rejected')
            return False
        self._frontier_planner_paused = False
        # Keep the frozen original function and preserve its observation reference.
        frozen = replace(selected.selection, goal=replace(selected.selection.goal, goal_id=choice.goal_id),
                         candidate=choice.candidate, request_id=choice.request_id)
        self._activate_goal(replace(selected, selection=frozen), trace_event='plan_ready',
                            request_id=plan_request_id)
        return True

    def preflight(self, event, fresh):
        if self.pending is None or event is not self.pending[0]:
            return True
        _, action, _ = self.pending
        if self._is_external_recovery_back(action):
            if self._belongs(fresh):
                self._dispatch_block = 'external_back_already_returned'
            return self._outside_app(fresh)
        if not self._belongs(fresh):
            return False
        if action.kind == ActionKind.BACK:
            if self._back_would_overshoot(fresh, fresh.state_str, self.before.state_id):
                self._dispatch_block = 'frontier_back_ancestor_reached'
                return False
            return not self._before_activity or fresh.foreground_activity == self._before_activity
        try:
            if self._active_follow_up is not None:
                snapshot = snapshot_from_device(self.run_id, self.state.state_version, fresh)
                if not self._follow_up_is_live(fresh, snapshot):
                    if self._refresh_follow_up_preflight(action, event, fresh, snapshot):
                        return True
                    self._dispatch_block = 'follow_up_target_changed'
                    self.write('InputManager', 'action_preflight_rejected', action_id=action.action_id,
                               reason=self._dispatch_block, observed_page=fresh.state_str)
                    return False
            if self._live_frontier_action is not None and self.reactive_form_progress is None:
                snapshot = snapshot_from_device(self.run_id, self.state.state_version, fresh)
                if not self._frontier_action_is_live(fresh, snapshot, self._live_frontier_action):
                    self._dispatch_block = 'live_frontier_target_changed'
                    return False
            if self.creation_progress is not None:
                snapshot = snapshot_from_device(self.run_id, self.state.state_version, fresh)
                if not creation_stage_ready(self.creation_progress, self.state, snapshot):
                    self._dispatch_block = 'creation_form_changed'
                    return False
            if self.reactive_form_progress is not None:
                snapshot = snapshot_from_device(self.run_id, self.state.state_version, fresh)
                if not reactive_form_ready(self.reactive_form_progress, self.state, snapshot):
                    self._dispatch_block = 'reactive_form_changed'
                    return False
            # The binding checks page hash and target. Compare coordinates too.
            try:
                rebound = bind_event(action, fresh, self.before, self.state)
            except OccludedActionError:
                raise
            except ValueError:
                return self._refresh_navigation_preflight(action, event, fresh)
            return [view.get('bounds') for view in rebound.get_views()] == [
                view.get('bounds') for view in event.get_views()]
        except OccludedActionError:
            self._dispatch_block = 'action_target_occluded'
            self.write('InputManager', 'action_preflight_rejected', action_id=action.action_id,
                       reason=self._dispatch_block, observed_page=fresh.state_str)
            return False
        except ValueError:
            return False

    def _refresh_follow_up_preflight(self, action, event, fresh, snapshot):
        before = self.before
        session = self._frontier_session
        active = session.active_action if session is not None else None
        if (before is None or before.state_id == snapshot.state_id or active is None
                or not self._before_activity or fresh.foreground_activity != self._before_activity):
            return False
        structure = getattr(fresh, 'structure_str', None)
        if before.widgets == snapshot.widgets and self._before_structure == structure:
            return False
        try:
            planned = before.find_widget(action.widget_id)
            observed = snapshot.find_widget(action.widget_id)
        except KeyError:
            return False
        if (observed.input_occluded or not observed.supports(action.kind)
                or (observed.resource_id, observed.text, observed.widget_type, observed.bounds)
                != (planned.resource_id, planned.text, planned.widget_type, planned.bounds)):
            return False
        if not self._frontier_action_is_live(fresh, snapshot, active):
            active = self._rebind_frontier_family(fresh, snapshot, active, observed)
            if active is None or not self._frontier_action_is_live(fresh, snapshot, active):
                return False
        rebound = bind_event(action, fresh, snapshot, self.state)
        if [view.get('bounds') for view in rebound.get_views()] != [view.get('bounds') for view in event.get_views()]:
            return False
        # Assess the dispatched action against the fresh page rather than the pre-dispatch drift.
        rule = propose_rule(action, self.state, snapshot)
        self.pending = (event, action, rule)
        self.before = snapshot
        self._before_structure = structure
        self._frontier_session = replace(session, active_action=active)
        self._active_follow_up = replace(self._active_follow_up, page_id=snapshot.state_id,
                                         family_action=active.family_action)
        self.write('Oracle', 'rule_frozen', action_id=action.action_id, rule=asdict(rule))
        self.write('InputManager', 'follow_up_preflight_refreshed', action_id=action.action_id,
                   previous_page=before.state_id, observed_page=snapshot.state_id)
        return True

    @staticmethod
    def _rebind_frontier_family(state, page, action, widget):
        family = action.family_action
        if action.kind == ActionKind.SWIPE_UP:
            structure = getattr(state, 'structure_str', None)
            identity = ((family[0], structure, *family[2:]) if len(family) == 5 and structure
                        else (page.state_id, widget.widget_id, action.kind))
            return replace(action, family_action=identity)
        if (action.kind != ActionKind.CLICK or not family
                or dismiss_action(widget.text, widget.resource_id) or dismiss_action(action.label, widget.resource_id)):
            return None
        identity = live_click_identity(state, page, action)
        if identity is None or len(identity) != len(family):
            return None
        structure_index = 2 if family[0] == 'labeled' else 1
        if identity[:structure_index] + identity[structure_index + 1:] != (
                family[:structure_index] + family[structure_index + 1:]):
            return None
        return replace(action, family_action=identity)

    def _refresh_navigation_preflight(self, action, event, fresh):
        before, candidate = self.before, self.candidate
        if (self._active_follow_up is not None or self._live_frontier_action is not None
                or self.creation_progress is not None or self.reactive_form_progress is not None
                or action.kind != ActionKind.CLICK or candidate is None
                or action.widget_id != candidate.target_widget_id or navigation_action_key(candidate) is None
                or before is None or fresh.state_str == before.state_id
                or not self._before_activity or fresh.foreground_activity != self._before_activity):
            return False
        snapshot = snapshot_from_device(self.run_id, before.state_version, fresh)
        if (_has_active_overlay(snapshot) or candidate_is_already_satisfied(candidate, snapshot)
                or not live_navigation_matches(candidate, snapshot, live_navigation_controls(fresh, snapshot))
                or before.find_widget(action.widget_id) != snapshot.find_widget(action.widget_id)):
            return False
        rebound = bind_event(action, fresh, snapshot, self.state)
        if [view.get('bounds') for view in rebound.get_views()] != [view.get('bounds') for view in event.get_views()]:
            return False
        self.before = snapshot
        self.write('InputManager', 'navigation_preflight_refreshed', action_id=action.action_id,
                   previous_page=before.state_id, observed_page=fresh.state_str)
        return True

    def owns_event(self, event):
        return self.pending is not None and event is self.pending[0]

    def on_event_result(self, event, event_log):
        try:
            self._on_event_result(event, event_log)
        except Exception as error:
            self._failed_stage('execution callback', error)

    def _recapture_missing_to_state(self, event_log, action):
        """Retry UI observation when a dispatched action hits a transient blank tree."""
        device = getattr(event_log, 'device', None)
        collect = getattr(device, 'get_current_state', None)
        if not callable(collect):
            return None
        for attempt in range(1, MAX_TO_STATE_RECAPTURES + 1):
            if self._to_state_recapture_delay > 0:
                time.sleep(self._to_state_recapture_delay * attempt)
            try:
                fresh = collect()
            except Exception:
                continue
            if fresh is None:
                continue
            self._save_recaptured_to_state(event_log, fresh)
            self.write('InputManager', 'to_state_recaptured', action_id=action.action_id,
                       attempt=attempt, state_id=getattr(fresh, 'state_str', None))
            return fresh
        return None

    @staticmethod
    def _save_recaptured_to_state(event_log, state):
        event_log.to_state = state
        for saver_name in ('save2dir', 'save_views'):
            saver = getattr(event_log, saver_name, None)
            if callable(saver):
                try:
                    saver()
                except Exception:
                    pass  # The observation can still be checked against the EventLog evidence.

    def _settle_follow_up_progress(self, event_log, device_state):
        collect = getattr(getattr(event_log, 'device', None), 'get_current_state', None)
        if not callable(collect):
            return device_state
        for _ in range(2):
            if not any(view.get('visible') and 'progressbar' in (view.get('class') or '').casefold()
                       for view in getattr(device_state, 'views', ())):
                break
            time.sleep(self._to_state_recapture_delay)
            try:
                fresh = collect()
            except Exception:
                continue
            if not self._belongs(fresh):
                break
            device_state = fresh
            self._save_recaptured_to_state(event_log, fresh)
        return device_state

    def _is_recoverable_missing_to_state(self, action, device_state):
        """Distinguish missing observations from uncertain write outcomes."""
        if device_state is not None:
            return False
        if self._guidance_budget is None or self.state is None or self.before is None:
            return False
        if action.kind not in _READ_ONLY_ACTIONS:
            return False
        if (self.creation_progress is not None or self.reactive_form_progress is not None
                or self._reactive_form_parent_goal_id is not None):
            return False
        if any(step.startswith(('text:', 'generate:')) for step in self.state.subgoals):
            return False
        if action.kind == ActionKind.BACK:
            return self._frontier_session is not None
        try:
            widget = self.before.find_widget(action.widget_id)
        except KeyError:
            return False
        if (widget.widget_type in {'input', 'editable'}
                or widget.supports(ActionKind.TEXT)
                or widget.widget_id in _form_submit_widget_ids(self.before)
                or is_commit_control(widget)):
            return False
        return True

    def _on_event_result(self, event, event_log):
        if self.pending is None or event is not self.pending[0]:
            return
        _, action, rule = self.pending
        self.pending = None
        if event_log is None:
            self.uncertain_write = True
            self.finish('UNKNOWN', 'InputManager interrupted; dispatch outcome uncertain')
            return
        device_state = event_log.to_state
        if event_log.dispatched and device_state is None:
            device_state = self._recapture_missing_to_state(event_log, action)
        if (event_log.dispatched and self._active_follow_up is not None
                and action.kind in {ActionKind.TEXT, ActionKind.ENTER, ActionKind.CLICK}
                and self._belongs(device_state) and self._to_state_recapture_delay > 0):
            device_state = self._settle_follow_up_progress(event_log, device_state)
        self.version += 1
        page = (snapshot_from_device(self.run_id, self.version, device_state)
                if event_log.dispatched and self._belongs(device_state) else None)
        external_observed = event_log.dispatched and self._outside_app(device_state)
        evidence = (verified_event_ref(self.output, event_log)
                    if (page is not None or external_observed) else None)
        observed_version = (page.state_version if page is not None
                            else self.version if (external_observed and evidence) else None)
        record = observed_record(action.action_id, action.source_state_version, event_log,
                                 observed_version)
        if (record.dispatched and self._frontier_session is None and self.candidate is not None
                and action.kind == ActionKind.CLICK and action.widget_id == self.candidate.target_widget_id):
            if (nav_key := navigation_action_key(self.candidate)) is not None:
                self._navigation_dispatch_counts[nav_key] += 1
        observed_novelty = self._record_observed_novelty(device_state, page)
        if record.dispatched and self._guidance_budget is not None:
            self._window_dispatched_any = True
            if self._frontier_session is None:
                self._goal_dispatched = True
            else:
                session = self._frontier_session
                self._frontier_session = replace(
                    session, total_actions=session.total_actions + 1,
                    backtracks=session.backtracks + (action.kind == ActionKind.BACK),
                )
            if observed_novelty and not self._goal_novelty:
                if self._frontier_session is not None:
                    self._window_zero_novelty_goals = max(0, self._window_zero_novelty_goals - 1)
                self._goal_novelty = True
        recoverable_missing = (
            record.execution_status == 'EXECUTION_UNKNOWN'
            and self._is_recoverable_missing_to_state(action, device_state)
        )
        if record.execution_status == 'EXECUTION_UNKNOWN' and not recoverable_missing:
            self.uncertain_write = True
        self.state = self.state.apply_execution(record)
        self.write('InputManager', 'execution_record', record=asdict(record),
                   evidence_ref=evidence, uncertain_write=self.uncertain_write)
        if self._is_external_recovery_back(action):
            self._complete_external_back(device_state, page, evidence, record.dispatched, external_observed)
            return
        if external_observed:
            self._remember_external_exit(action)
        if self._active_follow_up is not None:
            if (not record.dispatched and self._dispatch_block == 'frontier_back_ancestor_reached'
                    and self._belongs(device_state)):
                page = snapshot_from_device(self.run_id, self.version, device_state)
                self._recover_follow_up_before_prepare(device_state, page, self._dispatch_block)
                return
            if not record.dispatched:
                session = self._frontier_session
                rescan = (self._dispatch_block == 'follow_up_target_changed' and session is not None
                          and session.dynamic_rescans < MAX_DYNAMIC_RESCANS
                          and any(frame.queue for frame in session.frames))
                budget = self.state.budget
                if (rescan and self._active_follow_up.family_action
                        and action.kind not in {ActionKind.BACK, ActionKind.ENTER, ActionKind.SWIPE_UP}):
                    self._attempted_follow_ups |= {self._active_follow_up.family_action}
                self.finish('BLOCKED', self._dispatch_block or 'follow_up_not_dispatched', keep_frontier=rescan)
                if rescan:
                    self._frontier_session = replace(
                        session, pending_rescan=True, active_action=None, pending_backtrack=False,
                        pending_backtrack_depth=None,
                        dynamic_rescans=session.dynamic_rescans + 1,
                    )
                    self.state = GoalState(
                        self.run_id, f'{session.parent_goal_id}:rescan', self.version,
                        subgoals=('back:android:back',), budget=budget,
                    )
                return
            if (self._active_follow_up.family_action
                    and action.kind not in {ActionKind.BACK, ActionKind.ENTER, ActionKind.SWIPE_UP}):
                self._attempted_follow_ups |= {self._active_follow_up.family_action}
        if self._live_frontier_action is not None and record.dispatched and self.reactive_form_progress is None:
            self._attempted_follow_ups |= {self._live_frontier_action.family_action}
        if self._reactive_form_parent_goal_id is not None and not record.dispatched:
            self.finish('BLOCKED', self._dispatch_block or 'reactive_form_not_dispatched')
            return
        if not record.dispatched and (self._dispatch_block or self._guidance_budget is not None):
            if (self._dispatch_block and self.candidate is not None
                    and action.widget_id == self.candidate.target_widget_id):
                self.block_navigation('goal_anchor_occluded')
            elif self._guidance_budget is not None:
                self.block_navigation(self._dispatch_block or 'action_not_dispatched')
            else:
                self.finish('BLOCKED', self._dispatch_block, mark_attempted=False)
            return
        if not page or not evidence:
            if external_observed and evidence:
                session = self._frontier_session
                budget = self.state.budget
                rescan = (
                    self._active_follow_up is not None and session is not None
                    and session.external_recoveries < 2 and any(frame.queue for frame in session.frames)
                    and budget.events_left >= 2 and session.backtracks < MAX_BACKTRACKS
                )
                self.finish('UNKNOWN', 'Foreground activity moved outside the tested app',
                            evidence_ref=evidence, keep_frontier=rescan)
                if rescan:
                    self._frontier_session = replace(
                        session, pending_rescan=True, active_action=None, pending_backtrack=False,
                        pending_backtrack_depth=None,
                        external_recoveries=session.external_recoveries + 1, external_back_steps=0,
                    )
                    self._arm_external_rescan(budget)
            elif recoverable_missing:
                session = self._frontier_session
                rescan = (self._active_follow_up is not None and session is not None
                          and any(frame.queue for frame in session.frames))
                budget = self.state.budget
                self.finish('UNKNOWN', _READONLY_MISSING_TO_STATE_REASON, keep_frontier=rescan)
                if rescan:
                    self._frontier_session = replace(
                        session, pending_rescan=True, active_action=None,
                        last_backtrack_state_id=getattr(event_log.from_state, 'state_str', None)
                        if session.pending_backtrack else None,
                    )
                    self.state = GoalState(
                        self.run_id, f'{session.parent_goal_id}:rescan', self.version,
                        subgoals=('back:android:back',), budget=budget,
                    )
            else:
                self.finish('UNKNOWN', record.execution_status if not page else 'EventLog is missing')
            return
        native_event_ref = evidence
        evidence = self._save_observation(action, page, native_event_ref, device_state)
        if self.goal_contract is not None and self.goal_contract.kind == 'tutorial_open':
            page, evidence = self._tutorial_observation(action, page, evidence, event_log,
                                                       native_event_ref)
        assessment = assess(rule, self.state, page, evidence)
        if self._active_follow_up is not None:
            self.write('Oracle', 'step_assessed', assessment=asdict(assessment))
            self.state = merge_assessment(self.state, assessment)
            reason = ('The follow-up produced an observed UI change' if assessment.status == 'PASS'
                      else 'The follow-up did not establish a UI change')
            completed, active, prior = self.state, self._active_follow_up, self.before
            self.finish(assessment.status, reason, evidence_ref=evidence, keep_frontier=True)
            self._advance_frontier(completed, active, prior, event_log.from_state,
                                   device_state, page, evidence, assessment.status)
            return
        if assessment.status == 'UNKNOWN':
            assessment = self._observe_again(action, rule, page, event_log.device, evidence)
        self.write('Oracle', 'step_assessed', assessment=asdict(assessment))
        self.state = merge_assessment(self.state, assessment)
        if assessment.status in {'PASS', 'FAIL'}:
            page, evidence = self._rated_observation(action, page, evidence, assessment)
            if self._supports_goal_agent():
                self._retain_goal_observation(action, record, page, evidence, native_event_ref, event_log)
        if assessment.status == 'PASS':
            self.passed.append(rule.kind)
            if self.state.current_subgoal is None:
                self.write('Graph', 'planned_steps_observed', observed_rules=tuple(self.passed))
                self._finish_goal(page, evidence, getattr(event_log, 'device', None), device_state)
        elif assessment.status == 'FAIL' and (self.state.current_subgoal or '').startswith('generate:'):
            self.feedback = Feedback(uuid4().hex, self.run_id, self.state.goal_id, action.action_id,
                                     self.state.state_version, 'DATA_FAILURE',
                                     'Observed input did not match the proposed value', (evidence,))
        elif assessment.status == 'UNKNOWN' and self._live_frontier_action is not None:
            self._complete_primary('UNKNOWN', 'Rule evaluation did not establish step completion',
                                   page, evidence, device_state, True)
        else:
            self._finish_failed_reactive_form(
                assessment.status, 'Rule evaluation did not establish step completion', device_state, page,
                evidence=evidence)

    def _rated_observation(self, action, page, evidence, step_assessment):
        # Supplemental observations may have superseded the first callback page.
        if step_assessment.state_version != page.state_version:
            evidence = step_assessment.evidence_refs[0]
            saved = json.loads((self.output / evidence).read_text(encoding='utf-8'))
            page = PageSnapshot(saved['run_id'], saved['state_version'], saved['state_id'],
                                tuple(WidgetSnapshot(**w) for w in saved['widgets']))
            if saved['action_id'] != action.action_id:
                raise ValueError('Goal observation does not match the completed action')
        return page, evidence

    def _supports_goal_agent(self):
        contract = self.goal_contract
        return bool(contract and (
            contract.kind == 'open_view'
            or (contract.kind == 'unsupported' and contract.reason == NO_GOAL_RULE)
            or (self._guidance_budget is not None and contract.kind == 'target_selected')
        ))

    def _retain_goal_observation(self, action, record, page, evidence, event_ref, log):
        if log.from_state.state_str != self.before.state_id:
            self.write('Oracle', 'goal_observation_rejected', action_id=action.action_id,
                       reason='Native event start did not match the prepared page')
            return
        before = snapshot_from_device(self.run_id, record.before_state_version, log.from_state)
        before_ref = self._save_observation(action, before, event_ref, log.from_state,
                                            prefix='before')
        row = GoalObservation(self.run_id, self.state.goal_id, action, record,
                              before, page, before_ref, evidence, event_ref)
        self.goal_observations += (row,)

    def _is_external_recovery_back(self, action):
        session = self._frontier_session
        return (action.kind == ActionKind.BACK and session is not None
                and session.pending_rescan and session.external_back_steps > 0)

    def _arm_external_rescan(self, budget):
        session = self._frontier_session
        self.state = GoalState(self.run_id, f'{session.parent_goal_id}:external-rescan', self.version,
                               subgoals=('back:android:back',), budget=budget)
        self._guidance_budget = budget
        self._dispatch_block = None

    def _complete_external_back(self, device_state, page, evidence, dispatched, external_observed):
        session, budget = self._frontier_session, self.state.budget
        if page is not None and evidence:
            self._frontier_session = replace(session, pending_rescan=False, external_back_steps=0)
            self.state = None
            self._guidance_budget = budget
            self._route_frontier_result(budget, device_state, page, evidence)
        elif not dispatched and (self._dispatch_block == 'external_back_already_returned'
                                 or self._belongs(device_state)):
            self._frontier_session = replace(session, external_back_steps=0)
            self._arm_external_rescan(budget)
        elif (external_observed and session.external_back_steps < 2 and budget.events_left >= 2
              and session.backtracks < MAX_BACKTRACKS and session.total_actions < MAX_SUBTREE_ACTIONS):
            self._arm_external_rescan(budget)
        else:
            self.finish('UNKNOWN', 'Foreground activity remained outside the tested app', evidence_ref=evidence)

    def _known_external_widget(self, activity, widget):
        return (('wid', activity, widget.widget_id) in self._external_exit_controls
                or bool(widget.resource_id
                        and ('res', activity, widget.resource_id, widget.text) in self._external_exit_controls))

    def _screened_frontier_actions(self, actions, state, page):
        if not self._external_exit_controls:
            return actions
        exiting = {widget.widget_id for widget in page.widgets
                   if self._known_external_widget(state.foreground_activity, widget)}
        return tuple(action for action in actions
                     if action.kind != ActionKind.CLICK or action.widget_id not in exiting)

    def _remember_external_exit(self, action):
        widget_ids = set()
        if self.candidate is not None:
            self._external_exit_controls.update((candidate_origin(self.candidate), verification_key(self.candidate)))
            widget_ids.add(self.candidate.target_widget_id)
        if self._active_follow_up is not None and action.kind == ActionKind.CLICK:
            widget_ids.add(action.widget_id)
        if self.before is None or not self._before_activity:
            return
        for widget in self.before.widgets:
            if widget.widget_id in widget_ids:
                self._external_exit_controls.add(('wid', self._before_activity, widget.widget_id))
                if widget.resource_id:
                    self._external_exit_controls.add(('res', self._before_activity, widget.resource_id, widget.text))

    def _finish_goal(self, page, evidence, device, device_state=None):
        if self.reactive_form_progress is not None:
            self._advance_reactive_form(page, evidence, device_state)
            return
        if self.goal_contract is None:
            self.finish('UNKNOWN', 'No frozen goal-level contract')
            return
        if self.goal_contract.kind == 'apply_filter':
            self._advance_filter(page, evidence)
            return
        entity = creation_entity(self.goal_contract.function)
        if self.creation_progress is not None or (
                entity and self.goal_contract.kind == 'unsupported' and len(self.state.subgoals) == 1
                and self.state.subgoals[0] == f'click:{self.goal_contract.target_widget_id}'
                and shows_creation_title(entity, page)):
            self._advance_creation(entity, page, evidence, device_state)
            return
        if (self._guidance_budget is not None and self.goal_contract.kind == 'unsupported'
                and len(self.state.subgoals) == 1
                and self.state.subgoals[0] == f'click:{self.goal_contract.target_widget_id}'
                and self.state.last_action is not None
                and self.state.last_action.kind == ActionKind.CLICK
                and self.before is not None and self.before.state_id != page.state_id
                and self.state.budget.events_left >= 2 and self.state.budget.model_calls_left >= 1):
            reactive = detect_reactive_form(self.before, page)
            if reactive is not None:
                self._start_reactive_form(reactive, page, evidence)
                return
        verdict = self._assess_planned_form_submit(page, evidence)
        if (self._live_frontier_action is not None and self.goal_contract.kind == 'unsupported'
                and self.goal_contract.reason == NO_GOAL_RULE):
            verdict = GoalAssessment(
                self.run_id, self.state.goal_id, self.state.state_version, self.state.last_action.action_id,
                'PASS', 'The grounded live action completed with verified evidence', (evidence,),
            )
            source = 'deterministic'
        elif verdict is not None:
            self._planned_form_passed = True
            source = 'deterministic'
        else:
            verdict = evaluate_goal(self.goal_contract, self.state, page, evidence,
                                    visual_evidence=self.visual_evidence)
            source = 'deterministic'
            target_selected_transition = bool(
                self._guidance_budget is not None
                and self.goal_contract.kind == 'target_selected'
                and self.before is not None and page.state_id != self.before.state_id
                and (not any(widget.widget_id == self.goal_contract.target_widget_id
                             for widget in page.widgets)
                     or (self.candidate is not None
                         and is_navigation_function(self.candidate.function)
                         and not any(widget.widget_id == self.goal_contract.target_widget_id
                                     and (widget.selected or widget.checked)
                                     for widget in page.widgets)))
            )
            if verdict.status == 'UNKNOWN' and (
                    target_selected_transition if self.goal_contract.kind == 'target_selected'
                    else self._supports_goal_agent()):
                verdict, source = self._ask_goal_agent(verdict, device)
        self.write('Oracle', 'goal_assessed', assessment=asdict(verdict), verdict_source=source)
        if verdict.status == 'PASS':
            self.state = apply_goal_assessment(self.state, verdict)
        elif verdict.status == 'FAIL':
            self.state = self.state.finish(GoalStatus.FAIL)
        navigation = (
            self._guidance_budget is not None
            and ((self.candidate is not None and is_navigation_function(self.candidate.function))
                 or self.goal_contract.kind in {'open_view', 'tutorial_list'})
        )
        single_revealed_click = (
            self._guidance_budget is not None
            and (self.goal_contract.kind == 'unsupported' or (
                self.goal_contract.kind == 'target_selected'
                and not is_navigation_function(self.goal_contract.function)
            ))
            and len(self.state.subgoals) == 1
            and self.state.subgoals[0] == f'click:{self.goal_contract.target_widget_id}'
            and self.state.last_action is not None
            and self.state.last_action.kind == ActionKind.CLICK
            and self.before is not None and self.before.state_id != page.state_id
        )
        multi_step_transition = (
            self._guidance_budget is not None and verdict.status == 'PASS' and len(self.state.subgoals) >= 2
            and self.before is not None and page.state_id != self.before.state_id
            and (
                any(step.startswith(('generate:', 'text:', 'enter:')) for step in self.state.subgoals)
                or (self._before_activity and device_state is not None
                    and getattr(device_state, 'foreground_activity', None) != self._before_activity)
            )
        )
        frontier_eligible = navigation or single_revealed_click or self._planned_form_passed or multi_step_transition
        frontier_eligible |= self._live_frontier_action is not None
        self._complete_primary(
            verdict.status, verdict.reason, page, evidence, device_state, frontier_eligible,
            only_revealed=single_revealed_click and not navigation and not multi_step_transition,
        )

    def _assess_planned_form_submit(self, page, evidence):
        """Deterministically verify arrival-planned multi-step TEXT... + submit CLICK goals."""
        action = self.state.last_action
        if (self._guidance_budget is None or self.goal_contract is None
                or self.goal_contract.kind != 'unsupported'
                or len(self.state.subgoals) < 2 or self.before is None
                or action is None or action.kind != ActionKind.CLICK or not evidence):
            return None
        try:
            final_kind, final_widget_id = step_binding(self.state.subgoals[-1])
        except ValueError:
            return None
        if final_kind != ActionKind.CLICK or final_widget_id != action.widget_id:
            return None
        submit = next((w for w in self.before.widgets if w.widget_id == final_widget_id), None)
        if submit is None or not _is_submit_control(submit):
            return None
        edited_ids, confirmed_texts = set(), set()
        for step in self.state.subgoals[:-1]:
            try:
                step_kind, widget_id = step_binding(step)
            except ValueError:
                return None
            if step_kind != ActionKind.TEXT:
                return None
            raw = step.partition('=')[2]
            value = raw if step.startswith('text:') else self.state.get_variable(raw)
            if not isinstance(value, str) or not value.strip():
                return None
            edited_ids.add(widget_id)
            confirmed_texts.add(value.strip())
        if any(widget.widget_id in edited_ids for widget in page.widgets):
            return None
        if not any(widget.widget_type in {'label', 'button', 'clickable'} and not widget.input_occluded
                   and any(matches_confirmed_entry(widget.text, expected) for expected in confirmed_texts)
                   for widget in page.widgets):
            return None
        return GoalAssessment(
            self.run_id, self.state.goal_id, self.state.state_version, action.action_id,
            'PASS', 'The multi-step form closed and the confirmed input value appeared after saving',
            (evidence,),
        )

    def _start_reactive_form(self, form, page, evidence):
        self.reactive_form_progress, self.state = begin_reactive_form(form, self.state, page, evidence)
        self.write('Planner', 'reactive_form_detected',
                   field_count=len(self.reactive_form_progress.form.fields),
                   submit_widget_id=self.reactive_form_progress.form.submit.widget_id,
                   evidence_ref=evidence)
        self.write('Planner', 'reactive_form_stage_planned', phase='reactive_form_input',
                   steps=self.state.subgoals, stage=self.state.current_subgoal, evidence_ref=evidence)

    def _start_follow_up_reactive_form(self, completed, form, page, evidence, active):
        sub_goal = GoalState(self.run_id, f'{completed.goal_id}:form', page.state_version,
                             subgoals=(), budget=completed.budget,
                             goal_description=f'Complete form from {active.action.label}')
        self.reactive_form_progress, self.state = begin_reactive_form(
            form, sub_goal, page, evidence, parent_goal_id=active.parent_goal_id,
        )
        self._reactive_form_parent_goal_id = active.parent_goal_id
        self.passed = []
        self.write('Planner', 'reactive_form_detected',
                   field_count=len(self.reactive_form_progress.form.fields),
                   submit_widget_id=self.reactive_form_progress.form.submit.widget_id,
                   evidence_ref=evidence)
        self.write('Planner', 'reactive_form_stage_planned', phase='reactive_form_input',
                   steps=self.state.subgoals, stage=self.state.current_subgoal, evidence_ref=evidence)

    def _finish_failed_reactive_form(self, status, reason, state, page, *, evidence=None):
        session = self._frontier_session
        resume = (self._reactive_form_parent_goal_id is not None and session is not None
                  and session.suspended_for_form and self._belongs(state))
        self.finish(status, reason, evidence_ref=evidence, keep_frontier=resume)
        if resume:
            self._frontier_session = replace(session, suspended_for_form=False)
            self._rescan_frontier(self._guidance_budget, state, page, evidence, return_to_hub=True)
        return resume and self.state is not None

    def _advance_reactive_form(self, page, evidence, device_state):
        progress = self.reactive_form_progress
        if progress.submitted:
            verdict = assess_reactive_form(progress, self.state, page, evidence)
            if self._reactive_form_parent_goal_id is None:
                self.write('Oracle', 'goal_assessed', assessment=asdict(verdict), verdict_source='deterministic')
            if verdict.status == 'PASS':
                self.state = apply_goal_assessment(self.state, verdict)
            if self._reactive_form_parent_goal_id is None:
                self._complete_primary(verdict.status, verdict.reason, page, evidence, device_state, True)
            elif verdict.status != 'PASS':
                self._finish_failed_reactive_form(verdict.status, verdict.reason, device_state, page,
                                                  evidence=evidence)
            else:
                completed = self.state
                resume = self._frontier_session is not None
                self.finish(verdict.status, verdict.reason, evidence_ref=evidence, keep_frontier=resume)
                if resume:
                    self._frontier_session = replace(self._frontier_session, suspended_for_form=False)
                    self._route_frontier_result(completed.budget, device_state, page, evidence)
            return
        try:
            self.reactive_form_progress, self.state, step = advance_reactive_form(
                progress, self.state, page, evidence,
            )
        except ValueError as error:
            self._finish_failed_reactive_form('UNKNOWN', str(error), device_state, page, evidence=evidence)
            return
        phase = 'reactive_form_submit' if self.reactive_form_progress.submitted else 'reactive_form_input'
        self.write('Planner', 'reactive_form_stage_planned', phase=phase,
                   steps=self.state.subgoals, stage=step, evidence_ref=evidence)

    def _complete_primary(self, status, reason, page, evidence, device_state, explore, *, only_revealed=False):
        parent, prior, candidate = self.state, self.before, self.candidate
        historical, live_action = self._follow_up_options, self._live_frontier_action
        before_activity = self._before_activity
        self.finish(status, reason, evidence_ref=evidence)
        budget = self._guidance_budget
        recover_live = (status == 'UNKNOWN' and live_action is not None
                        and budget is not None and budget.events_left >= 2)
        activity_changed = bool(
            before_activity and device_state is not None
            and getattr(device_state, 'foreground_activity', None) != before_activity
        )
        recover_transition = (
            status == 'UNKNOWN' and explore and prior is not None
            and page is not None and page.state_id != prior.state_id
            and activity_changed and budget is not None and budget.events_left >= 2
        )
        if (not (recover_live or recover_transition or (status == 'PASS' and explore)) or budget is None
                or page is None or not self._belongs(device_state) or page.state_id != device_state.state_str):
            return
        if parent.budget.events_left <= 0:
            self.write('Planner', 'follow_up_skipped', parent_goal_id=parent.goal_id,
                       reason='follow_up_event_budget_exhausted', state_id=page.state_id, evidence_ref=evidence)
            return
        anchor = candidate.target_widget_id if candidate is not None else None
        actual_cluster = self._observed_cluster_id(device_state)
        visited_clusters = {actual_cluster, candidate.target_cluster_id if candidate is not None else None}
        for cluster_id in filter(None, visited_clusters):
            self._frontier_hub_visits[cluster_id] += 1
        self._frontier_root_cluster = actual_cluster
        frame, budget = self._frontier_frame(
            parent.goal_id, 0, device_state, page, parent.budget, prior,
            only_revealed=only_revealed and not recover_live and not recover_transition,
            anchor=anchor, historical=historical,
            searched=bool(live_action and live_action.kind == ActionKind.TEXT),
        )
        self._frontier_session = SubtreeFrontierSession(
            parent.goal_id, frames=[frame], seen_state_signatures={page.state_id},
        )
        if status == 'PASS' and live_action is not None and live_action.kind == ActionKind.TEXT:
            if self._plan_search_enter(live_action, budget, page, evidence):
                return
        if not frame.queue:
            self.write('Planner', 'follow_up_skipped', parent_goal_id=parent.goal_id, follow_up_step=1,
                       reason='follow_up_no_live_untried_click', state_id=page.state_id, evidence_ref=evidence)
        self._dispatch_frontier_next(budget, page, evidence)

    @staticmethod
    def _frontier_step(action):
        if action.kind == ActionKind.TEXT:
            return f'generate:{action.widget_id}=search_query'
        return f'{action.kind.value.lower()}:{action.widget_id}'

    @staticmethod
    def _page_widget_ids(page):
        widgets = page.widgets if page is not None else ()
        return (frozenset(widget.widget_id for widget in widgets),
                frozenset(widget.resource_id for widget in widgets if widget.resource_id))

    def _frontier_frame(self, goal_id, depth, state, page, budget, prior, *,
                        only_revealed=False, anchor=None, historical=(), searched=False):
        prior_widgets, prior_resources = self._page_widget_ids(prior)
        actions = discover_frontier_actions(
            state, page, self.utg, self._attempted_follow_ups, prior_widget_ids=prior_widgets,
            prior_resource_ids=prior_resources, allow_search=not searched and budget.model_calls_left > 0,
            allow_transit=depth == 0, exhausted_hubs=self._frontier_exhausted_hubs,
        )
        actions = tuple(action for action in self._screened_frontier_actions(actions, state, page)
                        if action.widget_id != anchor and (not only_revealed or action.is_new))
        if (depth == 0 and not self._frontier_planner_paused
                and len({action.widget_id for action in actions}) > MAX_SIBLINGS_BY_DEPTH[0]
                and budget.model_calls_left > 1):
            actions, budget = self.frontier_planner.plan_hub(
                self.run_id, goal_id, page, actions, budget, f'{goal_id}:hub:{page.state_version}',
                self._frontier_seen_activities, self._frontier_seen_resources,
            )
            if getattr(self.frontier_planner, 'last_call_failed', False):
                self._frontier_planner_paused = True
        if historical:
            order = {action.widget_id: index for index, action in enumerate(historical)}
            actions = tuple(sorted(actions, key=lambda action: (
                action.external_risk, order.get(action.widget_id, len(order))
                if action.kind == ActionKind.CLICK else len(order))))
        widget_ids, resource_ids = self._page_widget_ids(page)
        return FrontierFrame(
            depth, page.state_id, state.foreground_activity, getattr(state, 'structure_str', ''),
            actions, max_siblings=MAX_SIBLINGS_BY_DEPTH[depth], search_done=searched,
            prior_widget_ids=widget_ids, prior_resource_ids=resource_ids,
        ), budget

    def _stop_frontier(self, reason, *, exhausted=False):
        if self._frontier_session is None:
            return
        session = self._frontier_session
        if exhausted and self._frontier_root_cluster is not None:
            self._frontier_exhausted_hubs.add(self._frontier_root_cluster)
        self.write('Planner', 'frontier_finished', parent_goal_id=session.parent_goal_id, reason=reason,
                   total_actions=session.total_actions, backtracks=session.backtracks)
        self._frontier_session = None
        self._frontier_root_cluster = None

    def _frontier_can_continue(self, budget):
        session = self._frontier_session
        if (budget.events_left <= 0 or session.total_actions >= MAX_SUBTREE_ACTIONS
                or session.backtracks >= MAX_BACKTRACKS or session.stall_streak >= STALL_BREAKER_LIMIT):
            self._stop_frontier('frontier_limit_reached')
            return False
        return True

    def _set_frontier_frame(self, frame):
        session = self._frontier_session
        self._frontier_session = replace(session, frames=[*session.frames[:-1], frame])

    def _dispatch_frontier_next(self, budget, page, evidence, *, live=None):
        if not self._frontier_can_continue(budget):
            return
        session = self._frontier_session
        frame = session.frames[-1]
        if (MAX_SUBTREE_ACTIONS >= 4 and frame.depth >= 1
                and min(budget.events_left, MAX_SUBTREE_ACTIONS - session.total_actions) == 1):
            return self._plan_frontier_back(budget, page, evidence, frame.depth)
        available = {widget.widget_id: widget for widget in page.widgets}
        action = next((option for option in frame.queue
                       if not option.external_risk
                       and option.widget_id in available and available[option.widget_id].supports(option.kind)
                       and (live is None or (option.kind, option.widget_id) in live)
                       and (option.kind != ActionKind.TEXT or budget.model_calls_left > 0)
                       and (option.category not in {'click', 'toggle'} or frame.siblings_done < frame.max_siblings)
                       and (option.category != 'scroll' or frame.scrolls_done < MAX_SCROLLS_PER_FRAME)), None)
        if action is None:
            if frame.depth == 0:
                self._stop_frontier('frontier_exhausted', exhausted=True)
            else:
                self._plan_frontier_back(budget, page, evidence, frame.depth)
            return
        self._set_frontier_frame(replace(
            frame, queue=tuple(option for option in frame.queue if option != action),
            siblings_done=frame.siblings_done + (action.category in {'click', 'toggle'}),
            scrolls_done=frame.scrolls_done + (action.category == 'scroll'),
            long_press_done=frame.long_press_done or action.category == 'long_press',
            search_done=frame.search_done or action.category == 'search',
        ))
        self._plan_frontier_step(action, budget, page, evidence, frame.depth)

    def _plan_frontier_step(self, action, budget, page, evidence, depth):
        session = self._frontier_session
        self._frontier_session = replace(session, active_action=action)
        step = session.total_actions + 1
        target = FollowUpAction(action.kind, action.widget_id, action.resource_id, action.label)
        self._active_follow_up = GuidanceFollowUp(
            session.parent_goal_id, page.state_id, target, action.family_action, step,
        )
        suffix = ':follow-up' if step == 1 else f':follow-up-{step}'
        self.state = GoalState(
            self.run_id, f'{session.parent_goal_id}{suffix}', page.state_version,
            subgoals=(self._frontier_step(action),), budget=budget,
            goal_description=f'Explore {action.label or action.category}',
        )
        self._guidance_budget = budget
        self.passed = []
        self.write('Planner', 'follow_up_planned', target=asdict(target), state_id=page.state_id,
                   evidence_ref=evidence, frontier_depth=depth, frontier_category=action.category)

    def _plan_frontier_back(self, budget, page, evidence, depth):
        session = self._frontier_session
        if not self._frontier_can_continue(budget):
            return
        if depth <= 0 or page.state_id == session.frames[depth - 1].hub_state_id:
            self._stop_frontier('frontier_backtrack_not_needed')
            return
        self._frontier_session = replace(session, pending_backtrack=True, pending_backtrack_depth=depth)
        self._plan_frontier_step(
            FrontierAction(ActionKind.BACK, 'android:back', '', 'Back', (), False, False, 'back'),
            budget, page, evidence, depth,
        )

    def _plan_search_enter(self, action, budget, page, evidence):
        widget = next((widget for widget in page.widgets if widget.widget_id == action.widget_id), None)
        if widget is None or not widget.focused or not widget.supports(ActionKind.ENTER):
            return False
        if not self._frontier_can_continue(budget):
            return True
        session = self._frontier_session
        self._frontier_session = replace(session, pending_search_enter_widget=widget.widget_id)
        self._plan_frontier_step(replace(action, kind=ActionKind.ENTER), budget, page, evidence,
                                 session.frames[-1].depth)
        return True

    def _advance_frontier(self, completed, active, prior, prior_state, state, page, evidence, status):
        session, budget = self._frontier_session, completed.budget
        old_widgets, old_resources = self._page_widget_ids(prior)
        widgets, resources = self._page_widget_ids(page)
        changed = bool(page.state_id != prior.state_id or widgets - old_widgets or resources - old_resources)
        enter_noop = session.pending_search_enter_widget is not None and status == 'UNKNOWN'
        stall_streak = 0 if changed else session.stall_streak + (not enter_noop)
        self._frontier_session = replace(session, stall_streak=stall_streak, active_action=None)
        if (stall_streak >= STALL_BREAKER_LIMIT and len(session.frames) > 1 and not session.pending_backtrack
                and budget.events_left >= 2 and session.backtracks < MAX_BACKTRACKS
                and session.total_actions < MAX_SUBTREE_ACTIONS):
            frame = session.frames[-1]
            self._frontier_session = replace(self._frontier_session, stall_streak=0)
            self._set_frontier_frame(replace(frame, queue=()))
            self._plan_frontier_back(budget, page, evidence, frame.depth)
            return
        if not self._frontier_can_continue(budget):
            return
        action = session.active_action
        if session.pending_backtrack:
            self._complete_frontier_back(budget, state, page, evidence, changed)
            return
        if action.kind == ActionKind.TEXT and status == 'PASS':
            if self._plan_search_enter(action, budget, page, evidence):
                return
        if session.pending_search_enter_widget is not None:
            self._frontier_session = replace(self._frontier_session, pending_search_enter_widget=None)
        remaining = min(budget.events_left, MAX_SUBTREE_ACTIONS - session.total_actions)
        if status == 'PASS' and changed and remaining >= 2 and budget.model_calls_left > 0:
            form = detect_reactive_form(prior, page)
            if form is not None:
                form_key = (state.foreground_activity or '', form.submit.resource_id or _control_name(form.submit.text))
                if form_key not in self._attempted_reactive_forms:
                    self._attempted_reactive_forms |= {form_key}
                    self._frontier_session = replace(self._frontier_session, suspended_for_form=True)
                    form = replace(form, fields=form.fields[:remaining - 1])
                    self._start_follow_up_reactive_form(completed, form, page, evidence, active)
                    return
        modal_opened = bool(self._modal_surfaces(state) - self._modal_surfaces(prior_state)) or (
            any(widget.input_occluded for widget in page.widgets)
            and not any(widget.input_occluded for widget in prior.widgets)
        )
        self._route_frontier_result(budget, state, page, evidence, action=action, prior=prior, prior_state=prior_state,
                                    modal_opened=modal_opened)

    @staticmethod
    def _modal_surfaces(state):
        return {(view.get('resource_id'), view.get('class')) for view in getattr(state, 'views', ())
                if view.get('visible') and (view.get('class') or '').casefold().endswith(('dialog', 'popupwindow'))}

    @staticmethod
    def _on_frontier_hub(frame, state, page):
        return (page.state_id == frame.hub_state_id
                or (state.foreground_activity == frame.hub_activity and frame.hub_structure
                    and getattr(state, 'structure_str', None) == frame.hub_structure))

    def _complete_frontier_back(self, budget, state, page, evidence, changed):
        session = self._frontier_session
        if not changed:
            dismiss = min(
                (widget for widget in page.widgets
                 if widget.widget_id not in session.tried_backtrack_dismiss_ids and is_frontier_dismiss(widget)),
                key=lambda widget: (not dismiss_action(widget.text, None), widget.widget_id),
                default=None,
            )
            top = session.frames[-1]
            if dismiss is not None:
                self._frontier_session = replace(
                    session, last_backtrack_state_id=page.state_id, pending_backtrack=True,
                    tried_backtrack_dismiss_ids=session.tried_backtrack_dismiss_ids | {dismiss.widget_id},
                )
                self._plan_frontier_step(
                    FrontierAction(ActionKind.CLICK, dismiss.widget_id, dismiss.resource_id, dismiss.text,
                                   (), False, False, 'back'),
                    budget, page, evidence, top.depth,
                )
                return
            if session.last_backtrack_state_id is not None:
                self._stop_frontier('frontier_backtrack_did_not_return')
                return
            self._frontier_session = replace(session, last_backtrack_state_id=page.state_id)
            depth = session.pending_backtrack_depth
            if depth is None:
                depth = top.depth if page.state_id == top.hub_state_id else top.depth + 1
            self._plan_frontier_back(budget, page, evidence, depth)
            return
        indices = range(len(session.frames) - 1, -1, -1)
        match = next((index for index in indices if page.state_id == session.frames[index].hub_state_id), None)
        if match is None:
            match = next((index for index in indices if self._on_frontier_hub(session.frames[index], state, page)),
                         None)
        if match is not None:
            self._resume_frontier_frame(match, budget, state, page, evidence)
            return
        if self._belongs(state):
            for index in range(len(session.frames) - 2, -1, -1):
                if state.foreground_activity == session.frames[index].hub_activity:
                    self._resume_frontier_frame(index, budget, state, page, evidence, reanchor=True)
                    return
            if session.frames and state.foreground_activity == session.frames[-1].hub_activity:
                self._resume_frontier_frame(len(session.frames) - 1, budget, state, page, evidence, reanchor=True)
                return
            if session.backtrack_steps < 2 and page.state_id != session.last_backtrack_state_id:
                self._frontier_session = replace(
                    session, last_backtrack_state_id=page.state_id, backtrack_steps=session.backtrack_steps + 1,
                )
                self._plan_frontier_back(budget, page, evidence, len(session.frames))
                return
        self._stop_frontier('frontier_backtrack_did_not_return')

    def _resume_frontier_frame(self, index, budget, state, page, evidence, *, reanchor=False):
        session = self._frontier_session
        parent = session.frames[index]
        if reanchor:
            parent = replace(parent, hub_state_id=page.state_id, hub_structure=getattr(state, 'structure_str', ''))
        popped = session.frames[index + 1] if index + 1 < len(session.frames) else None
        launcher = popped.launcher_action if popped is not None else None
        reopen = (
            launcher is not None and launcher.widget_id not in parent.reopened_widget_ids
            and popped.siblings_done < popped.max_siblings
            and any(action.category in {'click', 'toggle'} and not action.external_risk
                    and action.family_action not in self._attempted_follow_ups for action in popped.queue)
        )
        if reopen:
            # The original click is already in the UTG. Transit validates the live binding
            # without requiring it to be a new native click.
            launcher = replace(launcher, category='transit')
            reopen = is_frontier_action_live(
                state, page, self.utg, self._attempted_follow_ups, launcher, allow_attempted_reopen=True,
            )
        if reopen:
            self._attempted_follow_ups -= {launcher.family_action}
            parent = replace(parent, queue=(launcher, *parent.queue),
                             reopened_widget_ids=parent.reopened_widget_ids | {launcher.widget_id})
        self._frontier_session = replace(
            session, frames=[*session.frames[:index], parent], pending_backtrack=False,
            pending_backtrack_depth=None,
            last_backtrack_state_id=None, backtrack_steps=0, tried_backtrack_dismiss_ids=frozenset(),
        )
        self._rescan_frontier(budget, state, page, evidence, reopen=launcher if reopen else None)

    def _route_frontier_result(self, budget, state, page, evidence, *, action=None, prior=None, prior_state=None,
                               modal_opened=False):
        if not self._frontier_can_continue(budget):
            return
        session = self._frontier_session
        if session.pending_backtrack:
            self._complete_frontier_back(budget, state, page, evidence,
                                         changed=page.state_id != session.last_backtrack_state_id)
            return
        frame = session.frames[-1]
        same_activity = state.foreground_activity == frame.hub_activity
        local_scroll = (action is not None and action.kind == ActionKind.SWIPE_UP
                        and any(widget.widget_id == action.widget_id and widget.supports(action.kind)
                                for widget in page.widgets))
        structure = getattr(state, 'structure_str', '')
        if is_peer_tab_switch(prior_state, prior, action, state, page, modal_opened=modal_opened):
            self._set_frontier_frame(replace(
                frame, hub_state_id=page.state_id, hub_structure=structure,
                scrolls_done=0, search_done=False, long_press_done=False,
            ))
            self._rescan_frontier(budget, state, page, evidence)
            return
        ancestors = range(len(session.frames) - 2, -1, -1)
        for index in ancestors:
            if page.state_id == session.frames[index].hub_state_id:
                self._resume_frontier_frame(index, budget, state, page, evidence)
                return
        still_on_hub = (self._on_frontier_hub(frame, state, page)
                        or (same_activity and (local_scroll or (not structure and not frame.hub_structure))))
        if still_on_hub and not modal_opened:
            if local_scroll and structure and structure != frame.hub_structure:
                self._set_frontier_frame(replace(frame, hub_structure=structure))
            self._rescan_frontier(budget, state, page, evidence)
            return
        for index in ancestors:
            if self._on_frontier_hub(session.frames[index], state, page):
                self._resume_frontier_frame(index, budget, state, page, evidence)
                return
        depth = frame.depth + 1
        if depth < MAX_FRONTIER_DEPTH:
            child, budget = self._frontier_frame(session.parent_goal_id, depth, state, page, budget, prior,
                                                 only_revealed=page.state_id in session.seen_state_signatures)
            if child.queue:
                if (frame.depth == 0 and action is not None and action.kind == ActionKind.CLICK
                        and is_menu_launcher_control(action) and prior_state is not None
                        and state.foreground_activity == prior_state.foreground_activity
                        and sum(not option.external_risk and option.category in {'click', 'toggle'}
                                for option in child.queue) >= 2):
                    child = replace(child, launcher_action=action)
                self._frontier_session = replace(
                    session, frames=[*session.frames, child],
                    seen_state_signatures=session.seen_state_signatures | {page.state_id},
                )
                self._dispatch_frontier_next(budget, page, evidence)
                return
        self._plan_frontier_back(budget, page, evidence, depth)

    def _rescan_frontier(self, budget, state, page, evidence, *, reopen=None, return_to_hub=False):
        frame = self._frontier_session.frames[-1]
        observed = discover_frontier_actions(
            state, page, self.utg, self._attempted_follow_ups,
            prior_widget_ids=frame.prior_widget_ids, prior_resource_ids=frame.prior_resource_ids,
            allow_search=not frame.search_done and budget.model_calls_left > 0,
            allow_scroll=frame.scrolls_done < MAX_SCROLLS_PER_FRAME,
            allow_long_press=not frame.long_press_done,
            allow_transit=frame.depth == 0, exhausted_hubs=self._frontier_exhausted_hubs,
        )
        keys = {(action.kind, action.widget_id) for action in frame.queue}
        live = {(action.kind, action.widget_id): action
                for action in self._screened_frontier_actions(observed, state, page)}
        if return_to_hub and keys and page.state_id != frame.hub_state_id and not keys.intersection(live):
            self._plan_frontier_back(budget, page, evidence, frame.depth + 1)
            return
        revealed = [action for key, action in live.items() if key not in keys and (
            action.is_new or action.category == 'scroll'
            or action.category == 'transit'
            or (action.category == 'click' and action.widget_id not in frame.prior_widget_ids)
        )]
        queued = [live.get((action.kind, action.widget_id), action) for action in frame.queue]
        if reopen is not None and not self._screened_frontier_actions((reopen,), state, page):
            reopen = None
        if reopen is not None:
            live[(reopen.kind, reopen.widget_id)] = reopen
            queued = [action for action in queued if (action.kind, action.widget_id) != (reopen.kind, reopen.widget_id)]
        queue = tuple(sorted([*revealed, *queued], key=lambda action: (
            action.external_risk, action.category == 'scroll')))
        if reopen is not None:
            queue = (reopen, *queue)
        widgets, resources = self._page_widget_ids(page)
        self._set_frontier_frame(replace(frame, queue=queue, prior_widget_ids=frame.prior_widget_ids | widgets,
                                         prior_resource_ids=frame.prior_resource_ids | resources))
        self._dispatch_frontier_next(budget, page, evidence, live=live)

    def _recover_follow_up_before_prepare(self, state, page, reason):
        session = self._frontier_session
        if session is None or session.active_action is None:
            self.finish('BLOCKED', reason)
            return
        action = session.active_action
        if action.kind == ActionKind.BACK and self._belongs(state):
            self._frontier_session = replace(session, active_action=None, pending_search_enter_widget=None)
            self.finish('BLOCKED', reason, keep_frontier=True)
            self._route_frontier_result(self._guidance_budget, state, page, None)
            return
        if page.state_id == self._active_follow_up.page_id:
            if action.family_action:
                self._attempted_follow_ups |= {action.family_action}
        else:
            session = self._reanchor_dynamic_frontier(session, action, state, page)
            if session is None:
                self.finish('BLOCKED', reason)
                return
        self._frontier_session = replace(session, active_action=None, pending_search_enter_widget=None)
        self.finish('BLOCKED', reason, keep_frontier=True)
        self._rescan_frontier(self._guidance_budget, state, page, None)

    def _reanchor_dynamic_frontier(self, session, action, state, page):
        if not session.frames or session.dynamic_rescans >= MAX_DYNAMIC_RESCANS:
            return None
        frame = session.frames[-1]
        if state.foreground_activity != frame.hub_activity:
            return None
        structure = getattr(state, 'structure_str', '')
        if not (any(existing.queue for existing in session.frames)
                or (frame.hub_structure and structure == frame.hub_structure)):
            return None
        resource_name = _control_name((action.resource_id or '').rpartition('/')[2])
        matches = tuple(widget for widget in page.widgets
                        if action.resource_id and widget.resource_id == action.resource_id
                        and widget.supports(action.kind)
                        and _control_name((widget.text or resource_name)[:80]) == _control_name(action.label))
        if len(matches) == 1 and action.family_action:
            # The old target was removed from the queue when planned. Rediscover its
            # native action on the re-anchored frame before considering it again.
            frame = replace(frame, queue=(replace(action, widget_id=matches[0].widget_id), *frame.queue))
        elif action.family_action:
            self._attempted_follow_ups |= {action.family_action}
        frame = replace(frame, hub_state_id=page.state_id, hub_structure=structure)
        return replace(session, frames=[*session.frames[:-1], frame], dynamic_rescans=session.dynamic_rescans + 1)

    def _back_would_overshoot(self, state, state_id, planned_page):
        session = self._frontier_session
        if session is None or session.pending_backtrack_depth is None or state_id == planned_page:
            return False
        # The departure depth excludes its own hub and includes every ancestor hub.
        return any(
            frame.hub_state_id != planned_page
            and (state_id == frame.hub_state_id
                 or (state.foreground_activity == frame.hub_activity and frame.hub_structure
                     and getattr(state, 'structure_str', None) == frame.hub_structure))
            for frame in session.frames[:session.pending_backtrack_depth]
        )

    def _follow_up_is_live(self, device_state, snapshot):
        follow_up = self._active_follow_up
        session = self._frontier_session
        action = session.active_action if session is not None else None
        if action is None:
            return False
        if action.kind == ActionKind.BACK:
            return self._belongs(device_state) and not self._back_would_overshoot(
                device_state, snapshot.state_id, follow_up.page_id)
        return (snapshot.state_id == follow_up.page_id
                and self._frontier_action_is_live(device_state, snapshot, action))

    def _frontier_action_is_live(self, device_state, snapshot, action):
        session = self._frontier_session
        frame_reopen = session is not None and action.widget_id in session.frames[-1].reopened_widget_ids
        return is_frontier_action_live(
            device_state, snapshot, self.utg, self._attempted_follow_ups, action,
            allow_attempted_reopen=frame_reopen,
        )

    def _advance_creation(self, entity, page, evidence, device_state):
        progress = self.creation_progress
        if progress is not None and progress.value is not None:
            verdict = assess_creation(progress, self.state, page, evidence)
            self.write('Oracle', 'goal_assessed', assessment=asdict(verdict), verdict_source='deterministic')
            if verdict.status == 'PASS':
                self.state = apply_goal_assessment(self.state, verdict)
            self._complete_primary(verdict.status, verdict.reason, page, evidence, device_state, True)
            return
        try:
            if progress is None:
                self.creation_progress, self.state = begin_creation(
                    entity, self.goal_contract, self.state, self.before, page, evidence)
                phase = 'creation_input'
            else:
                self.creation_progress, self.state = plan_submission(progress, self.state, page, evidence)
                phase = 'creation_submit'
        except ValueError as error:
            if (progress is None and self._guidance_budget is not None
                    and self.before is not None and self.before.state_id != page.state_id
                    and self.state.budget.events_left >= 2 and self.state.budget.model_calls_left >= 1):
                reactive = detect_reactive_form(self.before, page)
                if reactive is not None:
                    self._start_reactive_form(reactive, page, evidence)
                    return
            self.finish('UNKNOWN', str(error))
            return
        self.write('Planner', 'stage_planned', phase=phase, steps=self.state.subgoals,
                   evidence_ref=evidence)

    def _ask_goal_agent(self, fallback, device):
        if tuple(row.action.action_id for row in self.goal_observations) != self.state.observed_action_ids:
            return (replace(fallback, reason='Goal observations do not cover the verified action history'),
                    'model_unavailable')
        try:
            allow_recapture = device is not None and self.state.budget.model_calls_left >= 2
            decision = self._request_goal_verdict(allow_recapture)
            if not decision.recapture:
                return decision.assessment, 'model'
            self.write('Oracle', 'goal_observation_requested', action_id=fallback.action_id,
                       reason=decision.assessment.reason)
            if not self._recapture_goal(device):
                return (replace(fallback, reason='Goal recapture did not return a page in the tested app'),
                        'model_unavailable')
            return self._request_goal_verdict(False).assessment, 'model'
        except Exception as error:
            self.write('Oracle', 'goal_verdict_rejected', error_type=type(error).__name__)
            latest = self.goal_observations[-1] if self.goal_observations else None
            refs = (latest.after_ref, latest.event_ref) if latest else fallback.evidence_refs
            return (GoalAssessment(self.run_id, self.state.goal_id, self.state.state_version,
                                   fallback.action_id, 'UNKNOWN',
                                   'Goal verdict was unavailable or its evidence was invalid', refs),
                    'model_unavailable')

    def _request_goal_verdict(self, allow_recapture):
        self.state = self.state._updated(budget=self.state.budget.consume_model_call())
        try:
            return self.goal_agent.assess(self.state, self.goal_observations,
                                          allow_recapture=allow_recapture)
        except Exception as error:
            timeout_error = _is_timeout_error(error)
            format_error = isinstance(error, ResponseFormatError)
            if (self._guidance_budget is None
                    or not (timeout_error or format_error)
                    or self.state.budget.model_calls_left <= 0):
                raise
            event_name = 'goal_verdict_timeout_retry' if timeout_error else 'goal_verdict_format_retry'
            self.write('Oracle', event_name, error_type=type(error).__name__)
            self.state = self.state._updated(budget=self.state.budget.consume_model_call())
            return self.goal_agent.assess(self.state, self.goal_observations,
                                          allow_recapture=allow_recapture)

    def _recapture_goal(self, device):
        latest = self.goal_observations[-1]
        fresh = device.get_current_state()
        if not self._belongs(fresh):
            return False
        self.version += 1
        page = snapshot_from_device(self.run_id, self.version, fresh)
        evidence = self._save_observation(latest.action, page, latest.event_ref, fresh)
        self.state = self.state._updated(state_version=page.state_version)
        self.goal_observations = self.goal_observations[:-1] + (
            replace(latest, after=page, after_ref=evidence),)
        self.write('Oracle', 'goal_observation_captured', action_id=latest.action.action_id,
                   state_version=page.state_version, evidence_ref=evidence)
        return True

    def _advance_filter(self, page, evidence):
        try:
            if self.filter_progress is None:
                self.state = self.state._updated(budget=self.state.budget.consume_model_call())
                self.filter_progress = self.filter_planner.choose(
                    self.state, page, self.candidate.target_widget_id, evidence)
                self.write('Planner', 'filter_condition_frozen', progress=asdict(self.filter_progress))
            else:
                self.filter_progress = observe_filter_stage(self.filter_progress, self.state,
                                                            page, evidence)
                self.write('Oracle', 'filter_phase_observed', progress=asdict(self.filter_progress))
            if self.filter_progress.phase == 'verified':
                verdict = assess_filter_goal(self.filter_progress, self.state, page, evidence)
                self.write('Oracle', 'goal_assessed', assessment=asdict(verdict))
                if verdict.status == 'PASS':
                    self.state = apply_goal_assessment(self.state, verdict)
                self.finish(verdict.status, verdict.reason)
            else:
                self.state = append_filter_stage(self.state, self.filter_progress, page)
                self.write('Planner', 'stage_planned', phase=self.filter_progress.phase,
                           steps=self.state.subgoals)
        except Exception as error:
            self.write('Planner', 'filter_stage_rejected', error_type=type(error).__name__,
                       reason=str(error) if isinstance(error, (ValueError, KeyError)) else 'Stage request failed')
            self.finish('UNKNOWN', 'Filter stage or persisted-condition evidence was not established')

    def _screenshot_ref(self, native):
        """Retain the capture before DroidBot moves or removes its temporary file."""
        path = getattr(native, 'screenshot_path', None)
        if not isinstance(path, str):
            return None
        try:
            resolved = Path(path).resolve()
            resolved.relative_to(self.output.resolve())
            if not resolved.is_file():
                return None
            folder = self.output / 'maestro-observations' / 'screenshots'
            folder.mkdir(parents=True, exist_ok=True)
            saved = folder / f'{uuid4().hex}{resolved.suffix}'
            shutil.copyfile(resolved, saved)
            return saved.relative_to(self.output).as_posix()
        except (OSError, ValueError):
            return None

    def _tutorial_observation(self, action, page, evidence, log, native_event_ref):
        before = self._screenshot_ref(log.from_state)
        after = self._screenshot_ref(log.to_state)
        if before is None or after is None:
            self.write('Oracle', 'visual_unavailable', action_id=action.action_id,
                       reason='Native before/after screenshots are unavailable')
            return page, evidence
        # A first frame may be mid-animation. At most two read-only recaptures
        # establish a stable pair; no device action or model call is repeated.
        for attempt in range(2):
            self.write('Oracle', 'evidence_requested', action_id=action.action_id,
                       requests=('Independently recapture the tutorial spotlight without sending an event',))
            self.write('Planner', 'observe_only', action_id=action.action_id,
                       reason='Confirm a stable tutorial guide', attempt=attempt + 1)
            fresh = log.device.get_current_state()
            confirmed = self._screenshot_ref(fresh)
            if not self._belongs(fresh) or confirmed is None:
                break
            self.version += 1
            page = snapshot_from_device(self.run_id, self.version, fresh)
            self.state = refresh_observation(self.state, page, action.action_id)
            confirmed_evidence = self._save_observation(action, page, native_event_ref, fresh)
            proof = f'maestro-observations/visual-{page.state_version}.json'
            refs = (evidence, confirmed_evidence, before, after, confirmed, proof)
            self.visual_evidence = inspect_tutorial_overlay(
                self.run_id, self.state.goal_id, action.action_id, page.state_version,
                self.output / before, self.output / after, self.output / confirmed, refs)
            (self.output / proof).write_text(json.dumps(asdict(self.visual_evidence),
                                                       ensure_ascii=False), encoding='utf-8')
            self.write('Oracle', 'visual_assessed', visual=asdict(self.visual_evidence))
            evidence = confirmed_evidence
            if self.visual_evidence.status == 'PASS':
                break
            after = confirmed
        return page, evidence

    def _save_observation(self, action, page, event_ref, native=None, prefix='page'):
        folder = self.output / 'maestro-observations'
        folder.mkdir(exist_ok=True)
        # A filesystem-safe name avoids colons in action IDs on Windows.
        file = folder / f'{prefix}-{page.state_version}.json'
        file.write_text(json.dumps(dict(action_id=action.action_id, event_log=event_ref,
                                        screenshot_ref=self._screenshot_ref(native),
                                        **asdict(page)), ensure_ascii=False), encoding='utf-8')
        return file.relative_to(self.output).as_posix()

    def _observe_again(self, action, rule, page, device, original_evidence):
        feedback = Feedback(uuid4().hex, self.run_id, self.state.goal_id, action.action_id,
                            self.state.state_version, 'ORACLE_UNCERTAIN', 'Need fresh UI evidence',
                            (original_evidence,))
        outcome = collaborate_once(self.state, page, self.planner, self.data,
                                   oracle=self.observer, feedback=feedback)
        if outcome.observation is None:
            return assess(rule, self.state, page, original_evidence)
        self.state = outcome.state
        self.write('Oracle', 'evidence_requested', action_id=action.action_id,
                   requests=outcome.observation.evidence_requests)
        self.write('Planner', 'observe_only', action_id=action.action_id,
                   observation=asdict(outcome.observation))
        fresh = device.get_current_state()
        if not self._belongs(fresh):
            return assess(rule, self.state, page, original_evidence)
        self.version += 1
        page = snapshot_from_device(self.run_id, self.version, fresh)
        self.state = refresh_observation(self.state, page, action.action_id)
        prior = json.loads((self.output / original_evidence).read_text(encoding='utf-8'))
        native_event_ref = prior['event_log']
        if not native_event_ref.startswith('events/') or '..' in Path(native_event_ref).parts:
            raise ValueError('Supplemental observation must retain its native event')
        evidence = self._save_observation(action, page, native_event_ref, fresh)
        return assess(rule, self.state, page, evidence)
