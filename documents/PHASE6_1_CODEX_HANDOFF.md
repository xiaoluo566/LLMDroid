# MAESTRO Phase 6.1 Implementation Handoff (Generic §3.2 Fixes Only)

> **Scope & Hard Constraints**
> 1. **ZERO §3.1 edits**: Never modify any §3.1 DroidBot file (`utg_based_policy.py`, `utg_greedy_search_policy.py`, `utg.py`, `device.py`, `device_state.py`, `input_manager.py`, `llm_agent.py`, `state_cluster.py`, `androlog_monitor.py`, `cv_monitor.py`, `droidbot.py`, `input_event.py`, `adapter/*`, `outputs/run-app-comparison.py`, `outputs/timeplanner_stop_rules.py`).
> 2. **ZERO app-specific hardcoding**: Never add any app package names, activity names, resource IDs, or app names specific to TimePlanner, Wikipedia, or Fing. Keep existing `_timeplanner_occluded_views` in `android_bridge.py` untouched.
> 3. **Preserve 5 uncommitted viewer files untouched**: Never edit, stage, or revert `LLMDroid-Droidbot/droidbot/exploration_viewer.py`, `LLMDroid-Droidbot/droidbot/resources/exploration/{app.js,index.html,style.css}`, `tests/maestro_tests/test_exploration_viewer.py`, or `.vscode/`.
> 4. **Workflow**: Update `tests/maestro_tests/test_phase6_coverage_breakthrough.py` (RED -> GREEN TDD), implement the 5 generic §3.2 fixes below inside the 6 allowlisted `LLMDroid-Droidbot/droidbot/maestro/` modules ONLY, update `documents/MAESTRO_ANDROID_SDD.md`, run `D:\STUDY\Test Development\LLMDroid\.repro\venv\Scripts\python.exe -m pytest tests/maestro_tests --cov=maestro --cov-report=term-missing` (`0` failures, `>= 90%` coverage), self-review `git diff`, and selectively `git add` + commit only allowlisted files.

---

## Fix 1 — App Locale / Language-Mutation Guard & Frontier `external_risk` Blocking

**Files**: `LLMDroid-Droidbot/droidbot/maestro/guidance_evidence.py`, `LLMDroid-Droidbot/droidbot/maestro/android_runtime.py`

1. In `guidance_evidence.py`:
   - Extend `is_external_risk_control(resource_id: str | None, *labels: str) -> bool` using a generic `_LOCALE_MUTATION_CONTROL` pattern (applied against `_control_name(name)` for the resource tail and each label, plus normalized raw strings for non-ASCII locale scripts) matching:
     - App UI-language / locale switcher controls:
       `\b(?:pref lang|app lang|app language|ui language|change language|select language|language pref|language settings|display language|locale)\b`, or normalized labels in `{'language', 'language default', '语言', '语言 默认', '应用语言', '切换语言'}`.
     - Common non-English/non-Chinese locale picker rows (`afrikaans`, `deutsch`, `español`, `espanol`, `français`, `francais`, `italiano`, `português`, `portugues`, `русский`, `العربية`, `한국어`, `日本語`, `हिन्दी`, `polski`, `türkçe`, `nederlands`, `svenska`, `česky`, `українська`, `bahasa`, `tiếng việt`, `indonesian`, `català`, `euskara`, `galego`).
   - Preserve 100% compatibility with `tests/maestro_tests/test_phase6_coverage_breakthrough.py::test_generic_control_classifiers` (`Data`, `Export tasks`, `Login`, `Sign up`, `Settings`, `Tools`, `应用设置`, etc. must remain `external_risk=False`).
2. In `android_runtime.py`:
   - In `_dispatch_frontier_next`: add `and not option.external_risk` to the candidate selection predicate so `SubtreeFrontierSession` never dispatches `external_risk` controls (`Share`, `Rate`, `Donate`, `Backup`, `Privacy Policy`, `pref_lang`, foreign locale rows). Note: `discover_frontier_actions` must continue returning `external_risk=True` actions (ranked last) so existing unit tests on `discover_frontier_actions` stay green.
   - In `_activate_live_frontier`: filter `actions = tuple(a for a in actions if not a.external_risk)` before picking `top = actions[0]`; return `None` if empty.

---

## Fix 2 — Resource-ID & Multi-Word Submit Control Detection

**Files**: `LLMDroid-Droidbot/droidbot/maestro/reactive_form.py`, `LLMDroid-Droidbot/droidbot/maestro/creation_workflow.py`

