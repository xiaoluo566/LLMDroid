# Phase 5 Codex CLI Self-Contained Engineering Handoff

> **Target**: General §3.2 Multi-Agent Framework Optimization (**>= +2.0 percentage points method coverage growth per tested app** in a single iteration).
> **Strict Rule**: Work ONLY from this spec and the allowlisted files below. **Do NOT explore `outputs/` or `reports/` logs.** Save quota.

---

## 1. Strict Boundaries & Working-Tree Rules

1. **Zero §3.1 Base Edits**: NEVER modify `utg_based_policy.py`, `utg.py`, `device.py`, `device_state.py`, `input_manager.py`, `llm_agent.py`, `state_cluster.py`, `cv_monitor.py`, `droidbot.py`, `input_event.py`, `adapter/`, `outputs/run-app-comparison.py`, or `outputs/timeplanner_stop_rules.py`.
2. **Preserve Existing Uncommitted Viewer Changes**: The working tree already contains uncommitted edits in:
   - `LLMDroid-Droidbot/droidbot/exploration_viewer.py`
   - `LLMDroid-Droidbot/droidbot/resources/exploration/*`
   - `tests/maestro_tests/test_exploration_viewer.py`
   NEVER revert, overwrite, or `git add` those files. Stage ONLY Phase 5 allowlisted files when committing.
3. **Zero App-Specific Hardcoding**: NO package names, activity names, resource IDs, or app-specific literals (`timeplanner`, `wikipedia`, `fing`, etc.) in Phase 5 code or tests. All rules must be 100% generic across Android apps.
4. **Allowed Production Files**:
   - `LLMDroid-Droidbot/droidbot/maestro/schemas.py`
   - `LLMDroid-Droidbot/droidbot/maestro/data_agent.py`
   - `LLMDroid-Droidbot/droidbot/maestro/graph.py`
   - `LLMDroid-Droidbot/droidbot/maestro/android_oracle.py`
   - `LLMDroid-Droidbot/droidbot/maestro/android_bridge.py`
   - `LLMDroid-Droidbot/droidbot/maestro/guidance_follow_up.py`
   - `LLMDroid-Droidbot/droidbot/maestro/guidance_evidence.py`
   - `LLMDroid-Droidbot/droidbot/maestro/reactive_form.py`
   - `LLMDroid-Droidbot/droidbot/maestro/subtree_frontier.py` (**NEW**)
   - `LLMDroid-Droidbot/droidbot/maestro/goal_selection.py`
   - `LLMDroid-Droidbot/droidbot/maestro/android_runtime.py`
5. **Allowed Docs & Tests**:
   - `documents/MAESTRO_ANDROID_SDD.md` (append Phase 5 section)
   - `tests/maestro_tests/test_subtree_frontier.py` (**NEW**)
   - `tests/maestro_tests/test_phase5_frontier_runtime.py` (**NEW**)
   - Existing tests impacted by intentional Phase 5 contract updates (`tests/maestro_tests/test_window_chain.py`, `tests/maestro_tests/test_guidance_follow_up_runtime.py`, `tests/maestro_tests/test_reactive_form.py`, `tests/maestro_tests/test_android_oracle.py` if needed).
6. **Python Environment**: Always run Python & pytest via:
   `& "D:\STUDY\Test Development\LLMDroid\.repro\venv\Scripts\python.exe" -m pytest tests -q --ignore=outputs --cov=LLMDroid-Droidbot/droidbot/maestro`

---

## 2. Exact Architecture & Contract Changes

### A. System `BACK` Action & Rich Action Support
1. **`schemas.py`**:
   - Add `BACK = "BACK"` to `ActionKind`. Keep `Budget` defaults `(events_left=40, model_calls_left=12, replans_left=2)` unchanged.
2. **`data_agent.py`**:
   - In `RuleBasedDataAgent.propose`: when `kind == ActionKind.BACK`, do NOT require `snapshot.find_widget(widget_id)` or `widget.supports(kind)`; construct `ActionProposal(action_id=..., kind=ActionKind.BACK, widget_id=widget_id or "android:back", source_state_version=snapshot.state_version)`.
