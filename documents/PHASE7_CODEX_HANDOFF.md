# MAESTRO §3.2 Phase 7 Codex CLI Implementation Handoff (ONE-SHOT)

## 1. Strict Rules & Scope Boundaries

- **Allowlisted files ONLY**:
  - `LLMDroid-Droidbot/droidbot/maestro/android_bridge.py`
  - `LLMDroid-Droidbot/droidbot/maestro/creation_workflow.py`
  - `LLMDroid-Droidbot/droidbot/maestro/guidance_evidence.py`
  - `LLMDroid-Droidbot/droidbot/maestro/goal_selection.py`
  - `LLMDroid-Droidbot/droidbot/maestro/subtree_frontier.py`
  - `LLMDroid-Droidbot/droidbot/maestro/android_runtime.py`
  - `tests/maestro_tests/test_phase7_coverage_breakthrough.py` (new comprehensive unit test suite)
  - `documents/MAESTRO_ANDROID_SDD.md` (concise Phase 7 addendum)
  - `documents/PHASE7_CODEX_HANDOFF.md` (stage alongside commit so working tree stays clean)
  - Note: `reactive_form.py` inherits `_is_safe_submit` from `creation_workflow.py`; do NOT modify `reactive_form.py` unless strictly required.
- **ZERO §3.1 DroidBot Base Edits**: Never touch `utg_based_policy.py`, `utg_greedy_search_policy.py`, `utg.py`, `device.py`, `device_state.py`, `input_manager.py`, `llm_agent.py`, `state_cluster.py`, `androlog_monitor.py`, `cv_monitor.py`, `droidbot.py`, `input_event.py`, `adapter/*`, `outputs/run-app-comparison.py`, or `outputs/timeplanner_stop_rules.py`.
- **ZERO App-Specific Hardcoding**: No package names, activity names, resource IDs, or app names specific to TimePlanner, Wikipedia, or Fing. Keep existing `_TIMEPLANNER` / `_timeplanner_occluded_views` in `android_bridge.py` untouched.
- **Preserve 5 Uncommitted Viewer Files + `.vscode/` Untouched**: Never modify, stage, or revert:
  - `LLMDroid-Droidbot/droidbot/exploration_viewer.py`
  - `LLMDroid-Droidbot/droidbot/resources/exploration/app.js`
  - `LLMDroid-Droidbot/droidbot/resources/exploration/index.html`
  - `LLMDroid-Droidbot/droidbot/resources/exploration/style.css`
  - `tests/maestro_tests/test_exploration_viewer.py`
  - `.vscode/`
- **Python Environment**: `D:\STUDY\Test Development\LLMDroid\.repro\venv\Scripts\python.exe`
- **Verification Target**: `pytest tests/maestro_tests --cov=maestro --cov-report=term-missing` must achieve `0` failures and `>= 90%` statement coverage.

---

## 2. Exact Specification of the 7 Trace-Verified Fixes

### Fix 1 — Precise Submit Detection & Leaf-Title Creation Matching (`creation_workflow.py`, `android_bridge.py`)

- **Trace Evidence**:
  - On `outputs/timeplanner-phase6_1-20261205T200219Z/round-01/maestro-observations/page-41.json` (`新标签`) and `page-42.json` / `page-45.json` (`创建类别`):
    - Bare `'添加'` in `_SUBMIT_PREFIXES` falsely classified `input_tag_order_field='添加到底部'`, `order_button='添加到底部'`, AND `frag_description_container='添加描述'` as form submit buttons (`submits=2` on `page-41`, `submits=3` on `page-42/45`).
    - `_visible_rows` ran `_descendant_label` on non-clickable layout wrappers (`action_bar_root`, `content`, `toolbar_container`, `toolbar`, `toolbar_layout`, `titleFrame`, `root`, `design_bottom_sheet`), producing 9 `'新标签'` labels on `page-41` and 10 `'创建类别'` labels on `page-42` (including identical-bounds `toolbar_layout` and `toolbar_label` `[154, 66, 948, 198]`).