1. In `reactive_form.py`:
   - Expand `_SUBMIT` with generic positive form-submission tokens:
     `'register'`, `'login'`, `'signin'`, `'signup'`, `'start'`, `'run'`, `'scan'`, `'ping'`, `'send'`, `'post'`, `'positive'`, `'新建'`, `'登录'`, `'注册'`, `'开始'`, `'运行'`, `'扫描'`, `'发送'`.
   - Expand `_NEGATIVE` with `'reset'`, `'clear'`, `'forgot'`, `'skip'`, `'back'`, `'重置'`, `'清除'`, `'忘记'`, `'跳过'`, `'返回'`.
   - Update `_is_submit_control(widget)`:
     - Require `widget.widget_type in {'button', 'clickable'}`, `not widget.checkable`, `not widget.input_occluded`, `widget.supports(ActionKind.CLICK)`.
     - Reject if `is_external_risk_control(widget.resource_id, widget.text)` is `True` (so OAuth controls like `'Sign in with Google'` or `'Login Facebook'` never match as form submit controls).
     - Reject if `label in _NEGATIVE or tokens & _NEGATIVE`.
     - Separate `label_tokens = set(label.split())` and `tail_tokens = set(tail.split())`.
     - Return `True` if:
       - `label in _SUBMIT`, OR
       - `bool(tail_tokens & _SUBMIT)` (even when `widget.text` is non-empty/localized, e.g. `apply_button` with `'Stoor'` or `'保存类别'`!), OR
       - `bool(label)` and (`bool(label_tokens & _SUBMIT)` or `label.startswith(_SUBMIT_PREFIXES)` where `_SUBMIT_PREFIXES` covers `'保存'`, `'创建'`, `'新建'`, `'添加'`, `'提交'`, `'确认'`, `'应用'`, `'登录'`, `'注册'`, `'开始'`, `'运行'`, `'扫描'`, `'查找开放'`, `'找到开放'`, `'save '`, `'create '`, `'add '`, `'submit '`, `'apply '`, `'confirm '`, `'sign in'`, `'log in'`, `'sign up'`, `'find open'`).
   - Keep `detect_reactive_form`'s `if not fields or len(submits) != 1: return None` contract intact so ALL tests in `tests/maestro_tests/test_reactive_form.py` remain 100% green without editing `test_reactive_form.py`.
2. In `creation_workflow.py` (`_is_safe_submit`):
   - Expand `_SUBMIT` and `_NEGATIVE` consistently and apply the same `is_external_risk_control` guard plus `label in _SUBMIT or bool(tail_tokens & _SUBMIT) or (bool(label) and (bool(label_tokens & _SUBMIT) or ...))` rule while preserving all `test_creation_runtime.py` contracts.

---

## Fix 3 — Root-Only Menu/FAB Launcher Reopen & Expanded Hub Breadth

**Files**: `LLMDroid-Droidbot/droidbot/maestro/subtree_frontier.py`, `LLMDroid-Droidbot/droidbot/maestro/android_runtime.py`

1. In `subtree_frontier.py`:
   - Set `MAX_SIBLINGS_BY_DEPTH = (10, 4, 2)` and `MAX_SUBTREE_ACTIONS = 20` (keep `MAX_BACKTRACKS = 8`, `MAX_FRONTIER_DEPTH = 3`, `MAX_EXEMPLARS_PER_LIST_FAMILY = 2`).
   - Add `is_menu_launcher_control(action: FrontierAction) -> bool`: returns `True` ONLY when the normalized resource tail (`_control_name((action.resource_id or '').rpartition('/')[2])`) or normalized label (`_control_name(action.label)`) or raw label matches a menu/FAB/overflow/drawer/add/create launcher:
     `\b(?:fab|menu|overflow|more|more options|drawer|actions|add|create)\b` or Chinese `'更多'`, `'更多选项'`, `'菜单'`, `'新建'`, `'添加'`.
2. In `android_runtime.py` (`_route_frontier_result`):
   - Attach `launcher_action=action` ONLY when `frame.depth == 0` AND `is_menu_launcher_control(action)` (alongside existing `action.kind == ActionKind.CLICK`, same activity, and `>= 2` non-external-risk click/toggle options in `child.queue`).
   - Ensure `test_phase6_coverage_breakthrough.py::test_menu_launcher_reopens_once` stays 100% green, while `depth >= 1` preference/picker rows never re-enter via `transit`.

---

## Fix 4 — Generic Clickable Sibling-Overlay Occlusion, Clean Hub Exit, Overlay Guard, & Resilient Live-Frontier Fallback

