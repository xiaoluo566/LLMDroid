# MAESTRO-LLMDroid Phase 8 High-Impact Optimization Handoff (For Codex CLI)

> **Execution Model Note**: This specification is the single-shot (`仅提出一次仅开发改动一次`) Phase 8 optimization contract targeting ONLY high-impact coverage bottlenecks identified from Phase 7 real-device traces (`timeplanner-phase7-20261206T071653Z`, `fing-phase7-20261206T083133Z`, `wikipedia-phase7-20261206T093959Z`).

---

## 0. Hard Boundaries (MUST NOT VIOLATE)

1. **ZERO §3.1 DroidBot Base Edits**:
   - NEVER edit `utg_based_policy.py`, `utg_greedy_search_policy.py`, `utg.py`, `device.py`, `device_state.py`, `input_manager.py`, `llm_agent.py`, `state_cluster.py`, `androlog_monitor.py`, `cv_monitor.py`, `droidbot.py`, `input_event.py`, `adapter/*`, `outputs/run-app-comparison.py`, or `outputs/timeplanner_stop_rules.py`.
2. **ZERO App-Specific Hardcoding**:
   - NEVER reference package names, Activity names, app-specific resource IDs, or app names (`TimePlanner`, `Fing`, `Wikipedia`, `com.albul.timeplanner`, `com.overlook.android.fing`, `org.wikipedia`, `OnboardingActivity`, `CreateAccountActivity`, `hidden_camera`, `contact_tellafriend`, etc.) in `maestro/` logic.
   - Keep existing `_TIMEPLANNER` / `_timeplanner_occluded_views` in `android_bridge.py` untouched.
3. **Allowlisted Source Files ONLY**:
   - `LLMDroid-Droidbot/droidbot/maestro/android_runtime.py`
   - `LLMDroid-Droidbot/droidbot/maestro/android_oracle.py`
   - `LLMDroid-Droidbot/droidbot/maestro/creation_workflow.py`
   - `LLMDroid-Droidbot/droidbot/maestro/guidance_evidence.py`
   - `LLMDroid-Droidbot/droidbot/maestro/reactive_form.py`
   - `LLMDroid-Droidbot/droidbot/maestro/subtree_frontier.py`
4. **Preserve Uncommitted Viewer & IDE Files**:
   - NEVER modify, stage, or revert:
     - `LLMDroid-Droidbot/droidbot/exploration_viewer.py`
     - `LLMDroid-Droidbot/droidbot/resources/exploration/app.js`
     - `LLMDroid-Droidbot/droidbot/resources/exploration/index.html`
     - `LLMDroid-Droidbot/droidbot/resources/exploration/style.css`
     - `tests/maestro_tests/test_exploration_viewer.py`
     - `.vscode/`
5. **SDD + TDD Workflow**:
   - Update `documents/MAESTRO_ANDROID_SDD.md` first with Phase 8 contracts.
   - Write comprehensive RED tests in `tests/maestro_tests/test_phase8_coverage_breakthrough.py`.
   - Implement clean, minimal, well-tested fixes in the allowlisted `maestro/*.py` files until GREEN.
   - Run full regression & coverage (`>= 90%`), self-review `git diff`, and create ONE selective commit: `feat: implement MAESTRO Phase 8 high-impact coverage fixes`.

---

## 1. Phase 7 Trace Root-Cause Summary & High-Impact Fixes

### Fix 1 — Escape Hardware-`BACK`-Disabled Modals/Paywalls & Fix `BACK` Preflight Rejection
**Target Files**: `android_runtime.py`, `guidance_evidence.py`, `subtree_frontier.py`

- **Trace Evidence**:
  1. `fing-phase7 [016..033]`: In the `Tools` tab, clicking `hidden_camera` opened a full-screen premium upsell/onboarding screen (`com.overlook.android.fing/.ui.marketing.onboarding.base.OnboardingActivity`) whose exit control is `action2: "我会考虑一下"` and where Android hardware `BACK` (`KEYCODE_BACK`) is a no-op. `_complete_frontier_back` issued hardware `BACK` twice and terminated the entire `Tools` frontier after only 3 actions (`frontier_backtrack_did_not_return`), forfeiting 10+ unvisited tool activities (`MobileToolLauncherActivity`, `ServiceScanActivity`, `WiFiScanActivity`, `WakeOnLanActivity`, `OutageListActivity`, `TcpServicesActivity`).
  2. `fing-phase7 [168..173]`: `android_runtime.py` `preflight()` called `bind_event(action, fresh, self.before, self.state)` BEFORE short-circuiting `action.kind == ActionKind.BACK`. When a dynamic screen ticked between planning and preflight (`state_str` changed), `bind_event` raised `ValueError` and `preflight` rejected `back:android:back` (`NOT_DISPATCHED`), killing the frontier with `follow_up_not_dispatched`.