3. **`graph.py`**:
   - In `_accept_action`: if `action.kind != ActionKind.BACK`, keep widget lookup and `widget.supports(action.kind)`; if `action.kind == ActionKind.BACK`, accept without widget lookup.
4. **`android_oracle.py`**:
   - In `propose_rule`: if `action.kind == ActionKind.BACK`, do NOT call `before_snapshot.find_widget(action.widget_id)`; emit `AndroidRule(..., kind='ui_change', widget_id=action.widget_id, resource_id=None, ..., expected_text=None, swipe_baseline=None)`.
   - In `AndroidOracle.evidence_requests`: support `BACK` cleanly (`Capture UI state after BACK`).
5. **`android_bridge.py`**:
   - In `bind_event(action, state, snapshot, goal_state)`: after validating `goal_state` and `state.state_str == snapshot.state_id`, if `action.kind == ActionKind.BACK`, return `_key_event_class()(name="BACK")` immediately without widget lookup.

### B. Toggle Unlock, Overflow Menu Support, & Anti-Fragile Shortlisting
1. **`guidance_follow_up.py`**:
   - In `live_click_identity(state, page, action)`: change:
     `or widget.selected or widget.checked`
     to:
     `or (widget.selected and not widget.checkable)`
     so untried `checkable` toggles (`Switch`/`CheckBox`/`RadioButton`/`ToggleButton`, including default `checked=True` preferences) can be toggled once (still blocked after 1 attempt by `attempted_follow_ups` and `previously_attempted(utg, identity)`).
   - Also keep non-checkable `widget.selected == True` blocked as before.
   - Keep `MAX_FOLLOW_UP_STEPS = 3`, `is_commit_control`, `previously_attempted`, and `live_follow_up_actions` backward-compatible.
2. **`guidance_evidence.py`**:
   - In `_follow_up`:
     - Allow generic overflow menu buttons when `not resource` AND `_control_name(description)` is in `{'more options', 'overflow', 'options', 'menu'}` or `description.strip() in {'更多选项', '选项', '菜单'}` (treated as named label even though `_GENERIC_NAMES` might otherwise reject `'menu'`/`'options'` — keep `_follow_up` returning a valid `FollowUpAction`).
     - Reject pure-numeric non-resource labels (`not resource and re.fullmatch(r'\d{1,4}', label)`) so calendar year grids (`2001..2029`) never pollute `follow_up_actions` or live frontier clicks.
   - Add `effective_route_cost(route_actions: int) -> float`:
     - `if route_actions <= 0: return 1.0`
     - `if route_actions <= 3: return 1.0 + route_actions`
     - `if route_actions <= 5: return 1.0 + 2.0 * route_actions`
     - `return 1.0 + 4.0 * route_actions`
     (Preserves `1 / (cost + 1)` exact math for `route_actions <= 3` while penalizing fragile `6+` routes.)
   - In `guidance_shortlist` & `_shortlist_tier`:
     - Support optional summary keys `saturated_hub` (bool, default `False`) and `unvisited_module` (bool, default `False`):
       - Place `bool(summary.get('saturated_hub', False))` as a deprioritization flag inside `_shortlist_tier` (after `dismiss_action` / `anchor_missing` / `stale`, before normal healthy candidates), and `not bool(summary.get('unvisited_module', False))` as a preference tie-breaker in `_shortlist_tier` or greedy key.
     - When `observed` is non-empty, if healthy short-route candidates (`summary['route_actions'] <= 4`) exist alongside long-route candidates (`summary['route_actions'] >= 6`), ensure short-route healthy candidates are not starved out by reserving up to `min(3, limit, len(short_routes))` slots for `route_actions <= 4` before filling from `route_actions >= 6` (without breaking any existing `prefer_current_page` / `creation_slots` / `reserved` invariants).
