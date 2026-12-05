# Phase 6 Codex CLI Self-Contained Engineering Handoff

> **Target**: General §3.2 Multi-Agent Framework Optimization (**>= +2.0 percentage points method coverage growth per tested app** in a single iteration).
> **Strict Rule**: Work ONLY from this spec and the allowlisted files below. **Do NOT explore `outputs/` or `reports/` logs.** Save quota.

---

## 1. Strict Boundaries & Working-Tree Rules

1. **Zero §3.1 Base Edits**: NEVER modify `utg_based_policy.py`, `utg_greedy_search_policy.py`, `utg.py`, `device.py`, `device_state.py`, `input_manager.py`, `llm_agent.py`, `state_cluster.py`, `androlog_monitor.py`, `cv_monitor.py`, `droidbot.py`, `input_event.py`, `adapter/`, `outputs/run-app-comparison.py`, or `outputs/timeplanner_stop_rules.py`.
2. **Preserve Existing Uncommitted Viewer Changes**: The working tree already contains uncommitted edits in:
   - `LLMDroid-Droidbot/droidbot/exploration_viewer.py`
   - `LLMDroid-Droidbot/droidbot/resources/exploration/app.js`
   - `LLMDroid-Droidbot/droidbot/resources/exploration/index.html`
   - `LLMDroid-Droidbot/droidbot/resources/exploration/style.css`
   - `tests/maestro_tests/test_exploration_viewer.py`
   NEVER revert, overwrite, or `git add` those files. Stage ONLY Phase 6 allowlisted files when committing.
3. **Zero App-Specific Hardcoding**: NO package names, activity names, resource IDs, or app-specific literals (`timeplanner`, `wikipedia`, `fing`, `com.albul.*`, `org.wikipedia*`, `com.overlook.*`) in Phase 6 code or tests. All rules must be 100% generic across Android apps.
4. **Allowed Production Files**:
   - `LLMDroid-Droidbot/droidbot/maestro/guidance_evidence.py`
   - `LLMDroid-Droidbot/droidbot/maestro/goal_selection.py`
   - `LLMDroid-Droidbot/droidbot/maestro/model_data.py`
   - `LLMDroid-Droidbot/droidbot/maestro/subtree_frontier.py`
   - `LLMDroid-Droidbot/droidbot/maestro/android_runtime.py`
5. **Allowed Docs & Tests**:
   - `documents/MAESTRO_ANDROID_SDD.md` (append concise Phase 6 section)
   - `tests/maestro_tests/test_phase6_coverage_breakthrough.py` (**NEW**)
   - `tests/maestro_tests/test_phase5_frontier_runtime.py` (update ONLY `test_frontier_hard_counter_stops_with_work_remaining` constants `(14, 6)` -> `(MAX_SUBTREE_ACTIONS, MAX_BACKTRACKS)` i.e. `(18, 8)`)
   - All existing tests in `test_model_data.py`, `test_window_chain.py`, `test_compact_guidance.py`, `test_live_navigation.py`, `test_guidance_evidence.py`, and `test_subtree_frontier.py` MUST continue passing without breaking their existing contracts!
6. **Python Environment**: Always run Python & pytest via:
   `& "D:\STUDY\Test Development\LLMDroid\.repro\venv\Scripts\python.exe" -m pytest tests -q --ignore=outputs --cov=LLMDroid-Droidbot/droidbot/maestro`

---

## 2. Exact Architecture & Contract Changes