- **Required Changes**:
  1. `android_bridge.py` (`_visible_rows`): Restrict `_descendant_label` fallback strictly to interactive containers (`clickable`, `checkable`, or `long_clickable`):
     ```python
     label = _text(view, "text")
     if not view.get("editable"):
         label = label or _text(view, "content_description")
         if not label and (view.get("clickable") or view.get("checkable") or view.get("long_clickable")):
             label = _descendant_label(view, views_by_id)
     ```
     (Matches `_descendant_label` docstring and preserves `test_android_bridge.py` `test_clickable_containers_inherit_only_their_own_descendant_text`.)
  2. `creation_workflow.py` (`_SUBMIT_PREFIXES` and `_is_safe_submit`):
     - Remove bare `'添加'` and `'add '` from `_SUBMIT_PREFIXES` (keep exact `'添加'` and `'add'` in `_SUBMIT` so `buttonDefaultPositive='添加'` and `Add` still match via `label in submit_tokens`).
     - Define:
       ```python
       _NON_SUBMIT_RESOURCE_TOKENS = frozenset({
           'order', 'sort', 'position', 'placement', 'description',
           'reminder', 'attachment', 'picker', 'spinner', 'dropdown',
           'promo', 'banner', 'upsell',
       })
       _NON_SUBMIT_PHRASES = (
           '添加到底部', '添加到顶部', '添加到末尾', '添加到开头',
           'add to bottom', 'add to top', 'add to end', 'add to start',
           '开始时间', '开始日期', 'start time', 'start date',
           '保存到', 'save to', 'save as',
       )
       ```
     - In `_is_safe_submit`, right after checking `_NEGATIVE`, return `False` if `tail_tokens & _NON_SUBMIT_RESOURCE_TOKENS` or `label.startswith(_NON_SUBMIT_PHRASES)`.
  3. `creation_workflow.py` (`_creation_form`):
     - Add helper `_dedupe_nested_titles(titles)`:
       When `len(titles) > 1`, if every widget in `titles` has the same normalized text (`_label(w)`) and non-None `bounds`: find candidates with minimum bounding-box area `(r - l) * (b - t)`; take the last minimum-area widget `inner` (`titles` is in tree order so later widgets are deeper). If `inner`'s bounds `(l_i, t_i, r_i, b_i)` are contained within (`l_o <= l_i and t_o <= t_i and r_i <= r_o and b_i <= b_o`) **every** other widget in `titles`, return `[inner]`. Otherwise return `titles` unchanged so disjoint ambiguous sibling titles still raise `ValueError`.
     - **Contract Verification**:
       - `test_phase6_coverage_breakthrough.py`: all parametrized `_is_submit_control`/`_is_safe_submit` assertions remain exact.
       - `test_reactive_form.py`: two genuine submit buttons (`save_details`+`apply`, `apply_button`+`save_button`, `advance`+`confirm`) still yield `len(submits) == 2` and `detect_reactive_form` returns `None`.
       - Real trace checks on `page-41.json` (`tag`), `page-42.json` (`category`), and `page-45.json` (`category`) MUST yield 1 title (`title` / `toolbar_label`), 1 field (`input_tag_field` / `input_field`), 1 submit (`buttonDefaultPositive` / `apply_button`), and 1 cancel (`buttonDefaultNegative` / `转到上一层级`).

---

### Fix 2 — Calendar/Script Mutation Guard, Onboarding-Exit Dismiss, Transient Indicator Filtering & Promo Deprioritization (`guidance_evidence.py`, `subtree_frontier.py`)

- **Trace Evidence**:
  - TimePlanner 6.1 `trace[031]/[037]` clicked `pref_calendar` -> `گاه‌شماری هجری خورشیدی` (Persian Solar Hijri calendar), rewriting UI dates to RTL Persian script.
  - Fing 6.1 `req[57]` picked `c16-f2: exit onboarding` (`route_actions=14`, 175s) because `_DISMISS_ACTION` did not match `exit onboarding`.
  - Fing 6.1 `trace[078]` targeted unresourced `'- 28分钟前'` and `trace[105]` targeted `progress_indicator`, both changing/disappearing immediately.
  - Fing 6.1 Window 1 spent 5 actions on a `promo_action` marketing carousel (`DesktopCarouselActivity`).