3. **`reactive_form.py`**:
   - Set `MAX_FORM_INPUTS = 4` (clamped dynamically in `begin_reactive_form` by `min(MAX_FORM_INPUTS, len(form.fields), max(0, state.budget.events_left - 1), state.budget.model_calls_left)`).
   - Expand `_SUBMIT` with `'next'`, `'continue'`, `'accept'`, `'check'`, `'下一步'`, `'继续'` (note `_NEGATIVE` and `fields` + `len(submits) == 1` still guard against false positives).

### C. New Hub-and-Spoke Subtree Frontier Engine (`subtree_frontier.py`)
Create `LLMDroid-Droidbot/droidbot/maestro/subtree_frontier.py` implementing:
- **Constants**:
  - `MAX_FRONTIER_DEPTH = 3`
  - `MAX_SIBLINGS_BY_DEPTH = (6, 2, 1)`
  - `MAX_SUBTREE_ACTIONS = 14`
  - `MAX_BACKTRACKS = 6`
  - `MAX_SCROLLS_PER_FRAME = 2`
  - `STALL_BREAKER_LIMIT = 3`
- **Dataclasses**:
  - `FrontierAction(kind: ActionKind, widget_id: str, resource_id: str, label: str, family_action: tuple, is_new: bool, is_checkable: bool, category: str)` where `category in {'click', 'toggle', 'search', 'scroll', 'long_press', 'back'}`.
  - `FrontierFrame(depth: int, hub_state_id: str, hub_activity: str, hub_structure: str, queue: tuple[FrontierAction, ...], siblings_done: int = 0, max_siblings: int = 6, scrolls_done: int = 0, long_press_done: bool = False, search_done: bool = False, prior_widget_ids: frozenset[str] = frozenset(), prior_resource_ids: frozenset[str] = frozenset())`.
  - `SubtreeFrontierSession`: tracks `parent_goal_id`, `frames: list[FrontierFrame]`, `total_actions: int`, `backtracks: int`, `stall_streak: int`, `active_action: Optional[FrontierAction]`, `pending_backtrack: bool`, `last_backtrack_state_id: Optional[str]`, `pending_search_enter_widget: Optional[str]`, `suspended_for_form: bool`, `seen_state_signatures: set[str]`.
- **Generic Rich Action Discovery (`discover_frontier_actions(...)`)**:
  For live `(state, page, utg, attempted_identities)`:
  1. **Clicks & Checkable Toggles**: reuse safe filtering rules from `_destination_actions` / `_follow_up` / `live_click_identity` (excluding dismiss, commit, furniture, occluded, pure-numeric non-resource IDs, already attempted `family_action` in `utg` or `attempted_identities`, and `widget.selected and not widget.checkable`). Category is `'toggle'` if `widget.checkable` else `'click'`. Allow overflow triggers (`更多选项` / `more options` / `overflow`) even with empty `resource_id`. `is_new` is `True` when `widget_id not in prior_widget_ids and (not resource_id or resource_id not in prior_resource_ids)`.
  2. **Search Inputs** (`allow_search=True`): visible, non-occluded, `editable` `TEXT` field matching `reactive_form._is_search_input(widget)` not yet attempted via `_text_origin(state, ...)` / `attempted_identities`. Max 1 per frame, `category='search'`.
  3. **Vertical Scroll Containers** (`allow_scroll=True`): visible, non-occluded widget with `widget.scroll_axis in {'vertical', 'both'}` and `ActionKind.SWIPE_UP in widget.allowed_actions`, `category='scroll'`. Not excluded by `_furniture` checks except skip tiny horizontal tab bars / date header pickers (`_FURNITURE_GROUPS`). Pick at most 1 primary vertical scroll container per frame.
  4. **Long-Press Content Items** (`allow_long_press=True`): visible, non-occluded, non-editable, non-navigation, non-furniture, non-commit widget supporting `ActionKind.LONG_PRESS` whose `(state, view, ActionKind.LONG_PRESS)` family action has not been tried yet. Max 1 per frame, `category='long_press'`.
- **Heuristic Ranking (`rank_frontier_actions_heuristic(actions)`)**:
  Order tuple: `(cat_rank, not action.is_new, not bool(action.resource_id), action.resource_id, action.label.casefold(), action.widget_id)` where `cat_rank`: `'click'/'toggle' -> 0`, `'search' -> 1`, `'long_press' -> 2`, `'scroll' -> 3`.