### A. `LLMDroid-Droidbot/droidbot/maestro/guidance_evidence.py`
1. **Generic External-Risk & Structural-Hub Classifiers**:
   - `is_external_risk_control(resource_id: str | None, *labels: str) -> bool`:
     Normalize `resource_id` tail (`(resource_id or '').rpartition('/')[2]`) and each label using `_control_name(...)`. Return `True` if any matches generic external-exit / system-picker / browser / store / share / social-login patterns:
     - English: `r'\b(?:backup|create backup|restore backup|import file|share|share app|rate|rate app|donate|privacy policy|terms of service|terms and conditions|forgot password|password reset|login facebook|login google|sign in with google|sign in with facebook|stand with)\b'`
     - Localized: `r'(?:创建备份|恢复备份|导入备份|分享应用|^分享$|给应用评分|应用评分|捐款|捐赠|隐私政策|服务条款|用户协议|忘记密码|重置密码|使用\s*facebook)'`
     - Do NOT match generic in-app controls like `data`, `export tasks`, `settings`, `login`, or `sign up`.
   - `is_structural_hub_control(resource_id: str | None, *labels: str) -> bool`:
     Return `True` (when `not is_external_risk_control(resource_id, *labels)` and not `any(dismiss_action(lbl, resource_id) for lbl in labels if lbl)` and not `dismiss_action('', resource_id)`) if normalized `resource_id` tail or any normalized label matches generic structural container / settings / module / tool tokens:
     - English whole-word tokens: `r'\b(?:category|categories|cat|folder|folders|project|projects|notebook|settings|setting|preferences|pref|module|modules|tool|tools|configure|customize)\b'`
     - Localized exact/prefix labels: `r'^(?:类别|分类|创建类别|创建分类|新建类别|新建分类|设置|通用|应用设置|應用設定|模块|工具|自定义)$'`
2. **`post_restart_unreachable_states` 3-Path Replay Alignment (lines ~576-590)**:
   - In `utg_based_policy.py`, navigation replays at most `_MAESTRO_PATH_LIMIT = 3` paths (`nx.shortest_simple_paths` order: shortest + 2 alternatives).
   - Replace `itertools.islice(nx.all_simple_paths(graph, first_str, node, cutoff=10), 101)` with up to `3` shortest simple paths (`itertools.islice(nx.shortest_simple_paths(graph, first_str, node), 3)`, falling back to `itertools.islice(nx.all_simple_paths(graph, first_str, node, cutoff=10), 3)` if `nx.NetworkXNotImplemented` / exception occurs on multigraphs). That way states whose top-3 replay paths from `first_str` all bypass `seeds` through `superseded_initial` are accurately pruned as unreachable after restart.
3. **`_shortlist_tier` External-Risk Demotion (line ~661)**:
   - Insert `bool(summary.get('external_risk', False))` immediately BEFORE `bool(summary.get('saturated_hub', False))` in the `_shortlist_tier` tuple (defaults to `False` when absent so existing `test_guidance_evidence.py` tests remain 100% intact).

---

### B. `LLMDroid-Droidbot/droidbot/maestro/goal_selection.py`
1. **Normalize Leading Articles & View Nouns in `navigation_action_key` (lines ~100-135)**:
   - After stripping `via ...` suffixes, strip leading English articles `r'^(?:the|a|an)\s+'` (case-insensitive, after initial quote/whitespace strip) and expand trailing view noun stripping to `r'\s+(?:(?:bottom\s+(?:(?:navigation|nav)\s+)?)?(?:tab|page|screen|view|section))\s*$'` (then strip surrounding quotes and leading article once more) before comparing with `stem`.
   - Verify `"navigate to 'Schedule'"`, `"navigate to the schedule tab"`, and `"go to the 'Schedule' screen"` produce the exact same `navigation_action_key`.
2. **`ModelGoalSelector.choose_guidance` Instruction Update**:
   - Concisely add: `external_risk 为真表示可能跳转外部浏览器、系统文件选择器或分享/协议页的入口；仍有应用内模块、创建、表单或设置候选时避免选择它。`

---

### C. `LLMDroid-Droidbot/droidbot/maestro/model_data.py`
1. **Explicit Binding & Constraint Clarity in `ModelDataAgent._payload`**:
   - Extract `widget_id, variable_name = ModelDataAgent._binding(state, snapshot)` and include `'target_widget_id': widget_id` and `'target_variable_name': variable_name` in the returned payload dict.
   - Update `'instruction'` to state clearly:
     - `action.widget_id` MUST equal `target_widget_id` and `variable.name` MUST equal `target_variable_name` (never substitute `resource_id` or invent another variable name).
     - When `constraints` contains `ascii_only: "true"`, `value` MUST contain ONLY printable ASCII characters (`0x20..0x7E`, English words/identifiers/digits, no Chinese/non-ASCII).
     - When `target_variable_name == "search_query"`, prefer a concise 1–2 word ASCII/English query term unless page constraints require otherwise.
   - Keep `_action` and `_validate_constraints` validation strictness unchanged so every test in `test_model_data.py` passes untouched!

---

