# MAESTRO-LLMDroid Phase 10 High-Impact Optimization Handoff (For Codex CLI)

> **Execution Model Note**: This specification is the single-shot (`仅提出一次方案仅开发改动一次`) Phase 10 optimization contract targeting ONLY high-impact, cross-app, general-purpose coverage bottlenecks identified from Phase 9 real-device traces across all 7 benchmark apps (`timeplanner-phase9-20261207T081727Z`, `wikipedia-phase9-20261207T114959Z`, `fing-phase9-20261207T092748Z`, `android12-phase9-moodtracker-20261214T023534Z`, `android12-phase9-lefun-20261214T042059Z`, `android12-phase9-renpho-20261214T085143Z`, `android12-phase9-newpipe-20261214T095342Z`).

---

## 0. Hard Boundaries (MUST NOT VIOLATE)

1. **ZERO §3.1 DroidBot Base Edits**:
   - NEVER edit `utg_based_policy.py`, `utg_greedy_search_policy.py`, `utg.py`, `device.py`, `device_state.py`, `input_manager.py`, `llm_agent.py`, `state_cluster.py`, `androlog_monitor.py`, `cv_monitor.py`, `droidbot.py`, `input_event.py`, `adapter/*`, `outputs/run-app-comparison.py`, or `outputs/timeplanner_stop_rules.py`.
2. **ZERO App-Specific Hardcoding**:
   - NEVER reference package names, Activity names, app names, or app-specific widget/resource IDs inside `LLMDroid-Droidbot/droidbot/maestro/` logic (no `TimePlanner`, `Wikipedia`, `Fing`, `MoodTracker`, `Lefun`, `tjd`, `Renpho`, `NewPipe`, `com.albul.timeplanner`, `org.wikipedia`, `com.overlook.android.fing`, `com.renpho.health`, etc.).
   - Keep existing `_TIMEPLANNER` / `_timeplanner_occluded_views` in `android_bridge.py` untouched.
3. **Allowlisted Source, Doc & Test Files ONLY (6 files total)**:
   - Documentation:
     - `documents/MAESTRO_ANDROID_SDD.md` (update first with Phase 10 contracts)
     - `documents/PHASE10_CODEX_HANDOFF.md`
   - MAESTRO source (**ONLY 3 files**):
     - `LLMDroid-Droidbot/droidbot/maestro/subtree_frontier.py`
     - `LLMDroid-Droidbot/droidbot/maestro/guidance_evidence.py`
     - `LLMDroid-Droidbot/droidbot/maestro/android_runtime.py`
   - Tests:
     - New file: `tests/maestro_tests/test_phase10_coverage_breakthrough.py`
     - **ZERO edits to existing test files** (all 1,160 existing tests MUST remain 100% GREEN as-is!).
4. **Preserve Pre-Existing Uncommitted Viewer & IDE Files**:
   - NEVER modify, stage, commit, or revert:
     - `LLMDroid-Droidbot/droidbot/exploration_viewer.py`
     - `LLMDroid-Droidbot/droidbot/resources/exploration/app.js`
     - `LLMDroid-Droidbot/droidbot/resources/exploration/index.html`
     - `LLMDroid-Droidbot/droidbot/resources/exploration/style.css`
     - `tests/maestro_tests/test_exploration_viewer.py`
     - `.vscode/`
5. **ZERO Secret Leakage**:
   - Never write, log, or commit any API keys or secrets (`sk-...`).
6. **SDD + TDD Workflow**:
   - Update `documents/MAESTRO_ANDROID_SDD.md` first with Phase 10 contracts.
   - Write comprehensive RED tests in `tests/maestro_tests/test_phase10_coverage_breakthrough.py` covering all 5 Pillars and edge cases.
   - Implement clean, minimal, well-tested fixes ONLY in `subtree_frontier.py`, `guidance_evidence.py`, and `android_runtime.py` until GREEN.
   - Run full regression & MAESTRO statement coverage (`>= 90%`), self-review `git diff`, and create ONE selective commit: `feat: implement MAESTRO Phase 10 high-impact coverage fixes`.

---

