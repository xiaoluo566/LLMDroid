# MAESTRO-LLMDroid Phase 9 High-Impact Optimization Handoff (For Codex CLI)

> **Execution Model Note**: This specification is the single-shot (`仅提出一次仅开发改动一次`) Phase 9 optimization contract targeting ONLY high-impact coverage bottlenecks identified from Phase 8 real-device traces (`timeplanner-phase8-20261206T174158Z`, `fing-phase8-20261206T185717Z`, `wikipedia-phase8-20261206T200443Z`).

---

## 0. Hard Boundaries (MUST NOT VIOLATE)

1. **ZERO §3.1 DroidBot Base Edits**:
   - NEVER edit `utg_based_policy.py`, `utg_greedy_search_policy.py`, `utg.py`, `device.py`, `device_state.py`, `input_manager.py`, `llm_agent.py`, `state_cluster.py`, `androlog_monitor.py`, `cv_monitor.py`, `droidbot.py`, `input_event.py`, `adapter/*`, `outputs/run-app-comparison.py`, or `outputs/timeplanner_stop_rules.py`.
2. **ZERO App-Specific Hardcoding**:
   - NEVER reference package names, Activity names, app-specific resource IDs, or app names (`TimePlanner`, `Fing`, `Wikipedia`, `com.albul.timeplanner`, `com.overlook.android.fing`, `org.wikipedia`, `open_ports`, `SearchActivity`, `WikipediaLanguagesActivity`, etc.) in `maestro/` logic.
   - Keep existing `_TIMEPLANNER` / `_timeplanner_occluded_views` in `android_bridge.py` untouched.
3. **Allowlisted Source & Test Files ONLY**:
   - Documentation: `documents/MAESTRO_ANDROID_SDD.md`, `documents/PHASE9_CODEX_HANDOFF.md`
   - MAESTRO source (ONLY 2 files):
     - `LLMDroid-Droidbot/droidbot/maestro/android_runtime.py`
     - `LLMDroid-Droidbot/droidbot/maestro/subtree_frontier.py`
   - Tests:
     - New file: `tests/maestro_tests/test_phase9_coverage_breakthrough.py`
     - Explicitly allowlisted constant updates ONLY (2 lines total):
       - `tests/maestro_tests/test_subtree_frontier.py` (line 185: `8.0` -> `15.0`)
       - `tests/maestro_tests/test_phase8_coverage_breakthrough.py` (line 434: `8.0` -> `15.0`)
4. **Preserve Uncommitted Viewer & IDE Files**:
   - NEVER modify, stage, or revert:
     - `LLMDroid-Droidbot/droidbot/exploration_viewer.py`
     - `LLMDroid-Droidbot/droidbot/resources/exploration/app.js`
     - `LLMDroid-Droidbot/droidbot/resources/exploration/index.html`
     - `LLMDroid-Droidbot/droidbot/resources/exploration/style.css`
     - `tests/maestro_tests/test_exploration_viewer.py`
     - `.vscode/`
5. **SDD + TDD Workflow**:
   - Update `documents/MAESTRO_ANDROID_SDD.md` first with Phase 9 contracts.
   - Write comprehensive RED tests in `tests/maestro_tests/test_phase9_coverage_breakthrough.py`.
   - Implement clean, minimal, well-tested fixes in `subtree_frontier.py` and `android_runtime.py` until GREEN.
   - Run full regression & coverage (`>= 90%`), self-review `git diff`, and create ONE selective commit: `feat: implement MAESTRO Phase 9 high-impact coverage fixes`.

---

## 1. Phase 8 Trace Forensics & 4 High-Impact Generic Fixes

### Pillar 1 — Gate Form-Submit Write Classification on Actual Form Pages (`_is_recoverable_missing_to_state`)
**Target File**: `LLMDroid-Droidbot/droidbot/maestro/android_runtime.py`

- **Phase 8 Evidence**:
  - `outputs/fing-phase8-20261206T185717Z` successfully escaped `hidden_camera`'s upsell screen via `我会考虑一下` (`[038] PASS`) and immediately clicked the `open_ports` hub card (`text="找到开放端口 探测服务器或主机的开放端口，以验证网络的安全策略。"` on `Tools`, a read-only hub with zero editable fields).
  - Because `creation_workflow._SUBMIT_PREFIXES` includes `'找到开放'`, `_is_submit_control(widget)` in `android_runtime.py:1411` returned `True` unconditionally even on a non-form hub page, classifying the click as `uncertain_write=True` when Android Accessibility returned `to_state=None`, tripping `unverified_dispatch` and aborting the run at **17m 20s** (`12,849` methods vs prior best `15,203`).