- **Optional Rich-Hub `FrontierPlanner`**:
  - `FrontierPlanner(backend, timeout_seconds=12.0)`: `plan_hub(run_id, goal_id, page, actions, budget, request_id, seen_activities, seen_resources)`:
    - Consumes 1 model call from `budget` (`Request role='planner_frontier'`, mapped to trace role `'Planner'`).
    - Sends compact summary of up to 16 candidate actions (`widget_id, category, label, resource_id, is_new, novelty_hint`).
    - Expects strict JSON `{"ordered_widget_ids": [...]}` matching a subset of valid `widget_id`s.
    - Returns `(ordered_actions, updated_budget)`. On ANY timeout/error/invalid format, logs nothing fatal and falls back safely to `rank_frontier_actions_heuristic(actions)`.

### D. `goal_selection.py`
- Concisely update `ModelGoalSelector.choose_guidance` instruction to state:
  - `unvisited_module=True` means its target Activity has not been explored yet; prefer unlocking new modules when no urgent `container_creation`/`open_form_submit` exists.
  - `saturated_hub=True` means that destination hub already received extensive exploration; prefer fresh destinations.
  - Long routes (`route_actions >= 6`) have much higher replay failure rates than `current_page` (`route_actions == 0`) or short routes (`route_actions <= 4`); prefer short/live routes unless none exist.

### E. `android_runtime.py` Runtime Integration
1. **Budget & Window Caps**:
   - Under compact mode (`select(..., retry=False, chain=False)`), initialize `self._guidance_budget = Budget(events_left=40, model_calls_left=16, replans_left=2)`. (Non-compact / canary paths keep `Budget()` defaults.)
   - Raise `MAX_WINDOW_GOALS = 5`.
   - Track window-level state: `_window_dispatched_any: bool`, `_window_zero_novelty_goals: int`, `_window_live_fallback_used: bool`.
   - Track cross-window frontier memory: `_frontier_seen_activities: set[str]`, `_frontier_seen_structures: set[str]`, `_frontier_seen_resources: set[str]`, `_frontier_hub_visits: Counter[str]`, `_frontier_session: Optional[SubtreeFrontierSession]`.
   - Record current page's Activity/structure/resources whenever observing device states in tested app (`_record_observed_novelty(state, page)`), returning `bool` whether anything new (`activity`, `structure_str`, `state_str`, or app `resource_id`) was discovered.
2. **Scoring & Summaries in `_rank_guidance`**:
   - Compute `unvisited_module = bool(target_activity and target_activity not in self._frontier_seen_activities)` and `saturated_hub = bool(candidate.target_cluster_id and self._frontier_hub_visits[candidate.target_cluster_id] >= 2)`.
   - Compute `score = 0 if (deprioritized or is_dismiss) else len(follow_up) / effective_route_cost(cost)` (multiply by `1.25` when `unvisited_module` and by `0.5` when `saturated_hub`).
   - Include `'unvisited_module': unvisited_module` and `'saturated_hub': saturated_hub` in `summaries[candidate.candidate_id]`.
3. **Zero-Waste Live-Frontier Fallback**:
   - In compact `select(...)`: when `(retry and not any(summaries[c.candidate_id]['current_page'] and not summaries[c.candidate_id]['dismiss_action'] for c in candidates))` OR `(not retry and not chain and not candidates)`, if `not self._window_live_fallback_used` and `self._belongs(current)` and `page is not None` and `current_state_id is not None`:
     - Run `discover_frontier_actions(current, page, utg, self._attempted_follow_ups)` (clicks/toggles/search/scroll/long_press).
     - If non-empty: set `self._window_live_fallback_used = True`, synthesize a grounded `GoalCandidate` at `state_id=str(current_state_id)` pointing to the top ranked live action (`target_widget_id=top.widget_id`, `function=f"explore live screen '{top.label or top.category}'"`) — wait: if top is `ActionKind.CLICK`, it naturally executes that live click (`bind_event` -> `PASS` -> triggers full `SubtreeFrontierSession`!). If top is `ActionKind.SWIPE_UP` / `ActionKind.LONG_PRESS` / `ActionKind.TEXT`, handle seamlessly (`TEXT` uses `generate:<widget_id>=search_query`, `SWIPE_UP`/`LONG_PRESS` bind directly via `step_binding`). Activate via `_activate_goal` (0 LLM selection calls spent!) and return it!
     - Write trace `'Planner', 'live_frontier_fallback_activated', state_id=str(current_state_id), live_action_count=len(live_actions)`.