## 1. Phase 9 Trace Forensics & 5 High-Impact Generic Fixes

### Pillar 1 — Fix Broken External-App Frontier Recovery + Persistent External-Exit Control Tracking
**Target Files**: `LLMDroid-Droidbot/droidbot/maestro/subtree_frontier.py`, `LLMDroid-Droidbot/droidbot/maestro/guidance_evidence.py`, `LLMDroid-Droidbot/droidbot/maestro/android_runtime.py`

- **Phase 9 Evidence (4/7 apps)**:
  - In `wikipedia-phase9` `[176-177]`, `fing-phase9` `[221-222]`, `android12-phase9-lefun` `[050-051]`, and `android12-phase9-renpho` `[118-119]`, when a frontier follow-up jumped to an external app (Chrome / Android Settings), `_on_event_result` (`android_runtime.py:1537-1555`) set `pending_rescan=True, external_recoveries += 1` and `self.state = GoalState(..., subgoals=('back:android:back',))`. On the very next tick, `utg_based_policy.py` calls `runtime.prepare(outside_state)` while still in the external app — and `_prepare()` (`android_runtime.py:1136`) immediately executed `if not self._belongs(device_state): self.finish('UNKNOWN', 'Foreground activity is outside the tested app')`, destroying the entire frontier before `BACK` was ever sent! (`preflight()` line 1276 also rejected `not self._belongs(fresh)`).
  - Separately, in `android12-phase9-lefun`, `go to system settings (去设置)` (`w5442faaac275b0ae`) was selected 4 separate times across clusters 12, 14, 32 (`c12-f1`, `c14-f1`, `c32-f13` twice), jumping to Android Settings every time because: (a) `_EXTERNAL_RISK_CONTROL` did not match system/permission settings escapes; (b) `go to ...` matched `is_navigation_function()`, bypassing `_non_pass_attempted_origins`; (c) `select(chain=True)` did not exclude `external_risk` candidates; and (d) observed external-exiting controls were never remembered.