### D. `LLMDroid-Droidbot/droidbot/maestro/subtree_frontier.py`
1. **Scaled Bounded Constants**:
   - `MAX_FRONTIER_DEPTH = 3`
   - `MAX_SIBLINGS_BY_DEPTH = (8, 3, 2)`
   - `MAX_SUBTREE_ACTIONS = 18`
   - `MAX_BACKTRACKS = 8`
   - `MAX_SCROLLS_PER_FRAME = 2`
   - `STALL_BREAKER_LIMIT = 3`
   - `MAX_EXEMPLARS_PER_LIST_FAMILY = 2`
2. **`FrontierAction`, `FrontierFrame`, `SubtreeFrontierSession` Extensions (Positional-Compatible)**:
   - `FrontierAction`: keep the first 8 positional fields `(kind, widget_id, resource_id, label, family_action, is_new, is_checkable, category)` unchanged; append optional keyword-default fields `structural_priority: bool = False` and `external_risk: bool = False`.
   - `_CATEGORY_RANK = {'click': 0, 'toggle': 0, 'transit': 1, 'search': 2, 'long_press': 3, 'scroll': 4, 'back': 5}`.
   - `_heuristic_key(action)`:
     `(action.external_risk, _CATEGORY_RANK[action.category], not action.structural_priority if action.category in {'click', 'toggle'} else False, not action.is_new, not bool(action.resource_id), action.resource_id, action.label.casefold(), action.widget_id)`
     (When `external_risk=False`, `structural_priority=False`, and `category != 'transit'`, sort order matches Phase 5 identically!)
   - `_planner_action_summary(action, seen_resources)`: preserve exact 6 keys `{'widget_id', 'category', 'label', 'resource_id', 'is_new', 'novelty_hint'}`! Set `hint = 'external risk'` when `action.external_risk`, else preserve existing `'new resource'` / `'new widget'` / `'known control'`.
   - `FrontierFrame`: append optional defaults `launcher_action: FrontierAction | None = None`, `reopened_widget_ids: frozenset[str] = frozenset()`.
   - `SubtreeFrontierSession`: append optional default `pending_rescan: bool = False`.
   - In `discover_frontier_actions`: populate `structural_priority=is_structural_hub_control(action.resource_id, action.label, widget.text)` (for click/toggle categories only) and `external_risk=is_external_risk_control(action.resource_id, action.label, widget.text)`.
3. **List-Row Exemplar Deduplication in `_click_options`**:
   - Compute visible resource counts (`Counter(view.get('resource_id') for view in state.views if view.get('visible') and view.get('resource_id'))`) and check which views live inside a scrollable ancestor.
   - When multiple eligible click actions in `_click_options` belong to a repeated list-row family:
     - Either `action.resource_id` is non-empty and `resource_counts[action.resource_id] >= 3` -> family key `(action.resource_id, view.get('class'))`,
     - Or `not action.resource_id` and there are `>= 4` eligible no-resource click actions sharing `(view.get('parent'), view.get('class'))` inside a scrollable ancestor -> family key `('nores', view.get('parent'), view.get('class'))`,
     keep at most `MAX_EXEMPLARS_PER_LIST_FAMILY` (`2`) actions per family in that pass (deterministically preserving resource/label/widget order).
4. **Gateway Transit Discovery (`allow_transit: bool = False`, `exhausted_hubs: frozenset[str] | set[str] = frozenset()`)**:
   - Accept keyword arguments `allow_transit: bool = False` and `exhausted_hubs=frozenset()` in `discover_frontier_actions(...)`.
   - When `allow_transit=True` and the count of discovered non-navigation, non-`external_risk` `'click'`/`'toggle'` actions on `(state, page)` is `< 2`:
     - Inspect `graph = getattr(utg, 'G', None)`. If `graph is not None and state.state_str in graph`:
       - Compute native events per view (`_native_events_by_view(state) or {}`), views by id, and map each live click widget/view whose `identity = live_click_identity(state, page, action)` is not `None`, `identity not in attempted` (NOT yet explored by MAESTRO frontier), `not is_navigation_function(action.label)`, and `not is_external_risk_control(action.resource_id, action.label, widget.text)`.
       - Note: `action` may already have been clicked by random DFS (`previously_attempted(utg, identity) == True`, so it was excluded from `_click_options`), yet its destination in `utg.G[state.state_str]` may still have unexplored actions!
       - Check outgoing edges `(dst_str, edge_data)` in `graph[state.state_str].items()` where native click `event.get_event_str(state)` is in `edge_data.get('events', ())` (or `id(view)` matches an edge event), `dst_str != state.state_str`, `dst_state = graph.nodes[dst_str].get('state')`, same `_package_name(dst_state) == _package_name(state)`, destination cluster ID (`str(dst_state.get_cluster().get_id())` if available) is NOT in `exhausted_hubs`, AND either `(_destination_actions(dst_state, attempted)[0] or 0) > 0` or `dst_state` has an untried search input (check via `_search_option`).
       - Emit up to `2` `FrontierAction(ActionKind.CLICK, ..., category='transit', structural_priority=..., external_risk=False)` sorted deterministically (non-prior first, then resource/label/widget_id).