- **Required Changes**:
  1. `guidance_evidence.py` (`_LOCALE_MUTATION_CONTROL`):
     - Extend to block calendar/date-system mutation controls without blocking normal calendar/schedule tabs:
       - `\b(?:pref calendar|calendar system|calendar type|date system|hijri|persian|hebrew|islamic|buddhist|ethiopian|coptic|umm al qura|solar hijri)\b`
       - `^(?:日历 系统默认|日历类型|历法|历法设置|切换历法)$`
       - Non-ASCII script calendar names: `(?:گاه[\u200c\s]?شماری|هجری|التقويم|לוח שנה)`
  2. `guidance_evidence.py` (`_DISMISS_ACTION`):
     - Include `|(?:exit|leave|quit)\s+(?:onboarding|tutorial|intro|welcome|wizard|setup|guide|walkthrough)\b|退出(?:引导|教程|向导|新手引导)` so `exit onboarding` matches while preserving `skip forward`, `skip track`, `skip to next chapter` as `False`.
  3. `guidance_evidence.py` (`_follow_up`):
     - Reject transient progress/loading indicators when `name` matches `re.fullmatch(r'(?:progress indicator|progress bar|loading indicator|loading spinner|loading bar|indeterminate progress)', name)` or `name.endswith(('progress indicator', 'progress bar', 'loading indicator', 'loading spinner'))` or `'progressbar' in _text(view, 'class').casefold()`. (Do NOT accidentally reject functional names like `'progress report'` or `'view progress'`.)
     - Reject pure relative-timestamp labels when `not resource` and `re.fullmatch(r'[-–—•·\s]*\d+\s*(?:秒|分钟|小时|天|周|secs?|seconds?|mins?|minutes?|hrs?|hours?|days?|weeks?)\s*(?:前|后|ago)?', label, re.I)`.
  4. `subtree_frontier.py` (`FrontierAction`, `_frontier_action`, `_heuristic_key`):
     - Add `low_value_promo: bool = False` (default `False` so all existing positional/keyword calls stay valid).
     - Add `_PROMO_CONTROL = re.compile(r'\b(?:promo(?: action| button| banner| card)?|upsell|upgrade banner|marketing|ad banner)\b')` checked on `_control_name((resource_id or '').rpartition('/')[2])` (do NOT mark `external_risk`, so pro/purchase flows can still run after functional tools/hubs).
     - Update `_heuristic_key(action)` to rank `action.low_value_promo` after non-promo actions (between `_CATEGORY_RANK[action.category]` and `not action.structural_priority`, i.e., `(action.external_risk, _CATEGORY_RANK[action.category], action.low_value_promo, not action.structural_priority if action.category in {'click', 'toggle'} else False, ...)`).

---

### Fix 3 — Window-Scoped Exclusion of Repeated `UNKNOWN` / `FAIL` Primary Goals (`android_runtime.py`)

- **Trace Evidence**: TimePlanner 6.1 Window 3 executed `c1-f22: create a category` 4 consecutive times (`[307]`, `[354]`, `[371]`, `[388]`) because `_finish_function` only excluded `PASS` goals from `_guidance_excluded`.
- **Required Changes**:
  - Track `self._window_failed_candidates = frozenset()` on `AndroidRuntime` (reset in `select()` on new `low_growth` window alongside `_guidance_excluded`).
  - In `_finish_function`: when `self._guidance_budget is not None and self.candidate is not None and self._live_frontier_action is None and mark_attempted and status in {'FAIL', 'UNKNOWN'}`, add `{verification_key(self.candidate), candidate_origin(self.candidate)}` to `self._window_failed_candidates`.
  - In `select(..., retry=..., chain=...)`: when `chain or retry`, filter out candidates whose `verification_key(c)` or `candidate_origin(c)` is in `self._window_failed_candidates`.
  - **Contract Check**: Do NOT add failed/unknown goals into `_rank_guidance`'s `failed_in_guidance` check, preserving `test_phase6_coverage_breakthrough.py::test_navigation_dispatch_cap_affects_ranking` (which inspects `_rank_guidance` directly after an unchanged navigation).

---

### Fix 4 — Cross-Activity Backtrack Re-Anchoring & Dynamic-UI `state_id` Tick Survival (`android_runtime.py`, `subtree_frontier.py`)

- **Trace Evidence**:
  - 3/3 `frontier_backtrack_did_not_return` stops (Fing `OnboardingActivity`, Wikipedia `PageActivity` twice) happened because `android_runtime.py` `_complete_frontier_back` checked only `session.frames[0].hub_activity` rather than searching `session.frames`.
  - 3/4 Fing frontier sessions aborted at 0/2/1 actions due to live UI ticks (`'- 28分钟前'`, `progress_indicator`, `SpeedtestActivity`) shifting `state_id` before `prepare()` / `preflight()`.