- **Required Design**:
  1. **`android_runtime.py` (`preflight`)**:
     - Before calling `bind_event(action, fresh, self.before, self.state)`, check if `action.kind == ActionKind.BACK`:
       - Hardware `BACK` does not bind to a widget in `self.before`. Return `True` if `self._belongs(fresh)` and (`not self._before_activity` or `fresh.foreground_activity == self._before_activity`); otherwise return `False`.
  2. **`guidance_evidence.py` (`_DISMISS_ACTION`)**:
     - Expand `_DISMISS_ACTION` with generic polite-decline / modal-dismiss phrases so they are both skipped during forward selection AND recognized as safe backtrack escape buttons:
       - Chinese: `我会考虑一下`, `以后再说`, `下次再说`, `不，谢谢`, `不了`
       - English: `no thanks`, `maybe next time`, `skip for now`, `got it`
  3. **`subtree_frontier.py` (`SubtreeFrontierSession`)**:
     - Add `tried_backtrack_dismiss_ids: frozenset[str] = frozenset()` with default `frozenset()` so all existing positional/keyword constructors remain compatible.
  4. **`android_runtime.py` (`_complete_frontier_back` & `_resume_frontier_frame`)**:
     - Inside `_complete_frontier_back`, when `not changed` after a frontier backtrack step:
       - Before retrying a second hardware `BACK` or calling `_stop_frontier('frontier_backtrack_did_not_return')`, search `page.widgets` for a visible, unoccluded, clickable dismiss/close button:
         - `not widget.input_occluded`
         - `widget.supports(ActionKind.CLICK)`
         - `widget.widget_id not in session.tried_backtrack_dismiss_ids`
         - `not is_external_risk_control(widget.resource_id, widget.text)`
         - `dismiss_action(widget.text, widget.resource_id)` is `True`
       - Note on widget ordering/selection: prefer buttons whose `text` matches explicit polite-decline/dismiss/close/cancel patterns (sorted deterministically, e.g., preferring matching `widget_id` / `resource_id`).
       - If such a dismiss widget is found:
         - Update `self._frontier_session = replace(session, tried_backtrack_dismiss_ids=session.tried_backtrack_dismiss_ids | {dismiss_widget.widget_id}, last_backtrack_state_id=page.state_id, pending_backtrack=True)`.
         - Plan clicking `dismiss_widget` via `self._plan_frontier_step(FrontierAction(ActionKind.CLICK, dismiss_widget.widget_id, dismiss_widget.resource_id, dismiss_widget.text, (), False, False, 'back'), budget, page, evidence, top.depth)` and `return`.
       - Otherwise, keep the existing fallback: if `session.last_backtrack_state_id is not None`, call `self._stop_frontier('frontier_backtrack_did_not_return')`; else set `last_backtrack_state_id=page.state_id` and call `self._plan_frontier_back(budget, page, evidence, depth)`.
     - In `_resume_frontier_frame`, reset `tried_backtrack_dismiss_ids=frozenset()` alongside `pending_backtrack=False, last_backtrack_state_id=None`.

---

### Fix 2 — External-Jump Frontier Recovery + Generic External/Social/Import Risk Expansion + Adaptive `to_state` Recapture
**Target Files**: `guidance_evidence.py`, `subtree_frontier.py`, `android_runtime.py`

- **Trace Evidence**:
  1. `wikipedia-phase7` lost 3 frontier sessions at `[220]` (`导入列表`), `[463]` (`了解详情`), and `[509]` (`Facebook粉丝专页`), and `fing-phase7` lost `[099]` (`告诉朋友`), because each click jumped outside the tested app and immediately aborted the frontier session (abandoning 10–17 unexplored hub actions).
  2. `fing-phase7` had `10` MAESTRO `EXECUTION_UNKNOWN: Post-action UI observation unavailable after read-only action` events (and `282` total missing `stop_state` events in DroidBot) with `0` successful `to_state_recaptured` events because `MAX_TO_STATE_RECAPTURES = 2` with fixed `0.5s` sleep (`1.0s` max) is shorter than heavy activity transition settle time on Fing under Android Accessibility.