5. **Direct Target Liveness Validator (`is_frontier_action_live(state, page, utg, attempted_identities, action, *, allow_attempted_reopen=False)`)**:
   - Validate `action` directly against `(state, page)` WITHOUT running single-winner `rich[category]` competition:
     - Reject immediately if `state is None or page is None or page.state_id != state.state_str`.
     - `BACK`: return `True`.
     - `ENTER`: return `any(w.widget_id == action.widget_id and w.focused and w.supports(ActionKind.ENTER) for w in page.widgets)`.
     - `CLICK` (`category in {'click', 'toggle', 'transit'}`):
       - Reject if `action.widget_id in _form_submit_widget_ids(page)`.
       - Check `live_click_identity(state, page, action) == action.family_action` (`None` -> `False`).
       - If `allow_attempted_reopen`: allow `action.family_action in attempted_identities`, else require `action.family_action not in attempted_identities`.
       - If `action.category == 'transit'`: return `True`; else require `not previously_attempted(utg, action.family_action)`.
     - Rich actions (`TEXT`, `LONG_PRESS`, `SWIPE_UP`): build `views_by_id`, lookup `widget = page.find_widget(action.widget_id)` (return `False` on `KeyError`, occluded, or unsupported action), and find `(rebound, view)` in `_widget_bindings(state, live=True)` matching `action.widget_id`:
       - `LONG_PRESS`: if `action.widget_id in _form_submit_widget_ids(page)` return `False`; call `_long_press_option(state, widget, view, views_by_id, singleton_resource)`; verify option exists, `identity == action.family_action`, `identity not in attempted_identities`, and `not previously_attempted(utg, identity)`.
       - `TEXT`: call `_search_option(state, widget, view, _native_events_by_view(state) or {})`; verify option exists, `identity == action.family_action`, `identity not in attempted_identities`, and `identity not in searched_origins`.
       - `SWIPE_UP`: check `_is_vertical_scroll(rebound, view, views_by_id)` and `_scroll_option(state, rebound, view)[1] == action.family_action`.
6. **Peer-Tab / Segment Switch Detector (`is_peer_tab_switch(prior_state, prior_page, action, state, page, *, modal_opened=False) -> bool`)**:
   - Return `True` iff `action is not None and action.kind == ActionKind.CLICK and not modal_opened and prior_state is not None and state is not None and state.foreground_activity == prior_state.foreground_activity and prior_page is not None and page is not None` AND either:
     1. `_control_name` of `(action.resource_id or '').rpartition('/')[2]` OR any ancestor's `resource_id` tail / `class` tail of the clicked view in `prior_state` (lookup via `_widget_bindings(prior_state, live=True)`) matches tab/bar tokens (`_TAB_GROUP_TOKENS = {'nav tab', 'bottom nav', 'bottom navigation', 'bottom navigation view', 'bottom bar', 'navigation bar', 'tab bar', 'tab layout', 'tab strip', 'tabs', 'segmented control', 'segments layout'}` — substring match on normalized `_control_name`), **OR**
     2. On `prior_page`, the clicked `prior_widget` has `not prior_widget.selected and not prior_widget.checkable`, and on `page` a visible non-checkable control with matching `widget_id` OR matching non-empty `(resource_id, text)` now has `selected=True` while at least one other visible non-checkable `button`/`clickable` widget on `page` (excluding system nav/up buttons) has `selected=False` and was previously `selected=True` on `prior_page` (or shares a peer tab bar container).