- **Required Changes**:
  1. `subtree_frontier.py`: Add `MAX_DYNAMIC_RESCANS = 3` and field `dynamic_rescans: int = 0` on `SubtreeFrontierSession`.
  2. `android_runtime.py` (`_complete_frontier_back`):
     - After exact `hub_state_id` and `_on_frontier_hub` searches find no match, if `self._belongs(state)`:
       - Search ancestor frames `range(len(session.frames) - 2, -1, -1)` for `state.foreground_activity == session.frames[index].hub_activity`; if found, call `self._resume_frontier_frame(index, budget, state, page, evidence, reanchor=True)` and return.
       - Else if `session.frames and state.foreground_activity == session.frames[-1].hub_activity and changed`: call `self._resume_frontier_frame(len(session.frames) - 1, budget, state, page, evidence, reanchor=True)` and return (handles dismissing an in-activity overlay/sheet within the same Activity).
  3. `android_runtime.py` (`_prepare`, `_active_follow_up` non-live handling):
     - Same `state_id` (`snapshot.state_id == self._active_follow_up.page_id`): preserve existing skip-target and `_rescan_frontier` behavior (`test_stale_follow_up_skips_only_its_target_on_same_page`).
     - Different `state_id` **on the same `foreground_activity`** when `session is not None and session.active_action is not None and session.frames and device_state.foreground_activity == session.frames[-1].hub_activity and session.dynamic_rescans < MAX_DYNAMIC_RESCANS`:
       - Compute `same_structure = bool(session.frames[-1].hub_structure and getattr(device_state, 'structure_str', None) == session.frames[-1].hub_structure)`.
       - Proceed with recovery ONLY if `any(frame.queue for frame in session.frames) or same_structure` (otherwise fail closed with `finish('BLOCKED', reason)`).
       - Check if `session.active_action` is still absent or unresourced on `snapshot`; if `!session.active_action.resource_id` OR no widget on `snapshot` matches `(resource_id, text/label)` safely, mark `session.active_action.family_action` in `self._attempted_follow_ups`.
       - Re-anchor top frame `hub_state_id=snapshot.state_id`, `hub_structure=getattr(device_state, 'structure_str', '')`, increment `dynamic_rescans = session.dynamic_rescans + 1`, clear `active_action=None, pending_search_enter_widget=None`.
       - Call `self.finish('BLOCKED', reason, keep_frontier=True)` and `self._rescan_frontier(self._guidance_budget, device_state, snapshot, None)`; return `None` if `self.state is None`.
  4. `android_runtime.py` (`_on_event_result`, undispatched `_active_follow_up`):
     - Keep `preflight()` strict on changed `state_str` for follow-ups (`test_changed_before_send_page_rejects_follow_up_without_retrying` stays GREEN).
     - When `self._active_follow_up is not None and not record.dispatched`:
       check `rescan = (self._dispatch_block == 'follow_up_target_changed' and session is not None and session.dynamic_rescans < MAX_DYNAMIC_RESCANS and any(frame.queue for frame in session.frames))`.
       When `rescan` is `True`: record `budget = self.state.budget`; if `action.kind not in {ActionKind.BACK, ActionKind.ENTER, ActionKind.SWIPE_UP}`, add `self._active_follow_up.family_action` to `self._attempted_follow_ups`; call `self.finish('BLOCKED', self._dispatch_block, keep_frontier=True)`; set `self._frontier_session = replace(session, pending_rescan=True, active_action=None, pending_backtrack=False, dynamic_rescans=session.dynamic_rescans + 1)` and set the `:rescan` sentinel `GoalState`.

---

### Fix 5 — Async-Feed `preflight` Tolerance for Unique Persistent Primary Navigation Clicks (`android_runtime.py`)