- **Required Design**:
  1. **`guidance_evidence.py` (`_EXTERNAL_RISK_CONTROL`)**:
     - Expand `_EXTERNAL_RISK_CONTROL` with generic social / external-web / help-feedback / share-invite / import-export controls:
       - English: `facebook`, `twitter`, `instagram`, `youtube`, `linkedin`, `tiktok`, `reddit`, `telegram`, `discord`, `github`, `learn more`, `read more`, `more info`, `help center`, `feedback`, `contact us`, `tell a friend`, `invite friends`, `refer a friend`, `import list`, `export list`, `export data`, `import data`, `open in browser`
       - Chinese: `了解详情`, `了解更多`, `查看帮助`, `帮助与反馈`, `意见反馈`, `联系我们`, `告诉朋友`, `邀请好友`, `推荐给朋友`, `粉丝专页`, `导入列表`, `导出列表`, `导入数据`, `导出数据`, `在浏览器中打开`, `社交网络`
     - **CRITICAL INVARIANT**: Do NOT match generic in-app controls like `'details'`, `'查看详情'`, or `'Data'` (`test_phase6_coverage_breakthrough.py:544` asserts `details` is NOT `external_risk`). Keep `\b(?:learn more|read more|more info)\b` distinct from `'details'`/`'view details'`, and `'了解详情'`/`'了解更多'` distinct from `'查看详情'`.
  2. **`subtree_frontier.py` (`SubtreeFrontierSession`)**:
     - Add `external_recoveries: int = 0` with default `0`.
  3. **`android_runtime.py` (`_on_event_result`)**:
     - When `not page or not evidence` and `external_observed and evidence`:
       - Check if `self._active_follow_up is not None and self._frontier_session is not None`:
         - If `session.external_recoveries < 2` and `any(frame.queue for frame in session.frames)` and `self.state.budget.events_left >= 2` and `session.backtracks < MAX_BACKTRACKS`:
           - Preserve the frontier session (`keep_frontier=True`):
             - Note: line 1481 already added `self._active_follow_up.family_action` to `self._attempted_follow_ups` since `record.dispatched` is True.
             - Capture `budget = self.state.budget` before `finish`.
             - Call `self.finish('UNKNOWN', 'Foreground activity moved outside the tested app', evidence_ref=evidence, keep_frontier=True)`.
             - Update `self._frontier_session = replace(session, pending_rescan=True, active_action=None, pending_backtrack=False, external_recoveries=session.external_recoveries + 1)` and `self.state = GoalState(self.run_id, f'{session.parent_goal_id}:rescan', self.version, subgoals=('back:android:back',), budget=budget)` so the next in-app event tick resumes the abandoned hub instead of forfeiting remaining siblings.
         - Otherwise preserve existing `self.finish('UNKNOWN', 'Foreground activity moved outside the tested app', evidence_ref=evidence)`.
  4. **`android_runtime.py` (`MAX_TO_STATE_RECAPTURES` & `_recapture_missing_to_state`)**:
     - Set `MAX_TO_STATE_RECAPTURES = 3` (only triggers when `event_log.dispatched and event_log.to_state is None`).
     - In `_recapture_missing_to_state`, sleep `self._to_state_recapture_delay * attempt` (`0.5s, 1.0s, 1.5s`; total `3.0s` worst-case on real device, `0.0s` in unit tests where `delay == 0`).
     - Keep `_settle_follow_up_progress` at `range(2)` (invariant tested in `test_phase6_coverage_breakthrough.py`).

---

### Fix 3 — Case-Insensitive Entity Verification + Resource-ID-Less `EditText` Tracking + Auth-Form Exclusion & Reactive-Form Deduplication
**Target Files**: `creation_workflow.py`, `android_oracle.py`, `reactive_form.py`, `android_runtime.py`