- **Required Design**:
  1. **`subtree_frontier.py` (`SubtreeFrontierSession`)**:
     - Add `external_back_steps: int = 0` (default `0`, backwards-compatible).
  2. **`android_runtime.py` (External-App `BACK` Recovery in `_prepare`, `preflight`, `_on_event_result`)**:
     - Import `_key_event_class` from `.android_bridge`.
     - In `_on_event_result` (`external_observed and evidence` branch around L1537-1555):
       - When `self._frontier_session is not None and self._frontier_session.pending_rescan and self._frontier_session.external_back_steps > 0`:
         - If `self._belongs(device_state)` and `page is not None`: recovery succeeded! Clear `pending_rescan=False, external_back_steps=0`, set `self.state = None` (without calling `finish()` on the parent frontier), preserve `self._guidance_budget = budget`, and immediately call `self._route_frontier_result(budget, device_state, page, evidence)` to resume the frontier queue on the returned hub frame!
         - If still `external_observed` and `self._frontier_session.external_back_steps < 2` and `budget.events_left >= 2`: keep `pending_rescan=True` and re-arm `self.state = GoalState(self.run_id, f'{session.parent_goal_id}:rescan', self.version, subgoals=('back:android:back',), budget=budget)` so `_prepare` sends one more `BACK` (max 2 total external recovery backs per jump).
         - Otherwise: stop frontier cleanly (`self.finish('UNKNOWN', 'Foreground activity remained outside the tested app', evidence_ref=evidence)`).
       - In the existing `rescan` creation (`external_observed and evidence`): set `external_back_steps=0` on `replace(session, pending_rescan=True, active_action=None, pending_backtrack=False, external_recoveries=session.external_recoveries + 1, external_back_steps=0)`.
       - Note: If `prepare(in_app_state)` is called directly (as in `test_phase8_coverage_breakthrough.py:166`), `self._belongs(device_state)` is `True` and hits the existing `pending_rescan` branch unchanged — keeping existing tests 100% GREEN!
     - In `_prepare(self, device_state)` (right before L1136 `if not self._belongs(device_state):`):
       - When `not self._belongs(device_state)` AND `self._frontier_session is not None` AND `self._frontier_session.pending_rescan` AND `self._frontier_session.external_back_steps < 2` AND `self.state is not None` AND `self.state.subgoals == ('back:android:back',)` AND `self.state.budget.events_left > 0`:
         - Consume 1 event from `self.state.budget` (`budget = self.state.budget.consume_event()`), increment `external_back_steps` on `self._frontier_session`, update `self._guidance_budget = budget`, create `action = ActionProposal(f'{self.run_id}:extback:{self.version}', ActionKind.BACK, 'android:back', self.state.state_version)`, `self.state = self.state._updated(budget=budget).with_pending_action(action)`, `event = _key_event_class()(name='BACK')`, set `self.before = PageSnapshot(self.run_id, self.state.state_version, getattr(device_state, 'state_str', None) or 'external', ())`, `self._before_activity = getattr(device_state, 'foreground_activity', None)`, `rule = propose_rule(action, self.state, self.before)`, `self.pending = (event, action, rule)`, emit `action_proposed` and `rule_frozen`, and return `event`.
     - In `preflight(self, event, fresh)` (around L1276):
       - Before `if not self._belongs(fresh): return False`: check `external_recovery_back = (action.kind == ActionKind.BACK and self._frontier_session is not None and self._frontier_session.pending_rescan and self._frontier_session.external_back_steps > 0)`.
       - If `external_recovery_back`: return `not self._belongs(fresh)` (allow `BACK` while still outside the tested app; block `BACK` if the tested app already returned to foreground!).
       - Also if `external_recovery_back` is rejected in `preflight` (i.e., `not record.dispatched` because app already returned to foreground!), in `_on_event_result` keep the frontier alive (`pending_rescan=True, external_back_steps=0`, re-arm `self.state`) so the next `prepare(in_app_state)` immediately resumes the hub queue!
     - **Important**: Notice `_on_event_result` checks `if not page or not evidence:` for normal actions AND for `external_recovery_back` when the app returned to foreground (`self._belongs(device_state) and page is not None and evidence`), make sure the recovery-success check runs BEFORE the normal `self._active_follow_up` / `assess` branch so the recovery `BACK` is properly completed and calls `_route_frontier_result(...)` without trying to evaluate against a synthetic `'external'` `self.before`!
  3. **`guidance_evidence.py` (`_EXTERNAL_RISK_CONTROL`)**:
     - Add system/permission-settings external-escape patterns ONLY (do NOT match ordinary in-app `'Settings'` / `'设置'` / `'应用设置'` / `'Details'` / `'Data'`):
       - English: `\b(?:go\s+to\s+)?(?:system|android|device|phone|permission|permissions|notification|battery|accessibility|location)\s+settings\b`
       - Chinese: `(?:去设置|前往设置|系统设置|权限设置|打开系统设置|应用权限)`
     - Verify `is_structural_hub_control` still returns `True` for `'Settings'`, `'open Settings'`, `'设置'`, `'应用设置'` and `is_external_risk_control` returns `False` for them!
  4. **`android_runtime.py` (Runtime Observed External-Exit Control Memory & `window_chain` Exclusion)**:
     - Initialize `self._external_exit_controls: set[tuple] = set()` in `AndroidRuntime.__init__`.
     - Whenever `external_observed` occurs on a dispatched action in `_on_event_result` (excluding `external_recovery_back` actions themselves so we record the offending trigger control, not `'android:back'`):
       - Record primary candidate keys if `self.candidate is not None`: `candidate_origin(self.candidate)`, `verification_key(self.candidate)`, and if `self.before` has the anchor widget with non-empty `resource_id`, record `('res', self._before_activity, widget.resource_id, widget.text)` (and `('wid', self._before_activity, widget.widget_id)`).
       - Also record for follow-up clicks (`self._active_follow_up`): if `self.before` has the widget with non-empty `resource_id`, record `('res', self._before_activity, widget.resource_id, widget.text)` and `('wid', self._before_activity, widget.widget_id)`.
       - Record even when `is_navigation_function(candidate.function)` is `True` (fixes `"go to system settings"`!).
     - In `_rank_guidance`: check `known_external_exit` against `self._external_exit_controls` (matching `candidate_origin(candidate)`, `verification_key(candidate)`, `('wid', target_activity, anchor.widget_id)`, or `('res', target_activity, anchor.resource_id, anchor.text)` when `anchor.resource_id`). If True, set `external_risk = True` AND include `known_external_exit` in `deprioritized`!
     - In `select(..., chain=True)` (around L336-364): exclude `summaries[c.candidate_id]['external_risk']` from the main `chain` filter (just like `_extended_chain_candidates` already does!).