**Files**: `LLMDroid-Droidbot/droidbot/maestro/android_bridge.py`, `LLMDroid-Droidbot/droidbot/maestro/android_runtime.py`

1. In `android_bridge.py`:
   - Keep `_timeplanner_occluded_views` completely untouched.
   - Add generic `_generic_sibling_occluded_views(views, dimensions)` and union it with existing occlusion inside `_visible_rows(state, live=True)` when `live=True`:
     - Build `views_by_id` and map `temp_id` -> order index in `views`.
     - Group visible views by `parent` (where `type(parent) is int and parent in views_by_id`).
     - Identify an `overlay` view as any view with `visible is True`, `enabled is True`, `clickable is True`, non-empty `children` containing at least one visible descendant, and `_observed_bounds(overlay, dimensions)` covering `>= 50%` of viewport width AND `>= 50%` of viewport height (when `dimensions[0]` / `dimensions[1]` is `int`, else `>= 400` wide and `>= 800` tall).
     - For every earlier sibling `underneath` under the same `parent` (list order `< overlay`'s order) that has descendants, collect every view in `underneath`'s subtree whose observed bounds center `(x, y)` lies strictly inside `[o_left, o_right)` x `[o_top, o_bottom)` and add `id(view)` to `covered`.
     - Note: in `test_android_input_occlusion.py`, `form_content_container` and `filter_scroll` are `clickable=False`, so all existing tests in `test_android_input_occlusion.py` remain 100% green.
2. In `android_runtime.py`:
   - **Clean Hub Exit on Final Frontier Action**: In `_dispatch_frontier_next`, if `MAX_SUBTREE_ACTIONS >= 4` and `min(budget.events_left, MAX_SUBTREE_ACTIONS - session.total_actions) == 1` and `frame.depth >= 1`, do not dispatch another deep action; immediately call `self._plan_frontier_back(budget, page, evidence, frame.depth)` to return to the hub for `window_chain`.
   - **Live-Navigation Overlay Guard**: Add `_has_active_overlay(page) -> bool` returning `True` when `page` has a visible non-occluded search input (`_is_search_input(w) and w.supports(ActionKind.TEXT) and not w.input_occluded`) OR an open editable form (`bool(_form_submit_widget_ids(page))`). In `live_navigation_available` and `_rank_guidance`, suppress `live_navigation_matches(...)` (when `state_id != current_id`) whenever `_has_active_overlay(page)` is `True`.
   - **Resilient Live-Frontier Fallback**: In `_on_event_result`, when `self._live_frontier_action is not None`, if `self.goal_contract` leads to `verdict.status == 'UNKNOWN'` (or in `_on_event_result` after an `UNKNOWN` outcome from `self._live_frontier_action` where `assessment.status == 'UNKNOWN'`), keep the primary `goal_finished` trace verdict honest (`UNKNOWN`), and immediately afterward (before returning) if `self._guidance_budget is not None` and `self._guidance_budget.events_left >= 2` and `self._belongs(device_state)` and `page is not None`: start a `SubtreeFrontierSession` rooted on `(device_state, page)` (having already recorded `live_action.family_action` in `_attempted_follow_ups`) and call `_dispatch_frontier_next` so the remaining window explores live sibling controls instead of aborting early.

---

## Fix 5 — Short-Route & Live-Page Priority on `guidance_retry`

**File**: `LLMDroid-Droidbot/droidbot/maestro/guidance_evidence.py`

1. In `_live_untried_candidate(ranked, existing)`:
   - Allow candidates with `item[1].get('current_page')` where `(item[1].get('anchor_history') == 'untried' or item[1].get('unreached_navigation') or item[1].get('coverage_score', 0) > 0)`, still excluding `dismiss_action`, `scroll_only`, `goal_verified`, `route_failed_cluster`, `anchor_missing_state`, `stale_ephemeral_anchor`, and `external_risk`.
2. In `guidance_shortlist(..., prefer_current_page=False)`:
   - When `prefer_current_page=True` and `observed` is non-empty: populate `short` from `healthy` candidates with `item[1].get('current_page') or item[1].get('route_actions', 0) <= 2` (excluding `creation_slots`, `reserved`, and `external_risk`), even if no candidate in `observed` has `route_actions >= 6`, and set `short_routes` / `short_slots = min(3, limit, len(short_routes))`. Keep existing `prefer_current_page=False` behavior and ALL tests in `test_guidance_evidence.py` & `test_compact_guidance.py` 100% green.