4. **Hub-and-Spoke `SubtreeFrontierSession` Execution**:
   - When a primary goal finishes with `verdict.status == 'PASS'` in compact mode (for ANY of: `navigation`, `single_revealed_click`, `open_view`, `tutorial_list`, `creation_workflow`, `reactive_form`, `_planned_form_passed`, or `live_frontier_fallback`), AND budget remains (`events_left >= 1`), initialize/start `SubtreeFrontierSession` rooted at the resulting destination `page` (`depth=0`) instead of only running 3 blind steps!
   - Also keep `_active_follow_up` compatibility & trace compatibility: emit `follow_up_planned` (with extra `frontier_depth`, `frontier_category`) and `follow_up_finished` so `exploration_viewer.py` and `timeplanner_stop_rules.py` work unchanged!
   - **Step loop in `_on_event_result` when frontier is active**:
     - Measure step novelty (`ui_changed = page is not None and (page.state_id != prior_page.state_id or new_resources/widgets appeared)` and update `stall_streak`).
     - **If search `TEXT` just completed** cleanly and `page` still has that editable focused widget supporting `ActionKind.ENTER`: immediately dispatch `enter:{widget_id}` next (1 micro-step) before opening/scanning search results!
     - **If a reactive form opened** (`detect_reactive_form(prior_page, page) is not None` and budget suffices): suspend frontier (`session.suspended_for_form = True`), complete `reactive_form` steps, and upon `reactive_form` finish, **resume** `SubtreeFrontierSession` if budget remains!
     - **Hub-and-Spoke Backtrack Decision**:
       - If action stayed on SAME `(activity, structure_str)` (e.g. toggle, overflow, scroll revealed items, same-screen panel): scan newly revealed untried actions at current frame; enqueue new items ahead of scroll!
       - If action navigated DEEPER (`state_id != hub_state_id` and `(activity, structure)` changed or modal/detail opened):
         - If `depth + 1 < MAX_FRONTIER_DEPTH` and child screen has `>= 1` newly revealed safe action (`is_new` or new screen), push a child `FrontierFrame(depth=depth + 1, max_siblings=MAX_SIBLINGS_BY_DEPTH[depth + 1], ...)`; otherwise if `depth + 1 >= 1`, plan **1 `ActionKind.BACK` step** (`back:android:back`, incrementing `session.backtracks`) to return to parent hub!
       - When backtracking returns (`pending_backtrack == True`): if `page.state_id == parent.hub_state_id` OR `(page.foreground_activity == parent.hub_activity and back on hub)`, continue popping remaining queued siblings on that parent `FrontierFrame`! If `BACK` failed twice without returning (`no-op back`), pop the stale frame instead of looping `BACK`!
       - **Hard Circuit Breakers**: Stop frontier cleanly when ANY holds:
         `budget.events_left <= 0`, `session.total_actions >= MAX_SUBTREE_ACTIONS`, `session.backtracks >= MAX_BACKTRACKS`, `session.stall_streak >= STALL_BREAKER_LIMIT`, or stack is empty (all frames exhausted). Do NOT press `BACK` when `depth == 0`.
   - **Read-Only Recovery Safety**:
     - Update `_is_recoverable_missing_to_state` so `self._frontier_session is not None` + any read-only `ActionKind` in `{CLICK, LONG_PRESS, SWIPE_UP, SWIPE_DOWN, SWIPE_LEFT, SWIPE_RIGHT, BACK}` (non-commit/non-submit/non-editable) returns `True` cleanly without setting `self.uncertain_write = True`.