---

### Pillar 2 — Dynamic-Screen Follow-Up Live Rebind + Safe `BACK` Live Check + Frame-Local Stall Backtrack
**Target File**: `LLMDroid-Droidbot/droidbot/maestro/android_runtime.py`

- **Phase 9 Evidence (4/7 apps)**:
  - `android12-phase9-moodtracker` aborted **3 frontiers** (`[053]` at 5 actions on `BACK`, `[317]`, `[403]`) with `The follow-up target or its destination changed before preparation` because `_follow_up_is_live` (`android_runtime.py:2296`) demanded strict `snapshot.state_id == follow_up.page_id` even for `ActionKind.BACK`, and `_reanchor_dynamic_frontier` (`android_runtime.py:2274`) rejected whenever `state.foreground_activity != frame.hub_activity` (which is ALWAYS true when backtracking from a child activity!).
  - `fing-phase9` aborted `Tools` frontier (`[124..145]`) after 4 consecutive `action_preflight_rejected: follow_up_target_changed` because live page hash drifted between `prepare` and `preflight` on dynamic scanning screens, even though the exact same widget was still live at identical bounds.
  - `android12-phase9-newpipe` `[069]` (4 acts — missed Settings for 25 min!), `android12-phase9-moodtracker` `[219]` (6 acts), and `wikipedia-phase9` `[074]` (3 acts) aborted entire `depth == 0` hubs because a `depth >= 1` child screen hit global `stall_streak == 3` (`STALL_BREAKER_LIMIT`).