- **Trace Evidence**:
  1. `timeplanner-phase7 [335..350]`: `create a tag` typed `'Work'` into `input_tag_field` and submitted cleanly; `page-43` displayed `'#work'` (lowercased by the app). Because `matches_confirmed_entry` used case-sensitive `==`, `assess_creation` returned `UNKNOWN`, blocking `_verified_entities` and preventing `container_entity_unlocked_hubs` from unlocking downstream hubs.
  2. `wikipedia-phase7 [312..387]`: On `CreateAccountActivity`, username `EditText` had `resource_id=None`, `bounds=[44, 286, 1036, 431]`, and hint `text='用户名'` (`widget_id='we82c13a0350b5e07'`). Typing `'WikiEditor2024'` changed `widget.text` and mutated DroidBot's hash-based `widget_id` to `'wc1d28681adcf193e'`. `android_oracle._find_editable` failed with `KeyError` -> `UNKNOWN`; `reactive_form` terminated with `UNKNOWN`, and the frontier re-entered `CreateAccountActivity` **3 consecutive times**, burning 100+ seconds and 3 Data LLM calls.
- **Required Design**:
  1. **`creation_workflow.py` (`matches_confirmed_entry`)**:
     - Compare case-insensitively with `.casefold()`:
       - `prior_folded = {(p or '').strip().casefold() for p in prior_texts}`
       - `raw = (observed_text or '').strip()`; `expected = (expected_value or '').strip()`
       - Return `False` if `not raw or not expected or raw.casefold() in prior_folded`
       - Check `.casefold()` on `raw`, `stripped_prefix`, `stripped_count`, and `stripped_both` against `expected.casefold()`.
  2. **`android_oracle.py` (`AndroidRule`, `propose_rule`, `_find_editable`)**:
     - Add `target_bounds: Optional[Tuple[int, int, int, int]] = None` at the END of `AndroidRule` (keeping all existing positional constructor args unchanged!).
     - In `propose_rule`, populate `target_bounds=target.bounds if (kind == 'text_equals' and target is not None) else None`.
     - In `_find_editable(rule, page)`:
       - First try `page.find_widget(rule.widget_id)`.
       - If `KeyError` AND `rule.resource_id is None` AND `rule.target_bounds is not None`:
         - Find all widgets in `page.widgets` where `widget.widget_type in _INPUT_TYPES and widget.resource_id is None and widget.bounds == rule.target_bounds`.
         - If `len(matches) == 1`, return `matches[0]` (and check `!input_occluded` / supports TEXT? keep existing check `widget.widget_type in _INPUT_TYPES and widget.resource_id == rule.resource_id`, which holds).
  3. **`reactive_form.py` (`_find`, `detect_reactive_form`)**:
     - In `_find(page, widget)`:
       - First try exact `item.widget_id == widget.widget_id`.
       - If not found AND `widget.widget_type in {'input', 'editable'}` AND `widget.resource_id is None` AND `widget.bounds is not None`:
         - Search `matches = [item for item in page.widgets if item.widget_type in {'input', 'editable'} and item.resource_id is None and item.bounds == widget.bounds]`.
         - Return `matches[0]` if `len(matches) == 1` else `None`.
       - Check `_controls_ready` and `advance_reactive_form`: note `if field.widget_id in expected` only applies when exact `widget_id` matched, OR map by both `widget.widget_id` and `_find(page, field)`! Better yet, in `_controls_ready`, check `current.text != expected[field.widget_id]` when `field.widget_id in expected` — because `field` is the original `WidgetSnapshot` from `progress.form.fields`, `field.widget_id in expected` IS true when `confirmed_values` stores `field.widget_id`, and `_find(page, field)` returns the bounds-matched updated widget whose `.text` equals `expected[field.widget_id]`! That works cleanly with zero dict key mismatch!
       - Make sure in `assess_reactive_form` (`form_closed`), `not any(_find(page, field) is not None ...)` still works when a non-closing failure screen shows the same bounds input (correctly evaluates `form_closed=False` if input still exists!) vs when the form genuinely closes (input disappears -> `form_closed=True`).
     - In `detect_reactive_form(before, page)`:
       - Reject account authentication / registration forms generically so unauthenticated runs do not stall on server sign-in / sign-up / CAPTCHA screens:
         - Exclude if any widget on `page.widgets` has password indicators (e.g., `widget.widget_type in {'input', 'editable'}` or label/button with normalized `text` or `resource_id` tail matching `\b(?:password|passcode|pin|show password|hide password|captcha|verification code)\b|密码|显示密码|验证码`) OR if the sole `submit` control's normalized label or any page header/title strongly indicates remote account login/signup (`\b(?:log ?in|sign ?in|sign ?up|register|create account|forgot password)\b|^(?:登录|注册|加入|登录/加入.*)$`).
         - **IMPORTANT INVARIANT CHECK**: Ensure genuine local creation / filter / note / task / tag / category / profile forms (`Add`, `Save`, `Create`, `Apply`, `Next`, `Continue`, `Submit`, `OK`, `添加`, `保存`, `确定`, `完成`, `应用`) are NOT excluded!
  4. **`android_runtime.py` (`_attempted_reactive_forms`)**:
     - Track `self._attempted_reactive_forms: set[tuple[str, str]] = set()` on `AndroidRuntime.__init__`.
     - Before starting `_start_follow_up_reactive_form` inside `_advance_frontier`, compute `form_key = (state.foreground_activity or '', form.submit.resource_id or _control_name(form.submit.text))`.
     - If `form_key in self._attempted_reactive_forms`, do NOT trigger reactive form again. Otherwise add `form_key` to `self._attempted_reactive_forms` and proceed.