---

### E. `LLMDroid-Droidbot/droidbot/maestro/android_runtime.py`
1. **Same-Cluster Live Read-Only Click Shortcut**:
   - Initialize `self._last_sources_by_id = {}` and `self._navigation_dispatch_counts = Counter()` in `AndroidRuntime.__init__`. Store `self._last_sources_by_id = sources_by_id` inside `_rank_guidance`.
   - Implement `_live_same_cluster_click_matches(self, candidate, current_state, page, sources_by_id, clusters=None) -> bool`:
     Returns `True` iff:
     - `page is not None` and `self._belongs(current_state)` and `candidate.run_id == page.run_id`
     - `not is_navigation_function(candidate.function)`
     - `bound = bound_single_step(candidate)` is `f'click:{candidate.target_widget_id}'`
     - `source = sources_by_id.get(candidate.candidate_id)` has `source_state = getattr(source, 'state', None)` with `getattr(source_state, 'foreground_activity', None) == current_state.foreground_activity`
     - `current_cluster = self._observed_cluster_id(current_state, clusters)` is not `None` and equals `candidate.target_cluster_id`
     - Live `widget = next((w for w in page.widgets if w.widget_id == candidate.target_widget_id), None)` has non-empty app-owned `widget.resource_id` (`widget.resource_id.startswith(f'{self.app.package_name}:id/')`), occurring once among `view.get('visible')` views of `current_state`
     - `not is_commit_control(widget, candidate.function)` and `not dismiss_action(candidate.function, widget.resource_id)`
     - `anchor_problem(candidate, page, ((ActionKind.CLICK, candidate.target_widget_id),)) is None`
   - In `_rank_guidance`:
     `present = page is not None and (state_id == current_id or live_navigation_matches(candidate, page, controls) or self._live_same_cluster_click_matches(candidate, current, page, sources_by_id, clusters=all_clusters))`
   - In `live_navigation_available(self, device_state)`:
     Also check `self._live_same_cluster_click_matches(self.candidate, device_state, page, self._last_sources_by_id)` alongside `live_navigation_matches(self.candidate, page, controls)`.
2. **`external_risk` Summary & Navigation Repeat Cap**:
   - In `_rank_guidance`: compute `external_risk = is_external_risk_control(anchor.resource_id, candidate.function, anchor.text)`; multiply `score *= 0.25` when `external_risk` is `True`; include `'external_risk': external_risk` in `summaries[candidate.candidate_id]`.
   - In `_on_event_result`: when `record.dispatched` and `self._frontier_session is None` and `self.candidate is not None`:
     `nav_key = navigation_action_key(self.candidate)` -> if `nav_key is not None` and `action.kind == ActionKind.CLICK` and `action.widget_id == self.candidate.target_widget_id`: `self._navigation_dispatch_counts[nav_key] += 1`.
   - In `_rank_guidance`: include in `verified` check:
     `or (navigation_key is not None and (self._navigation_dispatch_counts[navigation_key] >= 2 or (self._navigation_dispatch_counts[navigation_key] >= 1 and candidate.target_cluster_id in self._frontier_exhausted_hubs)))`
3. **Post-Chain Live-Frontier Fallback & Retry `scroll_only` Fix**:
   - In `select(...)`:
     - Update `retry` fallback condition:
       `not any(summary['current_page'] and not summary['dismiss_action'] and not summary['scroll_only'] for _, summary in summaries)`
     - Inside `if compact and not ambiguous_ids:` -> `if chain:`, right before BOTH `window_chain_skipped` early returns (`fresh_destination_preserved` and `no_eligible_chain_candidates`):
       Check `if not self._window_live_fallback_used and self._guidance_budget.events_left >= 10 and page is not None and current_state_id is not None:`:
       call `fallback = self._activate_live_frontier(current, page, current_state_id, allow_transit=True)` and if `fallback is not None`: return `fallback`! (Do NOT log `window_chain_skipped` if fallback activates; DO keep `window_chain_skipped` unchanged when `events_left < 10`, preserving `test_window_chain.py`.)
     - In `_activate_live_frontier(self, state, page, state_id, *, allow_transit=True)`: call `discover_frontier_actions(state, page, self.utg, self._attempted_follow_ups, allow_search=budget.model_calls_left > 0, allow_transit=allow_transit, exhausted_hubs=self._frontier_exhausted_hubs)`. Also set `self._active_live_frontier_reopen = ...` N/A; keep existing return signature cleanly.
     - In `_frontier_frame` (`depth == 0`) and `_rescan_frontier` (`frame.depth == 0`): pass `allow_transit=True, exhausted_hubs=self._frontier_exhausted_hubs` to `discover_frontier_actions(...)`.