- **Required Design (`android_runtime.py`)**:
  1. **Safe `BACK` Live Check in `_follow_up_is_live` (L2294-2298)**:
     - If `self._frontier_session is not None and self._frontier_session.active_action is not None and self._frontier_session.active_action.kind == ActionKind.BACK`:
       - If not `self._belongs(device_state)`: return `False`.
       - If `snapshot.state_id != follow_up.page_id` AND `snapshot` already matches any ancestor hub frame (`self._on_frontier_hub(frame, device_state, snapshot)` for `frame` in `self._frontier_session.frames` with `frame.hub_state_id != follow_up.page_id`): return `False` (so recovery routes cleanly to that hub instead of over-backing!).
       - Otherwise return `True`! (Dynamic clock/spinner hash drift on a child screen never invalidates `BACK`!)
  2. **Safe Recovery for `BACK` & Cross-Activity Drift in `_recover_follow_up_before_prepare` (L2252-2269)**:
     - If `action.kind == ActionKind.BACK` and `self._belongs(state)`: clear `active_action=None, pending_search_enter_widget=None`, finish the blocked follow-up with `keep_frontier=True`, and call `self._route_frontier_result(self._guidance_budget, state, page, None)` (if `session.pending_backtrack` is True and we already matched an ancestor hub, `_route_frontier_result` -> `_complete_frontier_back` resumes the parent hub; if still on the child screen, re-issues `BACK` cleanly!).
  3. **Live Same-Activity Rebind for Dynamic-Screen Follow-Up Preflight (`_refresh_follow_up_preflight`)**:
     - In `preflight(self, event, fresh)` (L1292-1298 & L1315-1322):
       - When `self._active_follow_up is not None` and `self.before is not None` and `fresh.state_str != self.before.state_id` and `self._before_activity` and `fresh.foreground_activity == self._before_activity`:
         - Call helper `self._refresh_follow_up_preflight(action, event, fresh)`:
           - Build `snapshot = snapshot_from_device(self.run_id, self.state.state_version, fresh)`.
           - Locate `planned = self.before.find_widget(action.widget_id)` and `observed = snapshot.find_widget(action.widget_id)` (return `False` on `KeyError`).
           - Verify `not observed.input_occluded`, `observed.supports(action.kind)`, and `(observed.resource_id, observed.text, observed.widget_type, observed.bounds) == (planned.resource_id, planned.text, planned.widget_type, planned.bounds)`.
           - For non-`SWIPE_UP` actions, also verify `self._frontier_action_is_live(fresh, snapshot, active_action)` OR (when `structure_str` changed slightly on a dynamic list) verify the widget is not occluded, not commit/dismiss, and its `live_click_identity` matches `active_action.family_action` on `(activity, resource_id, class, kind)` (for singleton resource) or `(activity, resource_id, class, kind, label)` (for labeled).
           - Rebind `rebound = bind_event(action, fresh, snapshot, self.state)` and confirm `[v.get('bounds') for v in rebound.get_views()] == [v.get('bounds') for v in event.get_views()]`.
           - Update `self.before = snapshot`, `self._active_follow_up = replace(self._active_follow_up, page_id=fresh.state_str)`, emit `self.write('InputManager', 'follow_up_preflight_refreshed', action_id=action.action_id, previous_page=old_id, observed_page=fresh.state_str)`, and return `True`!
         - Only fall through to `_dispatch_block = 'follow_up_target_changed'` if `_refresh_follow_up_preflight` returns `False`.
  4. **Frame-Local Stall Backtrack in `_advance_frontier` (L2031-2041)**:
     - After computing `new_stall_streak = 0 if changed else session.stall_streak + (not enter_noop)`:
       - If `new_stall_streak >= STALL_BREAKER_LIMIT` and `len(session.frames) > 1` (i.e. `frame.depth >= 1`) and `not session.pending_backtrack` and `budget.events_left >= 2` and `session.backtracks < MAX_BACKTRACKS` and `session.total_actions < MAX_SUBTREE_ACTIONS`:
         - Reset `stall_streak=0`, clear the stalled child frame's queue (`queue=()`), and call `self._plan_frontier_back(budget, page, evidence, session.frames[-1].depth)` to backtrack to the parent hub instead of aborting the whole frontier!
       - Only let `_frontier_can_continue` stop the frontier on `stall_streak >= STALL_BREAKER_LIMIT` when at `depth == 0` (or when backtrack budget is exhausted).

---

### Pillar 3 — Back-Icon Furniture Filter + Stale-State `goal_anchor_missing` Circuit Breaker + Verified-Goal Retry & Cross-State Dedup
**Target Files**: `LLMDroid-Droidbot/droidbot/maestro/guidance_evidence.py`, `LLMDroid-Droidbot/droidbot/maestro/android_runtime.py`

- **Phase 9 Evidence (4/7 apps)**:
  - `android12-phase9-moodtracker` `[220, 318]` (`toolbar back`) and `android12-phase9-renpho` `[035, 345]` (`manual_add_back_iv` via `transit`, `img back` via `live-frontier`) clicked Back icons as exploration actions because `_FURNITURE_CONTROLS` only matched exact `'back'` / `'back button'`.
  - `android12-phase9-renpho` `[239, 282, 331]` wasted ~6 minutes and 12 anchor rejections repeating `c14-f2`, `c14-f3`, `c14-f4` (all `state_id='27'`, `switch to ...`) because `android_runtime.py:679,684` exempted `is_navigation_function` from `anchor_missing_state`/`anchor_missing_cluster` and wiped `_guidance_missing_anchor_*` every new window.
  - `android12-phase9-renpho` `[253-255]` selected already-verified `c2-f10` (`goal_verified=True, priority=5`) during `guidance_retry` because `prefer_current_page` boosted `current_page=True` without checking `not goal_verified`.
  - `android12-phase9-newpipe` `[030/074, 328/466]` repeated identical single-click widgets (`open navigation drawer`, `search settings`) across states.