---

### Fix 4 — Eliminate Long-Route `window_chain` Thrashing & Leaf-Preference Hub Misclassification + Deprioritize Paywall/Auth Controls
**Target Files**: `guidance_evidence.py`, `android_runtime.py`, `subtree_frontier.py`

- **Trace Evidence**:
  1. `timeplanner-phase7 [487..491]`: `_extended_chain_candidates` admitted `c21-f1` (`create new tag`, `route_actions=7`, NOT a structural hub), wasting **128.5 seconds** on `3× (am force-stop + 6 clicks)` before failing `utg_paths_exhausted`. Meanwhile `create a category` (`route=6`, `structural_hub=True`) was bypassed because Window 1 spent all 5 goals on `Misc` -> `Logging settings` -> `select metronome` -> `confirm metronome sound selection` -> `Statistics`!
  2. `guidance_evidence.py`'s `_STRUCTURAL_HUB_CONTROL` included bare `'pref'`, matching `pref_metronome`, `pref_grid_style`, `pref_progress_type`, and missed generic drawer/overflow hubs like `more` / `更多` (`Wikipedia` only found `More` -> `PlacesActivity` at minute 59!).
  3. `fing-phase7 [016]` immediately clicked `hidden_camera` (alphabetically first) into a paywall; `wikipedia-phase7 [031, 460, 502]` hit 3 × 12s `FrontierPlanner.plan_hub` timeouts (`APITimeoutError`).
- **Required Design**:
  1. **`guidance_evidence.py` (`_STRUCTURAL_HUB_CONTROL` & `is_structural_hub_control`)**:
     - Remove bare `pref` from `_STRUCTURAL_HUB_CONTROL` (keep `preferences`, `settings`, `setting`, `应用设置`, `设置`, `通用`).
     - Add top-level navigation / drawer hubs: `more`, `menu`, `drawer`, `explore`, `discover`, `search`, `history`, `bookmarks`, `favorites`, `更多`, `菜单`, `探索`, `发现`, `搜索`, `历史`, `收藏`, `书签`.
     - Reject leaf single-value setter/picker actions before matching `_STRUCTURAL_HUB_CONTROL`:
       - Define `_LEAF_SETTING_ACTION = re.compile(r'^(?:select|set|confirm|choose|toggle|enable|disable|pick|change)\b|^(?:选择|确认|开启|关闭|切换)')`.
       - In `is_structural_hub_control(resource_id, *labels)`: first keep the `dismiss_action` rejection; also reject if the primary function/label (`_control_name(label)` for non-empty labels, checking against `_LEAF_SETTING_ACTION`) starts with a leaf-setting verb UNLESS the action is an explicit container creation (`create_...` / `创建...` — Wait: leaf verbs are `select/set/confirm/choose/toggle/enable/disable/pick/change`, NOT `create/open/navigate/manage/configure/add`).
       - Also make sure Chinese `'设置'` standalone still matches `_STRUCTURAL_HUB_CONTROL` (`Settings` tab/entry), whereas `'选择...'`, `'确认...'`, `'切换...'`, `'设置每行显示数量'` / `'set number of ...'` / `'select metronome'` / `'select grid style'` do NOT falsely qualify! Specifically: for `'设置'`, match `_STRUCTURAL_HUB_CONTROL` ONLY on exact `'设置'` / `'应用设置'` / `'通用'` (already anchored `^(?:...|设置|...)$`!) and exclude `'设置<X>'` leaf setters if any! And checking `_LEAF_SETTING_ACTION` on `_control_name(label)` cleanly rejects `select metronome`, `confirm metronome sound selection`, `select grid style`, `set number of concurrent activities`, while preserving `open 'Logging' settings` (`open` != `select/set`), `open settings`, `navigate to 'More'`, `navigate to 'Tools'`, `create category`!
     - **CRITICAL INVARIANT**: `is_structural_hub_control('app:id/data', 'Data')` MUST remain `False` (`test_phase6_coverage_breakthrough.py`), and `dismiss_action` controls MUST remain `False` (`test_phase7_coverage_breakthrough.py`).
  2. **`android_runtime.py` (`_extended_chain_candidates`)**:
     - Tighten `_extended_chain_candidates(candidates, summaries)` from unconditional `route_actions <= 10` to:
       ```python
       (summary['route_actions'] <= 5 or (
           summary['route_actions'] <= 10
           and summary['structural_hub']
           and (summary['first_entry'] or summary['unreached_navigation'])
       ))
       ```
     - Preserves `test_phase7_coverage_breakthrough.py:459` (`Tools`, `route_actions=10`, `structural_hub=True`, `first_entry=True`) while preventing non-hub 6–10-hop `am force-stop` thrashing like `c21-f1` (`route_actions=7`).
  3. **`subtree_frontier.py` (`_PROMO_CONTROL`, `_frontier_action`, `FrontierPlanner.__init__`)**:
     - Expand `_PROMO_CONTROL` to also match paywall / trial / account-wall patterns:
       `free trial|premium|subscribe|subscription|upgrade|sign in|log in|create account|免费试用|高级功能|高级版|升级|订阅|会员|登录|注册|加入`
     - In `_frontier_action`, evaluate `_PROMO_CONTROL.search(_control_name(...))` against BOTH `(action.resource_id or '').rpartition('/')[2]` AND `action.label` so trial/login banners (`免费试用`, `Fing Premium`, `登录/加入维基百科`) get `low_value_promo=True` and are strictly explored AFTER free in-app tools & module actions in `_heuristic_key`!
     - Lower `FrontierPlanner.__init__` default `timeout_seconds=8.0` (from `12.0`).