- **Required Design**:
  1. In `android_runtime.py`, inside `_is_recoverable_missing_to_state(self, action, device_state)` (currently around L1409–1414):
     - Replace `or _is_submit_control(widget)` with `or widget.widget_id in _form_submit_widget_ids(self.before)`.
     - `_form_submit_widget_ids(page)` (already imported from `.subtree_frontier`) returns submit-control IDs **only** when the page has at least one non-search editable input field.
     - Keep `is_commit_control(widget)` unconditional so standalone commit/destructive controls (`Save`, `Delete`, `Confirm`, `Reset`, `保存`, `删除`, `确认`, etc.) on non-form pages still set `uncertain_write=True` (preserving `test_android_runtime.py:278`).

---

### Pillar 2 — Prevent Optional `FrontierPlanner.plan_hub` Timeouts from Tripping `consecutive_planner_request_failures`
**Target Files**: `LLMDroid-Droidbot/droidbot/maestro/subtree_frontier.py`, `LLMDroid-Droidbot/droidbot/maestro/android_runtime.py`

- **Phase 8 Evidence**:
  - `outputs/timeplanner-phase8-20261206T174158Z` had reached `3,539` methods at **48m 6s** inside a productive post-`create tag` frontier when 3 consecutive `FrontierPlanner.plan_hub` requests (`hub:39`, `hub:40`, `hub:52`) timed out at `8.0s` on child frames (`[312]`, `[320]`, `[400]`), logging 3 consecutive `role='Planner', event='request_failed'` rows and triggering `outputs/timeplanner_stop_rules.py` (`consecutive_planner_request_failures`), aborting the run with 12 minutes left on the clock.
- **Required Design**:
  1. **`subtree_frontier.py` (`FrontierPlanner`)**:
     - Change default `timeout_seconds` in `FrontierPlanner.__init__(self, backend, timeout_seconds=15.0)` from `8.0` to `15.0` (matching realistic model response latencies).
     - Initialize `self.last_call_failed = False` in `__init__`.
     - Inside `FrontierPlanner.plan_hub(...)`:
       - Set `self.last_call_failed = False` at method entry.
       - Inside `except Exception:`, set `self.last_call_failed = True` before returning `(ranked, remaining)`.
       - Keep the return signature `(tuple[FrontierAction, ...], Budget)` unchanged so all callers and existing tests remain compatible.
  2. **`android_runtime.py`**:
     - Initialize `self._frontier_planner_paused = False` in `AndroidRuntime.__init__`.
     - Reset `self._frontier_planner_paused = False`:
       - On every fresh top-level guidance window in `select(...)` (`if not retry and not chain:`), and
       - Whenever a core Planner call succeeds: in `_choose_guidance` when `choice.candidate is not None`, and in `_plan_at_arrival` when `selected.selection is not None`.
     - In `AndroidRuntime._frontier_frame(...)` (currently around L1878–1882):
       - Invoke `self.frontier_planner.plan_hub(...)` **ONLY** for depth-0 root hubs when not paused:
         ```python
         if (depth == 0 and not self._frontier_planner_paused
                 and len({action.widget_id for action in actions}) > MAX_SIBLINGS_BY_DEPTH[0]
                 and budget.model_calls_left > 1):
             actions, budget = self.frontier_planner.plan_hub(
                 self.run_id, goal_id, page, actions, budget, f'{goal_id}:hub:{page.state_version}',
                 self._frontier_seen_activities, self._frontier_seen_resources,
             )
             if getattr(self.frontier_planner, 'last_call_failed', False):
                 self._frontier_planner_paused = True
         ```
       - Rationale: Child frames (`depth >= 1`) already have tight sibling caps (`(10, 4, 2)`) and strong heuristic ordering, so spending slow optional LLM calls there adds latency and failure risk for minimal gain; pausing optional `plan_hub` after 1 failure until a core Planner response succeeds guarantees optional hub-reordering can never produce 3 consecutive `Planner` `request_failed` records.
  3. **Allowlisted Test Updates**:
     - Update the hardcoded `8.0` default timeout expectation to `15.0` ONLY in `tests/maestro_tests/test_subtree_frontier.py:185` and `tests/maestro_tests/test_phase8_coverage_breakthrough.py:434`.