- **Trace Evidence**: Wikipedia 6.1 failed `c3-f1: navigate to 'Saved'` (`org.wikipedia:id/nav_tab_reading_lists`) 3/3 times with `action_not_dispatched` because async Explore feed loading shifted `MainActivity` `state_str` between `prepare()` and `preflight()`, while the bottom `Saved` tab widget and bounds remained identical.
- **Required Changes**:
  - Track `self._before_activity = None` on `AndroidRuntime`, reset in `finish()`, and set alongside `self.before = snapshot` in `_prepare`.
  - In `preflight(self, event, fresh)`: try `rebound = bind_event(action, fresh, self.before, self.state)` first. On `ValueError` ONLY, check strict eligibility:
    - `self._active_follow_up is None` and `self._live_frontier_action is None`
    - `self.creation_progress is None` and `self.reactive_form_progress is None`
    - `action.kind == ActionKind.CLICK`
    - `self.candidate is not None` and `action.widget_id == self.candidate.target_widget_id`
    - `navigation_action_key(self.candidate) is not None`
    - `self.before is not None` and `fresh.state_str != self.before.state_id`
    - `self._before_activity` and `fresh.foreground_activity == self._before_activity`
  - If eligible, snapshot `fresh_snap = snapshot_from_device(self.run_id, self.before.state_version, fresh)` and require:
    - `not _has_active_overlay(fresh_snap)`
    - `not candidate_is_already_satisfied(self.candidate, fresh_snap)`
    - `live_navigation_matches(self.candidate, fresh_snap, live_navigation_controls(fresh, fresh_snap))`
    - `self.before.find_widget(action.widget_id) == fresh_snap.find_widget(action.widget_id)`
    - `rebound = bind_event(action, fresh, fresh_snap, self.state)` and `[v.get('bounds') for v in rebound.get_views()] == [v.get('bounds') for v in event.get_views()]`
  - Keep `OccludedActionError` raising `action_target_occluded`. On success: `prev_id = self.before.state_id`, update `self.before = fresh_snap`, emit trace `'InputManager', 'navigation_preflight_refreshed', action_id=action.action_id, previous_page=prev_id, observed_page=fresh.state_str`, return `True`.

---

### Fix 6 — Shortlist & `window_chain` Multi-Tab Hub Discovery (`guidance_evidence.py`, `goal_selection.py`, `android_runtime.py`)

- **Trace Evidence**:
  - Fing `req[2]` had 56 grounded candidates (`first_entry=2`), collapsed to 2 (`select another network` + `navigate to '工具'`) because `if observed:` dropped non-observed candidates without backfilling open slots.
  - Fing `req[110]` had stale observed `add Fingbox` (`priority=4, route=8`) take a creation slot, and 3 identical `c24` ISP list items fill `short_slots`.
  - Fing `window_chain` skipped 3/3 times because `route_actions <= 3` dropped `navigate to '工具'`.