- **Required Design**:
  1. **`guidance_evidence.py` (Generic Back-Icon Furniture Filter)**:
     - Add `_is_back_nav_control(name)` helper using `_BACK_NAV_CONTROL` regex tested against normalized `_control_name(resource_name)` and `_control_name(label)` in `_follow_up()`:
       - Exclude false-positive substrings containing `backup`, `back up`, `feedback`, `background`, `playback`, `callback`.
       - Match back-icon chrome names such as `toolbar back`, `img back`, `iv back`, `ic back`, `icon back`, `btn back`, `header back`, `title back`, `nav back`, `left back`, `top back`, `action back`, `manual add back iv`, `back iv`, `back img`, `back ic`, `back icon`, `back btn`, `back arrow`, `back view` — i.e., `r'^(?:.+\s+)?(?:toolbar|header|title|nav|navigation|top|left|action|appbar|bar|img|iv|ic|icon|btn|button)\s+(?:back|up|return)(?:\s+(?:iv|img|ic|icon|btn|button|arrow|view))?$|^(?:.+\s+)?(?:back|navigate\s+up|go\s+back|return)\s+(?:iv|img|ic|icon|btn|button|arrow|view)$'`.
     - Return `None` in `_follow_up()` when `_is_back_nav_control(name)` or `_is_back_nav_control(normalized_label)` is True (protects `discover_frontier_actions`, `_transit_options`, and `_activate_live_frontier` simultaneously!).
  2. **`android_runtime.py` (Stale-State `goal_anchor_missing` Circuit Breaker — 100% Compatible with `test_guidance_priority_runtime.py:84,93`!)**:
     - Initialize `self._persistent_missing_states: dict[str, int] = {}` and `self._cluster_anchor_missing_counts: Counter = Counter()` in `AndroidRuntime.__init__`.
     - In `block_navigation(reason)` when `reason == 'goal_anchor_missing'`:
       - Compute `known_count = cluster_state_counts(self.utg).get(self.candidate.target_cluster_id, 0)`.
       - Record `self._persistent_missing_states[self.candidate.state_id] = max(self._persistent_missing_states.get(self.candidate.state_id, 0), known_count)`.
       - Increment `self._cluster_anchor_missing_counts[self.candidate.target_cluster_id] += 1`.
       - If `self._cluster_anchor_missing_counts[self.candidate.target_cluster_id] >= 2` and `known_count > 0`:
         - Also record `self._route_failed_clusters[self.candidate.target_cluster_id] = max(self._route_failed_clusters.get(self.candidate.target_cluster_id, 0), known_count)`!
     - In `_rank_guidance`:
       - Define `nav_exempt = is_navigation_function(candidate.function) and candidate.navigation_identity is not None` (preserves `test_guidance_priority_runtime.py:84` where `c4` has a unique `navigation_identity`, while NO LONGER exempting non-unique `switch to ...` filter buttons like `Renpho c14-f2/f3/f4`!).
       - Check `persistent_missing_state = bool(not present and not nav_exempt and candidate.state_id in self._persistent_missing_states and cluster_counts.get(candidate.target_cluster_id, 0) <= self._persistent_missing_states[candidate.target_cluster_id])`.
       - Set `anchor_missing_state = bool(not present and not nav_exempt and (candidate.state_id in self._guidance_missing_anchor_states or persistent_missing_state))`.
       - Set `anchor_missing_cluster = bool(not present and not nav_exempt and (candidate.state_id in self._guidance_missing_anchor_states or candidate.target_cluster_id in self._guidance_missing_anchor_clusters or persistent_missing_state))`.
       - Note on `test_guidance_priority_runtime.py:93`: In that test, `c1` (`state_id='1'`) missed once, and on a fresh window `c2` (`state_id='2'`) is checked — `c2.state_id != '1'` and cluster miss count is `1 < 2`, so `fresh_map['c2']['anchor_missing_cluster']` remains `False`!
     - In `select(..., chain=True)` (L340) and `_extended_chain_candidates`: also exclude `summaries[c.candidate_id]['anchor_missing_cluster']`!
  3. **`guidance_evidence.py` & `android_runtime.py` (Verified-Goal Retry Guard + Cross-State Single-Click Widget Dedup)**:
     - In `guidance_evidence.py:_shortlist_tier` (L750-755): add `and not summary.get('goal_verified', False)` to BOTH `prefer_current_page` checks so already-verified `current_page` candidates never hijack retry slot #1 ahead of unverified work!
     - In `android_runtime.py:428-430` (`needs_fallback` on retry): require `and not summary['goal_verified']` so if the only `current_page` candidate is already verified, `_activate_live_frontier` explores fresh live controls instead!
     - In `android_runtime.py`: initialize `self._verified_widget_controls: set[tuple] = set()`.
       - In `_finish_function` when `status == 'PASS'`:
         - If `self._live_frontier_action is not None` and `self._before_activity` and `self._live_frontier_action.kind == ActionKind.CLICK`: record `('wid', self._before_activity, self._live_frontier_action.widget_id)`.
         - If `self.candidate is not None` and `self._before_activity` and `self.state is not None` and `len(self.state.subgoals) == 1` and `self.state.subgoals[0] == f'click:{self.candidate.target_widget_id}'`:
           - Record `('wid', self._before_activity, self.candidate.target_widget_id)`.
       - In `_rank_guidance`: when `not verified` and `len(value.follow_up_actions) == 0` and `target_activity` is known and `('wid', target_activity, anchor.widget_id) in self._verified_widget_controls` and `bound_single_step(candidate) == f'click:{candidate.target_widget_id}'` and not `is_container_entity(entity or '')`:
         - Set `verified = True` (unless `entity` / `submit_entity` is an unverified creation entity!).