---

### Pillar 3 — Multi-Step `BACK` Tolerance in `_complete_frontier_back` (IME Keyboard / Intermediate Screen Dismissal)
**Target Files**: `LLMDroid-Droidbot/droidbot/maestro/subtree_frontier.py`, `LLMDroid-Droidbot/droidbot/maestro/android_runtime.py`

- **Phase 8 Evidence**:
  - `outputs/wikipedia-phase8-20261206T200443Z` terminated BOTH `Search` frontiers (`[129]` and `[412]`, aborting `[412]` after only 5 actions) with `frontier_backtrack_did_not_return`.
  - At `[406]`, issuing `BACK` on an open search screen (`State174`) dismissed the IME keyboard/overlay (`changed=True`, moving to `State209` still on the same intermediate activity). Because `State209`'s activity was not one of the ancestor hub frames on `session.frames`, `android_runtime.py:2086` immediately called `self._stop_frontier('frontier_backtrack_did_not_return')` without issuing a second `BACK` to actually leave the screen.
- **Required Design**:
  1. **`subtree_frontier.py` (`SubtreeFrontierSession`)**:
     - Add `backtrack_steps: int = 0` to `SubtreeFrontierSession` (default `0`, backwards-compatible).
  2. **`android_runtime.py` (`_complete_frontier_back` & `_resume_frontier_frame`)**:
     - In `_complete_frontier_back` (around L2078–2086):
       - Keep `if not changed:` branch unchanged (so non-closing `BACK` + dismiss fallback + stop in `test_phase8_coverage_breakthrough.py` remain untouched).
       - When `changed` is `True`, after checking exact `hub_state_id`, `_on_frontier_hub`, and in-app ancestor `hub_activity` re-anchoring:
         If `self._belongs(state)` and none matched yet, and `session.backtrack_steps < 2` and `page.state_id != session.last_backtrack_state_id`:
         - Update `self._frontier_session = replace(session, last_backtrack_state_id=page.state_id, backtrack_steps=session.backtrack_steps + 1)`
         - Call `self._plan_frontier_back(budget, page, evidence, len(session.frames))` and `return` (still bounded by `_frontier_can_continue` / `MAX_BACKTRACKS`).
       - Otherwise, call `self._stop_frontier('frontier_backtrack_did_not_return')`.
     - In `_resume_frontier_frame` (around L2112–2115):
       - Reset `backtrack_steps=0` alongside `pending_backtrack=False, last_backtrack_state_id=None, tried_backtrack_dismiss_ids=frozenset()`.

---

### Pillar 4 — Post-Transition `UNKNOWN` Activity Exploration + Cross-Window Non-PASS Cooldown + Stop Exhausted-Hub Window Chaining
**Target File**: `LLMDroid-Droidbot/droidbot/maestro/android_runtime.py`

- **Phase 8 Evidence**:
  1. `wikipedia-phase8` `[320..337]` and `[349..366]`: `add a language` clicked a button that opened a brand-new activity (`Languages` picker), yet `goal-oracle` returned `UNKNOWN` ("screen opened, no language added yet"). Because `status == 'UNKNOWN'`, `_complete_primary` abandoned the brand-new activity without launching frontier exploration AND the very next window (`[349]`) re-selected `add a language` again over untouched `open more options menu` (`structural_hub=True, unvisited_module=True`, which unlocks Settings!).
  2. `timeplanner-phase8` `[202..244]`: After `open logging settings` completed with `frontier_exhausted` (`cluster '14'` / `'15'`), `window_chain` stayed trapped on leaf setting actions inside that same exhausted cluster (`set metronome` → `select 'None' sound`, both `UNKNOWN`) instead of chaining out to `Control` / `create tag`.