4. **1-Time `ModelDataAgent` Repair Retry in `_prepare`**:
   - In `_prepare`, after `outcome = collaborate_once(...)`:
     If `outcome.result.kind != DecisionKind.ACTION and outcome.result.reason == '角色提案未通过校验' and (self.state.current_subgoal or '').startswith('generate:') and self.state.budget.model_calls_left > 0`:
     Parse `widget_id, _, var_name = self.state.current_subgoal.partition(':')[2].partition('=')`; construct `repair_feedback = Feedback(uuid4().hex, self.run_id, self.state.goal_id, self.state.last_action.action_id if self.state.last_action else 'repair', self.state.state_version, 'DATA_FAILURE', f'Must return action.widget_id={widget_id} and variable.name={var_name} satisfying constraints', ())`; emit `self.write('Data', 'proposal_repair_retry', step=self.state.current_subgoal)`; reset `self.state = self.state._updated(status=GoalStatus.ACTIVE)` and call `outcome = collaborate_once(self.state, snapshot, self.planner, self.data, feedback=repair_feedback)` once. Update `self.state = outcome.state`.
5. **Frontier Resilience, Peer-Tab Re-Anchor, Menu Reopen, & Async Progress Settle**:
   - **Check `pending_rescan` first in `_prepare`**:
     When `self._frontier_session is not None and self._frontier_session.pending_rescan`:
     Clear `self._frontier_session = replace(self._frontier_session, pending_rescan=False)` and clear `self.state = None` (so placeholder `rescan` GoalState is retired cleanly), then call `self._route_frontier_result(self._guidance_budget, device_state, snapshot, None)`. If `self.state is None`: return `None`. Otherwise proceed directly to `_prepare` execution using the newly scheduled `self.state`!
   - **Direct target liveness check**: in `_frontier_action_is_live(self, device_state, snapshot, action)`:
     Check `frame_reopen = self._frontier_session is not None and action.widget_id in self._frontier_session.frames[-1].reopened_widget_ids` and delegate to `is_frontier_action_live(device_state, snapshot, self.utg, self._attempted_follow_ups, action, allow_attempted_reopen=frame_reopen)`.
   - **Single non-live frontier item skip on same page**: in `_prepare`:
     If `self._active_follow_up is not None and not self._follow_up_is_live(device_state, snapshot)`:
     When `snapshot.state_id == self._active_follow_up.page_id and self._frontier_session is not None and self._frontier_session.active_action is not None`:
     save `bad_action = self._frontier_session.active_action`, `self._attempted_follow_ups |= {bad_action.family_action}`, `self._frontier_session = replace(self._frontier_session, active_action=None)`, call `self.finish('BLOCKED', 'The follow-up target or its destination changed before preparation', keep_frontier=True)`, then call `self._rescan_frontier(self._guidance_budget, device_state, snapshot, None)`; if `self.state is None` return `None`. (If `snapshot.state_id != self._active_follow_up.page_id`, keep existing `self.finish('BLOCKED', ...)` with `keep_frontier=False` and return `None`.)
   - **Follow-up reactive form failure survival**:
     Whenever `self._reactive_form_parent_goal_id is not None and self._frontier_session is not None and self._frontier_session.suspended_for_form` fails (`_prepare` outcome failure, `bind_event` error, `advance_reactive_form` error, or `assess_reactive_form` `status != 'PASS'`) while `self._belongs(device_state)`: finish with `keep_frontier=True`, clear `self._frontier_session = replace(self._frontier_session, suspended_for_form=False)`, and call `self._rescan_frontier(self._guidance_budget, device_state, snapshot, None)` so the parent hub resumes instead of killing the frontier!
   - **`recoverable_missing` survival when parent queue has work**:
     In `_on_event_result`, when `recoverable_missing` is `True` and `self._active_follow_up is not None` and `self._frontier_session is not None` and `any(frame.queue for frame in self._frontier_session.frames)`:
     save `budget = self.state.budget`, call `self.finish('UNKNOWN', _READONLY_MISSING_TO_STATE_REASON, keep_frontier=True)`, update `self._frontier_session = replace(self._frontier_session, pending_rescan=True, active_action=None)`, and set `self.state = GoalState(self.run_id, f'{self._frontier_session.parent_goal_id}:rescan', self.version, subgoals=('back:android:back',), budget=budget)` so `utg_based_policy` stays in `TEST_FUNCTION` mode and invokes `prepare(fresh_state)` on the next tick!
   - **Peer-Tab Same-Depth Re-Anchor**:
     Pass `prior_state=prior_state` from `_advance_frontier` into `_route_frontier_result(...)`. Before checking `depth + 1` in `_route_frontier_result`, check `is_peer_tab_switch(prior_state, prior, action, state, page, modal_opened=modal_opened)`. When `True`, update `frame` in place at `frame.depth`:
     `self._set_frontier_frame(replace(frame, hub_state_id=page.state_id, hub_structure=structure, scrolls_done=0, search_done=False, long_press_done=False))`
     and call `self._rescan_frontier(budget, state, page, evidence)` — NEVER push `depth + 1` or press `BACK`!
   - **In-App Backtrack Re-Anchor**:
     In `_complete_frontier_back`: when `changed` is `True` and no exact `frame` matched, if `self._belongs(state)` and `state.foreground_activity == session.frames[0].hub_activity`:
     shrink `frames` by popping the top frame (`new_frames = session.frames[:-1] or session.frames[:1]`), replace `new_frames[-1]` with updated `hub_state_id=page.state_id, hub_structure=getattr(state, 'structure_str', '')`, update `self._frontier_session = replace(session, frames=new_frames, pending_backtrack=False, last_backtrack_state_id=None)`, and call `self._rescan_frontier(budget, state, page, evidence)`! (When `not changed`, preserve the exact 2-noop stop behavior.)
   - **1-Time Menu/Overlay Launcher Reopen**:
     When pushing a `child` frame in `_route_frontier_result`: if `action is not None and action.kind == ActionKind.CLICK and prior_state is not None and state.foreground_activity == prior_state.foreground_activity` and `sum(1 for a in child.queue if not a.external_risk and a.category in {'click', 'toggle'}) >= 2`: store `child = replace(child, launcher_action=action)`.
     Later, in BOTH `_route_frontier_result` (when returning up to an ancestor `frame` from child `index + 1` without `BACK`) AND `_complete_frontier_back` (when returning via `BACK` from popped child `popped_frame` to parent `frame`): if `popped_frame.launcher_action is not None`: check `launcher = popped_frame.launcher_action`, if `popped_frame.siblings_done < popped_frame.max_siblings` and `any(not a.external_risk and a.category in {'click', 'toggle'} and a.widget_id in parent_or_child... )` -> specifically: check `popped_frame.queue` has untried non-external `click`/`toggle` actions (remember items remain on `popped_frame.queue` until popped, OR exclude tried ones — checking `any(not a.external_risk and a.category in {'click', 'toggle'} for a in popped_frame.queue)`) AND `launcher.widget_id not in target_parent.reopened_widget_ids`:
     remove `launcher.family_action` from `self._attempted_follow_ups`, add `launcher.widget_id` to `target_parent.reopened_widget_ids`, and prepend `launcher` onto `target_parent.queue` (rebuilt via `_rescan_frontier` / frame update) so it executes once more to reopen the FAB menu / drawer / popup!
   - **Async `ProgressBar` Settle**:
     In `_on_event_result`, immediately before computing `page` and `evidence` (or right after `page` is computed when `device_state` is non-None), when `self._active_follow_up is not None and action.kind in {ActionKind.TEXT, ActionKind.ENTER, ActionKind.CLICK} and self._belongs(device_state) and self._to_state_recapture_delay > 0`:
     check if any visible view in `getattr(device_state, 'views', ())` has `'progressbar' in (view.get('class') or '').casefold()`. If so, up to `2` times sleep `self._to_state_recapture_delay` and call `device.get_current_state()`, updating `device_state` and `event_log.to_state` (and saving `event_log` views/log if needed, reusing `_save` pattern) while ProgressBar stays visible and recaptured state belongs to the tested app.
   - **Follow-up `search` & `transit` cleanup**:
     - For `search` (`ActionKind.TEXT`) followed by `ENTER`, mark `_attempted_follow_ups |= {action.family_action}` once (`ENTER` does not re-add it), and do not mark `search` as `failed` just because `ENTER` on a live-filtering box returned `UNKNOWN` (`ui_change` unchanged).
     - Ensure `_complete_primary` also tracks `_live_frontier_action` `visited_clusters` and passes `allow_transit=True` cleanly.