5. **Resilient `claim_window_chain()`**:
   - In compact mode, allow chaining if:
     - `not self.uncertain_write`
     - `not self._window_chain_pending`
     - `self._guidance_retry_reason is None`
     - `self._window_goals_completed < MAX_WINDOW_GOALS` (`5`)
     - `self._window_zero_novelty_goals < 2`
     - `(self._window_last_goal_passed or self._window_dispatched_any)`
     - `self._guidance_budget.events_left >= 6`
     - `self._guidance_budget.model_calls_left >= 2`
   - In `select(..., chain=True)`: keep the existing `_destination_has_fresh_work` protection only while current destination actually has untried non-navigation clicks AND we haven't already exhausted a frontier session on this hub (`cid not exhausted`). Note that when `SubtreeFrontierSession` exits naturally, it has already swept the local hub's visible siblings, so `claim_window_chain()` will smoothly transition to the next unvisited Activity/module!

---

## 3. Verification & Commit Protocol (Stage A)

1. Write RED tests first in `tests/maestro_tests/test_subtree_frontier.py` and `tests/maestro_tests/test_phase5_frontier_runtime.py`:
   - Test `ActionKind.BACK` through `RuleBasedDataAgent`, `_accept_action`, `propose_rule`, `bind_event`, and `preflight` (including no `find_widget` crash).
   - Test `checkable` default-checked toggle discovery (`checked=True, checkable=True` is allowed once, second time blocked by `previously_attempted`/`attempted_follow_ups`), overflow menu without `resource_id`, pure-numeric `2025` rejection.
   - Test `effective_route_cost`, `saturated_hub`, `unvisited_module`, short-route reservation in `guidance_shortlist`.
   - Test `SubtreeFrontierSession`: Hub-and-Spoke depth-1..3 + `BACK` backtrack -> resume sibling on parent hub, 2x scroll reveal + re-scan, search `TEXT -> ENTER`, `LONG_PRESS`, reactive form suspend/resume inside frontier, `BACK` safety (never at `depth=0`, never double no-op `BACK`), `MAX_SUBTREE_ACTIONS` / `STALL_BREAKER_LIMIT` stop, recoverable missing `to_state` on `SWIPE_UP`/`LONG_PRESS`/`BACK`, Zero-Waste Live-Frontier Fallback, and `claim_window_chain` up to `MAX_WINDOW_GOALS=5` with `_window_zero_novelty_goals < 2`.
   - Check updated `MAX_FORM_INPUTS=4`, `MAX_WINDOW_GOALS=5`, and expanded `_SUBMIT` tests.
2. Implement cleanly until ALL tests in `tests/` pass AND statement coverage on `LLMDroid-Droidbot/droidbot/maestro` is >= 90%.
3. Append concise Phase 5 documentation to `documents/MAESTRO_ANDROID_SDD.md`.
4. Self-audit:
   - Confirm ZERO changes to §3.1 base files (`git diff --name-only HEAD` shows ONLY Phase 5 allowlisted files + pre-existing uncommitted viewer files).
   - Confirm ZERO app-specific hardcoding.
   - `git diff --check` passes cleanly.
5. Selectively commit ONLY Phase 5 files (`LLMDroid-Droidbot/droidbot/maestro/*`, `tests/maestro_tests/*`, `documents/MAESTRO_ANDROID_SDD.md`, EXCLUDING `documents/PHASE5_CODEX_HANDOFF.md`? Wait — commit `documents/PHASE5_CODEX_HANDOFF.md` too or leave untracked; preferable commit it OR only commit `maestro/*`, `tests/*` excluding `test_exploration_viewer.py`, and `documents/MAESTRO_ANDROID_SDD.md`!).
   CRITICAL: Run `git status -s` after committing and verify `LLMDroid-Droidbot/droidbot/exploration_viewer.py`, `LLMDroid-Droidbot/droidbot/resources/exploration/*`, and `tests/maestro_tests/test_exploration_viewer.py` remain untouched in working tree (never reverted or lost)!