- **Required Design**:
  1. **4a — Cross-Window Non-PASS Cooldown for Dispatched Non-Navigation Candidates**:
     - Initialize `self._non_pass_attempted_origins = set()` in `AndroidRuntime.__init__`.
     - Keep `_window_failed_candidates` clearing behavior in `select(...)` completely unchanged (preserves `test_phase7_coverage_breakthrough.py:297-314`).
     - In `_finish_function(...)` (around L1042–1070):
       - When `status == 'PASS'` and `self.candidate is not None`: `self._non_pass_attempted_origins.discard(candidate_origin(self.candidate))`.
       - When `self._guidance_budget is not None and self.candidate is not None and self._live_frontier_action is None and mark_attempted and status in {'FAIL', 'UNKNOWN'} and not is_navigation_function(self.candidate.function) and (self._goal_dispatched or (self.state is not None and self.state.observed_action_ids))`:
         `self._non_pass_attempted_origins.add(candidate_origin(self.candidate))`.
     - In `_rank_guidance(...)` (around L644):
       - Compute `non_pass_attempted = not is_navigation_function(candidate.function) and candidate_origin(candidate) in self._non_pass_attempted_origins`.
       - Include it in `deprioritized = verified or recent_route_failure or route_failed_cluster or non_pass_attempted`.
       - Effect: Dispatched non-navigation goals that yielded `UNKNOWN`/`FAIL` are deprioritized across subsequent windows (so untouched `structural_hub`, `unvisited_module`, `first_entry`, and `container_creation` candidates cleanly take priority), while still remaining selectable as a last-resort fallback.
  2. **4b — Explore Newly Opened Activity After `UNKNOWN` Single-Click Primary Goal**:
     - In `_complete_primary(...)` (around L1820–1844):
       - IMPORTANT: Capture `before_activity = self._before_activity` BEFORE calling `self.finish(...)` (since `finish()` clears `self._before_activity = None`).
       - Compute:
         ```python
         activity_changed = bool(
             before_activity and device_state is not None
             and getattr(device_state, 'foreground_activity', None) != before_activity
         )
         recover_transition = (
             status == 'UNKNOWN' and explore and prior is not None
             and page is not None and page.state_id != prior.state_id
             and activity_changed and budget is not None and budget.events_left >= 2
         )
         ```
       - Launch the frontier when `recover_live or recover_transition or (status == 'PASS' and explore)`, passing `only_revealed=only_revealed and not recover_live and not recover_transition`.
  3. **4c — Exclude Exhausted-Cluster Leaf Actions From `window_chain`**:
     - In `select(...)` under `if chain:` (around L333–350):
       - Exclude non-navigation, non-creation leaf candidates whose `target_cluster_id` is already in `self._frontier_exhausted_hubs`:
         ```python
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
         ```

---

## 2. Verification & Commit Protocol for Codex CLI

1. **Test Runner Command (AVOID `coverage` module shadowing)**:
   - Because `LLMDroid-Droidbot\droidbot\coverage` shadows Python's `coverage.py` if added to `sys.path` first, run full pytest + MAESTRO statement coverage via Python in `D:\STUDY\Test Development\LLMDroid\.repro\venv\Scripts\python.exe` by pre-importing `site` / `coverage` from venv BEFORE inserting `LLMDroid-Droidbot/droidbot` into `sys.path`, starting `coverage.Coverage(data_file='.tmp_cov', source=['LLMDroid-Droidbot/droidbot/maestro'])`, running `pytest.main(['tests', '-q', '-p', 'no:pytest_cov', '-p', 'no:cacheprovider'])`, printing `cov.report()`, and deleting `.tmp_cov` in `finally`.
   - Required result: `0 failed`, MAESTRO statement coverage `>= 90%`.
2. **Pre-Commit Audit**:
   - Inspect `git status -s` and `git diff --name-only ff897a8 HEAD`.
   - Verify ZERO edits to §3.1 DroidBot base files, ZERO app-specific hardcoding in `maestro/`, and the 5 `exploration_viewer` files + `.vscode/` remain untouched/unstaged.
3. **Selective Commit**:
   - Stage ONLY:
     - `documents/MAESTRO_ANDROID_SDD.md`
     - `documents/PHASE9_CODEX_HANDOFF.md`
     - `LLMDroid-Droidbot/droidbot/maestro/subtree_frontier.py`
     - `LLMDroid-Droidbot/droidbot/maestro/android_runtime.py`
     - `tests/maestro_tests/test_phase9_coverage_breakthrough.py`
     - `tests/maestro_tests/test_subtree_frontier.py`
     - `tests/maestro_tests/test_phase8_coverage_breakthrough.py`
   - Commit with message: `feat: implement MAESTRO Phase 9 high-impact coverage fixes`.