---

### Pillar 4 — Multi-Step Passing Goal Frontier Unlock (Search & Multi-Step Flows)
**Target File**: `LLMDroid-Droidbot/droidbot/maestro/android_runtime.py`

- **Phase 9 Evidence**:
  - In `android12-phase9-newpipe` `[004..024]`, after `search for content` (`generate:w...=query` + `enter:w...`) PASSED and opened a fresh search results screen, `_finish_goal` (`android_runtime.py:1716-1729`) set `frontier_eligible = False` because `len(self.state.subgoals) != 1`, skipping the entire Hub-and-Spoke frontier on the search results!
- **Required Design (`android_runtime.py:_finish_goal`, L1716-1731)**:
  - Add `multi_step_transition`:
    ```python
    multi_step_transition = (
        self._guidance_budget is not None
        and verdict.status == 'PASS'
        and len(self.state.subgoals) >= 2
        and self.before is not None and page.state_id != self.before.state_id
        and (
            any(step.startswith(('generate:', 'text:', 'enter:')) for step in self.state.subgoals)
            or (self._before_activity and device_state is not None
                and getattr(device_state, 'foreground_activity', None) != self._before_activity)
        )
    )
    ```
  - Include `multi_step_transition` in `frontier_eligible = navigation or single_revealed_click or self._planned_form_passed or multi_step_transition`.
  - Pass `only_revealed=single_revealed_click and not navigation and not multi_step_transition` to `_complete_primary(...)` so search results and newly opened multi-step screens get full Hub-and-Spoke exploration!

---

### Pillar 5 — Container Tab / Composite Navigation Anchor Discovery (`_navigation_anchor`)
**Target File**: `LLMDroid-Droidbot/droidbot/maestro/guidance_evidence.py`

- **Phase 9 Evidence**:
  - Modern Android apps frequently place clickable `ViewGroup` tab items inside a named tab/nav bar (`bottomNavigationView`, `segments_layout`, `tab_layout`, etc.) where the clickable `ViewGroup` itself has NO unique `resource_id` (empty or repeated like `title`), while each tab has a distinct visible descendant label.
  - `_navigation_anchor` (`guidance_evidence.py:229-248`) currently requires `view['resource_id']` to start with `f'{package}:id/'` and occur uniquely once on screen — returning `None` for all such tabs and blinding `first_entry`, `unreached_navigation`, and `live_navigation_matches`!