---

## 3. Verification & Selective Commit Protocol (Stage A)

1. Write RED tests first in `tests/maestro_tests/test_phase6_coverage_breakthrough.py`:
   - Test `is_external_risk_control` and `is_structural_hub_control` (including boundary cases: `data`, `export tasks`, `backup`, `share`, `rate`, `donate`, `forgot_password`, `settings`, `category`, `tools`, zero app-specific hardcoding).
   - Test `post_restart_unreachable_states` respects the 3-path replay limit (`>3` alternative paths don't keep unreachable onboarding alive).
   - Test `navigation_action_key` collapses `'Schedule'` / `'the schedule tab'` / `"the 'Schedule' screen"`.
   - Test `ModelDataAgent._payload` includes `target_widget_id`, `target_variable_name`, ASCII guidance, and `AndroidRuntime._prepare` performs 1 repair retry on `'角色提案未通过校验'`.
   - Test `is_frontier_action_live` allows non-winning `'更多选项'` (`resource_id=''`) `LONG_PRESS` even when `fab` exists, and `_prepare` skips a single stale follow-up on the same page without killing frontier.
   - Test `is_peer_tab_switch` + `_route_frontier_result` keeps peer bottom/top tab clicks at `depth=0` and NEVER pushes `depth=1` or emits `BACK`; also test `_complete_frontier_back` in-app re-anchor (when `changed=True` stays in app) vs 2-noop stop (when `changed=False`).
   - Test `MAX_EXEMPLARS_PER_LIST_FAMILY = 2` deduplicates repeated list rows cleanly while keeping `discover_frontier_actions` rich actions working.
   - Test `allow_transit=True` surfaces gateway controls whose UTG destinations hold unexplored child actions even when previously clicked outside MAESTRO, and test 1-time menu/FAB launcher reopen (`reopened_widget_ids`).
   - Test `_live_same_cluster_click_matches` resolves same-cluster singleton read-only click live (`route_actions=0`), and test `_navigation_dispatch_counts >= 2` deprioritizes repeated navigation across windows.
   - Test post-`chain` live-frontier fallback activates when `chain` has no candidates and `events_left >= 10` (preserving `events_left < 10` tests), plus `recoverable_missing` survival via `pending_rescan`, follow-up reactive-form failure survival, and async `ProgressBar` settle recapture.
2. Update `tests/maestro_tests/test_phase5_frontier_runtime.py` ONLY at `test_frontier_hard_counter_stops_with_work_remaining` to import `(MAX_SUBTREE_ACTIONS, MAX_BACKTRACKS)` instead of hardcoded `(14, 6)`.
3. Implement all changes cleanly across the 5 `maestro/` modules and append concise Phase 6 documentation to `documents/MAESTRO_ANDROID_SDD.md`.
4. Run full test & coverage gate:
   `& "D:\STUDY\Test Development\LLMDroid\.repro\venv\Scripts\python.exe" -m pytest tests -q --ignore=outputs --cov=LLMDroid-Droidbot/droidbot/maestro`
   Must pass 100% (`0` failed) with `>= 90%` statement coverage.
5. Self-audit & selective commit:
   - `git diff --check` passes cleanly.
   - ZERO §3.1 base modifications; ZERO app-specific literals.
   - Stage & commit ONLY Phase 6 files (`LLMDroid-Droidbot/droidbot/maestro/*`, `tests/maestro_tests/test_phase6_coverage_breakthrough.py`, `tests/maestro_tests/test_phase5_frontier_runtime.py`, `documents/MAESTRO_ANDROID_SDD.md`, `documents/PHASE6_CODEX_HANDOFF.md`).
   - Verify via `git status -s` AFTER committing that the 5 `exploration_viewer` working-tree files remain untouched (`M`).