- **Required Changes**:
  1. `guidance_evidence.py` (`_STRUCTURAL_HUB_CONTROL`):
     - Expand generic hub terms while preserving `test_phase6_coverage_breakthrough.py:30-47` (`('data','Data')->False`, `('export_tasks','Export tasks')->False`, `('Login')->False`, `('Sign up')->False`, `('Concatenate')->False`, `('settings','Dismiss')->False`):
       - English: `category|categories|cat|folder|folders|project|projects|notebook|settings|setting|preferences|pref|module|modules|tool|tools|configure|customize|account|accounts|security|network|internet|devices|services|saved|reading lists?|places|nearby|statistics|stats|schedule|library|edits|overview|dashboard`
       - CJK: `类别|分类|创建类别|创建分类|新建类别|新建分类|设置|通用|应用设置|應用設定|模块|工具|自定义|帐户|账户|安全|网络|因特网|互联网|设备|服务|已保存|阅读清单|地点|附近|统计|计划|记录|编辑|概览|选项`
  2. `android_runtime.py` (`_rank_guidance`):
     - Include `'structural_hub': is_structural_hub_control(anchor.resource_id, candidate.function, anchor.text)` in each candidate summary.
  3. `guidance_evidence.py` (`guidance_shortlist`):
     - Tighten `creation_pool` guard: admit `item` ONLY when `item[1].get('container_creation') or item[1].get('open_form_submit') or (item[1].get('unverified_creation') and item[1].get('exploration_priority', 5) <= 2)`.
     - Preserve `short_slots = min(3, limit, len(short_routes))` (`test_window_chain.py:506-512` stays GREEN).
     - When `not prefer_current_page` during `short_slots` selection, avoid picking more than 2 `short` items sharing the same `(target_cluster_id, anchor.get('resource_id'))` if another cluster/anchor candidate is still eligible in `eligible`.
     - After the `while ranked and len(chosen) < limit:` loop: if `observed` was truthy and `len(chosen) < limit`, backfill remaining open slots from `healthy` items not in `chosen`, `reserved`, or `creation_slots` that are NOT `external_risk`, NOT `scroll_only`, NOT `goal_verified`, and satisfy `s.get('first_entry') or s.get('unreached_navigation') or (s.get('structural_hub') and s.get('exploration_priority', 5) <= 1)`. Order backfill by `(not s.get('first_entry'), not s.get('unreached_navigation'), not s.get('structural_hub'), not s.get('unvisited_module'), c.target_cluster_id in clusters, s.get('route_actions', 0), s.get('source_rank', 0))`. (Must keep `test_phase6_coverage_breakthrough.py:236-245` returning `('observed',)`!)
  4. `goal_selection.py` (`ModelGoalSelector.choose_guidance`):
     - Add one concise instruction sentence noting that `structural_hub` marks generic multi-tab/module hubs; when paired with `first_entry` or `unreached_navigation`, prefer it over low-score (`coverage_score < 0.2`) remote cards or repeated sibling list items unless an unverified `container_creation`/`open_form_submit` or live `prefer_current_page` action takes precedence.
  5. `android_runtime.py` (`select(..., chain=True)`):
     - Exclude `self._window_failed_candidates` for `chain=True` and `retry=True` (Fix 3).
     - If the standard `route_actions <= 3` filter yields empty `candidates` AND `not self._destination_has_fresh_work(current, page, stagnant, clusters)` AND `self._guidance_budget.events_left >= 12`: run a single relaxed fallback pass over the pre-`chain` filtered pool permitting `route_actions <= 10` strictly for healthy candidates with `first_entry`, `unreached_navigation`, `container_creation`, or `open_form_submit` (and NOT `external_risk`, `dismiss_action`, `scroll_only`, `route_failed_cluster`, `stale_ephemeral_anchor`, `anchor_missing_state`, or failed in window).
     - Track `self._window_live_fallback_states = set()` (reset each window alongside `_window_live_fallback_used`; preserve `_window_live_fallback_used` boolean attribute/flag for any callers/tests) and allow up to 2 live frontier fallbacks per window on **distinct `state_id`s** when `chain=True` has no eligible candidates and `events_left >= 10` (mark `page.state_id` in `_window_live_fallback_states` in `_activate_live_frontier`).

---

### Fix 7 — Post-Container-Creation Frontier Hub Unlock (`android_runtime.py`)

- **Trace Evidence**: In TimePlanner 6.1, Schedule FAB actions (`fab_act_log`, `fab_act_sch`) ran before any Category existed (when the app blocks creating records). Creating a prerequisite container entity unlocks downstream workflows across previously exhausted hubs.
- **Required Changes**:
  - In `android_runtime.py` (`_finish_function`), when `status == 'PASS'` and `entity` (from `creation_entity` or `form_submit_entity`) is newly added to `self._verified_entities` (i.e. `was_new = entity not in self._verified_entities`) AND `is_container_entity(entity)`:
    - Clear `self._frontier_exhausted_hubs.clear()` and `self._frontier_hub_visits.clear()`.
    - Drop from `self._attempted_follow_ups` only action-launcher identities whose `resource_id` tail (via `_control_name`) contains launcher tokens (`fab`, `add`, `create`, `new`) — preserve settings/preference identities!
    - Trace `'Planner', 'container_entity_unlocked_hubs', entity=entity`.

---

## 3. Required Verification Commands (Run by Codex CLI Before Commit)

1. Full suite + coverage:
   ```powershell
   & 'D:\STUDY\Test Development\LLMDroid\.repro\venv\Scripts\python.exe' -m pytest tests/maestro_tests --cov=maestro --cov-report=term-missing
   ```
   Must exit `0` with `>= 90%` coverage.
2. Real captured page verification on `page-41.json`, `page-42.json`, and `page-45.json` (`outputs/timeplanner-phase6_1-20261205T200219Z/round-01/maestro-observations/`) asserting `creation_workflow._creation_form` produces 1 title, 1 field, 1 submit (`buttonDefaultPositive` / `apply_button`), and 1 cancel on all three.
3. `git diff --name-only` verification ensuring zero §3.1 DroidBot files modified, zero app-specific strings in `maestro/`, and the 5 uncommitted `exploration_viewer` files + `.vscode/` untouched.
4. Selective commit (`git add` allowlisted files ONLY + `git commit -m "feat: implement MAESTRO Phase 7 generic coverage fixes"`).