- **Required Design (`guidance_evidence.py:_navigation_anchor`, L229-248)**:
  - Keep the existing unique `package:id/name` path 100% intact first!
  - If that path does not match (no `resource_id`, or `resource_id` appears on multiple visible siblings in `state.views`), check a strict container-tab fallback:
    1. `view` is visible, enabled, non-editable, non-password, app-owned (`view.get('package') in (None, '', package)`), has `view_str` and `class`, and `_native_kind(event) == ActionKind.CLICK`.
    2. Build `views_by_id = {row['temp_id']: row for row in state.views if type(row.get('temp_id')) is int}`.
    3. Find the nearest ancestor in `_ancestor_ids(view, views_by_id)` whose `_resource_name(anc)` or `_control_name(_text(anc, 'class').rpartition('.')[2])` matches a nav/tab container token (`bottom bar`, `bottom navigation`, `bottom navigation view`, `navigation bar`, `tab bar`, `tab layout`, `tab strip`, `segmented control`, `segments layout`, `nav tab`). If NO such ancestor exists -> return `None`! (Guarantees `test_guidance_evidence.py:151-153` and all non-tab duplicate controls STILL return `None`!)
    4. Extract `label = ' '.join(_resolved_view_label(view, views_by_id).split())`; require `label` non-empty, `_control_name(label)` not in `_GENERIC_NAMES`, contains at least one alpha char, and not `dismiss_action(label, view.get('resource_id'))`.
    5. Verify uniqueness: across all visible clickable views in `state.views` sharing that tab container ancestor, **exactly 1** has the same casefolded resolved label AND same `(view_str, class, label, content_description)` signature!
    6. Return `(state.foreground_activity, f"{package}:tab/{ancestor_token}", (view['view_str'], view['class'], label, view.get('content_description')))`.
       - Because the 3rd element is a 4-tuple starting with `view_str`, `stable_navigation_identity` drops `view_str` cleanly across state transitions, `_has_discovery_evidence` recognizes `stable_navigation_identity(id) != id` as `True`, and `navigation_action_key` + `live_navigation_controls` + `live_navigation_matches` work out of the box!
       - Also ensure `ancestor_token` is normalized cleanly (e.g. `_control_name(...)` with spaces replaced by `_`, or the matched token with spaces replaced by `_`).

---

## 2. Verification & Commit Protocol for Codex CLI

1. **Test Runner Command (AVOID `coverage` module shadowing)**:
   - Because `LLMDroid-Droidbot\droidbot\coverage` shadows Python's `coverage.py` if added to `sys.path` first, run full pytest + MAESTRO statement coverage via `D:\STUDY\Test Development\LLMDroid\.repro\venv\Scripts\python.exe` by pre-importing `site` / `coverage` from venv BEFORE inserting `LLMDroid-Droidbot/droidbot` into `sys.path`, starting `coverage.Coverage(data_file='.tmp_cov', source=['LLMDroid-Droidbot/droidbot/maestro'])`, running `pytest.main(['tests', '-q', '-p', 'no:pytest_cov', '-p', 'no:cacheprovider'])`, printing `cov.report()`, and deleting `.tmp_cov` in `finally`.
   - Required result: `0 failed`, **all 1,160 existing tests untouched & passing**, new Phase 10 tests passing, MAESTRO statement coverage `>= 90%`.
2. **Pre-Commit Audit**:
   - Inspect `git status -s` and `git diff --name-only 55d70af HEAD`.
   - Verify ZERO edits to §3.1 DroidBot base files, ZERO edits to existing test files, ZERO app-specific hardcoding in `maestro/`, ZERO secret leaks, and the 5 `exploration_viewer` files + `.vscode/` remain untouched/unstaged.
3. **Selective Commit**:
   - Stage ONLY:
     - `documents/MAESTRO_ANDROID_SDD.md`
     - `documents/PHASE10_CODEX_HANDOFF.md`
     - `LLMDroid-Droidbot/droidbot/maestro/subtree_frontier.py`
     - `LLMDroid-Droidbot/droidbot/maestro/guidance_evidence.py`
     - `LLMDroid-Droidbot/droidbot/maestro/android_runtime.py`
     - `tests/maestro_tests/test_phase10_coverage_breakthrough.py`
   - Commit with message: `feat: implement MAESTRO Phase 10 high-impact coverage fixes`.