---

## 2. Preserved Test Invariants (DO NOT REGRESS)

Verify all existing suites remain 100% GREEN:
- `tests/maestro_tests/test_phase6_coverage_breakthrough.py`
  - `MAX_SIBLINGS_BY_DEPTH == (10, 4, 2)`
  - `MAX_SUBTREE_ACTIONS == 20`
  - `is_structural_hub_control('app:id/data', 'Data') is False`
  - `is_external_risk_control(..., 'details')` / `查看详情` is `False`
  - `_settle_follow_up_progress` 2-call recapture test
  - `frontier_shortlist` `priority=3` and `navigation_dispatch_cap` tests
- `tests/maestro_tests/test_phase7_coverage_breakthrough.py`
  - All 7 Phase 7 tests including `test_window_chain_relaxes_radius_only_for_healthy_high_value_routes` (`route=10`, `Tools`)
- `tests/maestro_tests/test_reactive_form.py`, `test_android_oracle.py`, `test_guidance_follow_up_runtime.py`, `test_window_chain.py`, `test_android_input_occlusion.py`, `test_exploration_viewer.py`

---

## 3. Verification Commands & Acceptance Gate

Run in `d:\STUDY\Test Development\LLMDroid-multiagent` with:
- Python: `D:\STUDY\Test Development\LLMDroid\.repro\venv\Scripts\python.exe`
- `PYTHONPATH=LLMDroid-Droidbot/droidbot`
- Command:
  ```powershell
  $env:PYTHONPATH = "LLMDroid-Droidbot\droidbot"
  & "D:\STUDY\Test Development\LLMDroid\.repro\venv\Scripts\python.exe" -m pytest tests/maestro_tests --cov=maestro --cov-report=term-missing
  ```
- **Acceptance**:
  1. `0` failed, all tests passing (`> 928` tests with new Phase 8 tests).
  2. MAESTRO statement coverage `>= 90%`.
  3. `git diff --name-only HEAD` contains ONLY `documents/MAESTRO_ANDROID_SDD.md`, allowlisted `maestro/*.py` files, and `tests/maestro_tests/test_phase8_coverage_breakthrough.py` (+ `documents/PHASE8_CODEX_HANDOFF.md` if untouched or leave clean). Do NOT modify or stage the 5 `exploration_viewer` files or `.vscode/`.
  4. Selective commit: `feat: implement MAESTRO Phase 8 high-impact coverage fixes`.
