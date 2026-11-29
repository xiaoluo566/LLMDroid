import sys
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch
from tempfile import TemporaryDirectory

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "LLMDroid-Droidbot" / "droidbot"))

from maestro.android_bridge import bind_event, candidates_from_utg, snapshot_from_device
from maestro.schemas import ActionKind, ActionProposal, GoalSpec, WidgetSnapshot
from maestro.session import create_goal_state


def view(resource, **changes):
    return dict(
        dict(
            resource_id=resource,
            text="",
            visible=True,
            enabled=True,
            bounds=[[0, 0], [50, 50]],
            **{"class": "android.widget.TextView"},
        ),
        **changes,
    )


def page(*views, activity="example.app/.Main", fingerprint="abc", index=4):
    return SimpleNamespace(
        views=views,
        foreground_activity=activity,
        state_str=fingerprint,
        get_id=lambda: index,
    )


class Cluster:
    def __init__(self, identifier, entries, untested=True):
        self.identifier = identifier
        self.entries = entries
        self.untested = untested
        self.ignore_importance = []

    def get_id(self):
        return self.identifier

    def has_untested_function(self):
        return self.untested

    def write_overview_top5_tojson(self, output, ignore_importance=False):
        self.ignore_importance.append(ignore_importance)
        output[f"State{self.identifier}"] = {
            "FunctionList": list(self.entries) if self.untested or ignore_importance else []
        }

    def get_target_state(self, function):
        return self.entries[function]

    def get_function_target_widget(self, function):
        return next((view.get('widget') for view in self.entries[function].views
                     if view.get('widget') is not None), None)


class AndroidBridgeTests(unittest.TestCase):
    def test_native_checkability_is_boolean_evidence_not_a_truthy_string(self):
        snapshot = snapshot_from_device('run', 0, page(
            view('example.app:id/condition', checkable=True),
            view('example.app:id/other', clickable=True, checkable='true')))
        self.assertTrue(snapshot.widgets[0].checkable)
        self.assertFalse(snapshot.widgets[1].checkable)
        for invalid in ('true', 1, None):
            with self.assertRaises(ValueError):
                WidgetSnapshot('test', 'button', checkable=invalid)

    def test_native_selected_checked_are_explicit_boolean_evidence(self):
        snapshot = snapshot_from_device('run', 0, page(
            view('example.app:id/log', clickable=True, selected=True, checked=False),
            view('example.app:id/filter', checkable=True, selected='false', checked=True)))
        self.assertTrue(snapshot.widgets[0].selected)
        self.assertFalse(snapshot.widgets[0].checked)
        self.assertFalse(snapshot.widgets[1].selected)
        self.assertTrue(snapshot.widgets[1].checked)
        for invalid in ('false', 1, None):
            with self.assertRaises(ValueError):
                WidgetSnapshot('test', 'button', selected=invalid)

    def test_candidate_anchor_uses_original_widget_identity_not_page_order(self):
        target, other = object(), object()
        raw = page(view('example.app:id/search', clickable=True, widget=other),
                   view('example.app:id/log', clickable=True, widget=target))
        cluster = Cluster(1, {"navigate to 'Log'": raw})
        cluster.get_function_target_widget = lambda function: target
        (candidate,) = candidates_from_utg('run', SimpleNamespace(clusters=(cluster,)), 'example.app')
        self.assertEqual(candidate.widgets[1].widget_id, candidate.target_widget_id)
        cluster.get_function_target_widget = lambda function: object()
        self.assertEqual((), candidates_from_utg('run', SimpleNamespace(clusters=(cluster,)), 'example.app'))
        cluster.get_function_target_widget = lambda function: None
        self.assertEqual((), candidates_from_utg('run', SimpleNamespace(clusters=(cluster,)), 'example.app'))

    def test_logical_screenshot_size_overrides_stale_physical_dimensions(self):
        from PIL import Image
        with TemporaryDirectory() as folder:
            screenshot = Path(folder) / 'screen.png'
            Image.new('RGB', (100, 220)).save(screenshot)
            bottom = page(view('example.app:id/bottom', clickable=True,
                               bounds=[[0, 150], [50, 200]]))
            bottom.width, bottom.height, bottom.screenshot_path = 100, 100, str(screenshot)
            snapshot = snapshot_from_device('run', 0, bottom)
            self.assertEqual(snapshot.widgets[0].widget_type, 'button')

    def test_native_state_cluster_overview_produces_a_candidate(self):
        sys.path.insert(0, str(Path(__file__).resolve().parents[2] / 'LLMDroid-Droidbot'))
        try:
            from droidbot.desc.state_cluster import StateCluster
        except ImportError as error:
            self.skipTest(f'DroidBot dependency unavailable: {error.name}')
        finally:
            sys.path.pop(0)
        root = Mock()
        native_widget = Mock()
        root.find_widget_by_id.return_value = native_widget
        root.views = [view('example.app:id/save', clickable=True, text='Save', widget=native_widget)]
        root.state_str = 'observed-page'
        root.foreground_activity = 'example.app/.Main'
        root.width = root.height = 100
        root.get_id.return_value = 4
        root.get_possible_input.return_value = [SimpleNamespace(
            view=root.views[0], get_action_type=lambda: SimpleNamespace(name='CLICK'),
            get_views=lambda: [root.views[0]], get_visit_count=lambda: 0, set_listener=Mock())]
        root.find_events_by_widget.return_value = []
        root.get_all_widgets.return_value = []
        cluster = StateCluster(root, 2)
        cluster.update_from_overview({'Overview': 'Entry editor', 'Function List': {'Save entry': 1}})
        (candidate,) = candidates_from_utg('run', SimpleNamespace(clusters=(cluster,)), 'example.app')
        self.assertEqual(candidate.function, 'Save entry')
        self.assertEqual(candidate.state_id, '4')
        self.assertEqual(candidate.target_widget_id, candidate.widgets[0].widget_id)
        self.assertIs(cluster.get_function_target_widget('Save entry'), native_widget)
        self.assertIsNone(cluster.get_function_target_widget('Unknown'))
        cluster.update_tested_function('Not mapped')
        self.assertIsNone(cluster.get_function_target_widget('Not mapped'))

    def test_cached_accessibility_snapshot_keeps_original_function_binding_after_later_captures(self):
        sys.path.insert(0, str(Path(__file__).resolve().parents[2] / 'LLMDroid-Droidbot'))
        try:
            from droidbot.adapter.droidbot_app import DroidBotAppConn
            from droidbot.desc.device_state import DeviceState
            from droidbot.desc.state_cluster import StateCluster
        except ImportError as error:
            self.skipTest(f'DroidBot dependency unavailable: {error.name}')
        finally:
            sys.path.pop(0)
        device = SimpleNamespace(humanoid=None, get_width=lambda **_: 1080,
                                 get_height=lambda **_: 2280, get_random_port=lambda: 30000,
                                 enable_accessibility_hard=False, ignore_ad=False)
        adapter = DroidBotAppConn(device)
        raw = [view('example.app:id/root', temp_id=0, children=[1], parent=-1),
               view('example.app:id/misc', text='Misc', temp_id=1, children=[], parent=0,
                    clickable=True, bounds=[[850, 2142], [1070, 2280]])]
        adapter.last_acc_event = {'view_list': raw}

        def capture():
            return DeviceState(device, adapter.get_views(), 'example.app/.Main', [], [])

        source = capture()
        source.set_id(4)
        cluster = StateCluster(source, 2)
        function = "navigate to 'Misc'"
        cluster.update_from_overview({'Overview': 'Main page', 'Function List': {function: 1}})
        original = cluster.get_function_target_widget(function)
        utg = SimpleNamespace(clusters=(cluster,))
        first = candidates_from_utg('run', utg, 'example.app', clusters=(cluster,))
        self.assertEqual(len(first), 1)
        latest = capture()
        capture()
        later = candidates_from_utg('run', utg, 'example.app', clusters=(cluster,))
        self.assertEqual(later, first)
        self.assertIs(source.views[1]['widget'], original)
        self.assertIsNot(latest.views[1]['widget'], original)
        self.assertNotIn('widget', raw[1])

    def test_reanalysis_function_resolves_unique_original_widget_in_recorded_state(self):
        sys.path.insert(0, str(Path(__file__).resolve().parents[2] / 'LLMDroid-Droidbot'))
        try:
            from droidbot.desc.state_cluster import StateCluster
            from droidbot.desc.widget import Widget
        except ImportError as error:
            self.skipTest(f'DroidBot dependency unavailable: {error.name}')
        finally:
            sys.path.pop(0)
        raw = view('example.app:id/tutorial', clickable=True, text='Tutorials', temp_id=17)
        original = Widget(raw)
        root, actual = Mock(), Mock()
        actual.views = [raw]
        actual.state_str = 'actual-page'
        actual.foreground_activity = 'example.app/.Main'
        actual.width = actual.height = 100
        actual.get_id.return_value = 7
        actual.get_all_widgets.return_value = [original]
        actual.find_events_by_widget.return_value = []
        actual.get_possible_input.return_value = [SimpleNamespace(
            view=raw, get_action_type=lambda: SimpleNamespace(name='CLICK'),
            get_views=lambda: [raw])]
        root.get_all_widgets.return_value = []
        cluster = StateCluster(root, 2)
        cluster.update_from_reanalysis(
            {'17': 'open tutorials'}, {original.to_html(id=0): [17]},
            {17: {'widget': original, 'state': actual}},
        )
        self.assertIs(cluster.get_target_state('open tutorials'), actual)
        self.assertEqual(original.get_function(), 'open tutorials')
        self.assertIs(cluster.get_function_target_widget('open tutorials'), original)
        (candidate,) = candidates_from_utg('run', SimpleNamespace(clusters=(cluster,)), 'example.app')
        self.assertEqual(candidate.state_id, '7')
        self.assertEqual(candidate.target_widget_id, candidate.widgets[0].widget_id)

        duplicate = Widget(view('example.app:id/other', clickable=True,
                                text='Other', temp_id=18))
        duplicate.set_function('open tutorials')
        actual.get_all_widgets.return_value = [original, duplicate]
        self.assertIsNone(cluster.get_function_target_widget('open tutorials'))
        self.assertEqual((), candidates_from_utg('run', SimpleNamespace(clusters=(cluster,)), 'example.app'))
        actual.get_all_widgets.return_value = [duplicate]
        duplicate.set_function('different function')
        self.assertIsNone(cluster.get_function_target_widget('open tutorials'))

    def setUp(self):
        self.field = view("example.app:id/value", editable=True, text="original", widget=object())
        self.button = view("example.app:id/save", clickable=True, text="Save", widget=object())
        self.page = page(self.field, self.button, view(None, text="Confirmation"))
        self.snapshot = snapshot_from_device("run", 3, self.page)
        self.state = create_goal_state("run", GoalSpec("g", "test", ("click:save",)), 3)

    def action(self, kind, resource, **kwargs):
        widget = next(w for w in self.snapshot.widgets if w.resource_id == resource)
        return ActionProposal("action", kind, widget.widget_id, 3, **kwargs)

    def test_snapshot_distinguishes_controls_and_keeps_evidence_text(self):
        self.assertEqual("abc", self.snapshot.state_id)
        self.assertEqual(3, self.snapshot.state_version)
        self.assertEqual(["input", "button", "label"], [w.widget_type for w in self.snapshot.widgets])
        self.assertEqual("Confirmation", self.snapshot.widgets[2].text)

    def test_ids_are_stable_across_reordering_and_input_values(self):
        fresh = page(self.button, dict(self.field, text="updated"), index=-1)
        other = snapshot_from_device("run", 4, fresh)
        self.assertEqual(
            {w.resource_id: w.widget_id for w in self.snapshot.widgets if w.resource_id},
            {w.resource_id: w.widget_id for w in other.widgets},
        )

    def test_input_text_does_not_mistake_accessibility_hint_for_entered_text(self):
        native = view("android:id/search_src_text", editable=True, content_description="Search")
        (widget,) = snapshot_from_device("run", 3, page(native)).widgets
        self.assertEqual("input", widget.widget_type)
        self.assertEqual("", widget.text)

    def test_repeated_resources_with_distinct_text_get_stable_actionable_ids(self):
        row1 = dict(self.button, text="One")
        row2 = dict(self.button, text="Two")
        before = snapshot_from_device("run", 0, page(row1, row2))
        after = snapshot_from_device("run", 0, page(row2, row1))
        self.assertTrue(all(w.widget_type == "button" for w in before.widgets))
        self.assertEqual({w.text: w.widget_id for w in before.widgets},
                         {w.text: w.widget_id for w in after.widgets})

    def test_clickable_containers_inherit_only_their_own_descendant_text(self):
        title = 'example.app:id/title'
        layout = {'class': 'android.widget.LinearLayout'}
        devices = view(title, clickable=True, temp_id=1, children=[2, 4], parent=0, **layout)
        network = view(title, clickable=True, temp_id=6, children=[7], parent=0,
                       bounds=[[55, 0], [105, 50]], **layout)
        help_button = view('example.app:id/help', clickable=True, temp_id=4, children=[5], parent=1)
        save = dict(self.button, temp_id=8, children=[9], parent=0)
        raw = page(
            view(None, temp_id=0, children=[1, 6, 8], parent=-1, **layout),
            devices,
            view(None, temp_id=2, children=[3], parent=1, **layout),
            view(None, text='Devices', temp_id=3, children=[], parent=2),
            help_button,
            view(None, text='Help', temp_id=5, children=[], parent=4),
            network,
            view(None, text='Network', temp_id=7, children=[], parent=6),
            save,
            view(None, text='Changes', temp_id=9, children=[], parent=8),
        )
        snapshot = snapshot_from_device('run', 3, raw)
        legacy_save = next(w for w in self.snapshot.widgets if w.resource_id == save['resource_id'])
        current_save = next(w for w in snapshot.widgets if w.resource_id == save['resource_id'])
        self.assertEqual(legacy_save, current_save)

        tabs = {w.text: w for w in snapshot.widgets if w.resource_id == title}
        self.assertEqual({'Devices', 'Network'}, set(tabs))
        self.assertNotEqual(tabs['Devices'].widget_id, tabs['Network'].widget_id)
        targets = ((tabs['Devices'], devices), (tabs['Network'], network), (current_save, save))
        with patch('maestro.android_bridge._event_classes', return_value=(SimpleNamespace, SimpleNamespace)):
            for widget, expected in targets:
                self.assertRegex(widget.widget_id, r'^w[0-9a-f]+$')
                self.assertEqual(('button', (ActionKind.CLICK,)), (widget.widget_type, widget.allowed_actions))
                click = ActionProposal('action', ActionKind.CLICK, widget.widget_id, 3)
                native = bind_event(click, raw, snapshot, self.state.with_pending_action(click))
                self.assertIs(native.view, expected)

    def test_repeated_row_controls_require_unique_ancestor_context(self):
        resource = 'example.app:id/toggle'
        ambiguous_resource = 'example.app:id/row_action'
        rows, switches = [], []
        for row_id, label in enumerate(('Featured articles', 'Popular readings', 'Other', 'Other'), 1):
            toggle_id = 2 * row_id
            parent_id = toggle_id - 1
            bounds = [[0, 50 * row_id], [50, 50 * (row_id + 1)]]
            if row_id <= 2:
                control = view(resource, temp_id=toggle_id, children=[], parent=parent_id,
                               checkable=True, bounds=bounds, **{'class': 'android.widget.Switch'})
                switches.append(control)
            else:
                control = view(ambiguous_resource, temp_id=toggle_id, children=[], parent=parent_id,
                               clickable=True, bounds=bounds, **{'class': 'android.widget.ImageButton'})
            rows.extend((view('example.app:id/row', temp_id=parent_id, children=[toggle_id], parent=0,
                              content_description=label, bounds=bounds, **{'class': 'android.view.ViewGroup'}),
                         control))
        raw = page(view(None, temp_id=0, children=[1, 3, 5, 7], parent=-1), *rows)
        snapshot = snapshot_from_device('run', 3, raw)
        ambiguous = [w for w in snapshot.widgets if w.resource_id == ambiguous_resource]
        self.assertEqual(2, len(ambiguous))
        for index, widget in enumerate(ambiguous, 1):
            self.assertEqual(('label', ()), (widget.widget_type, widget.allowed_actions))
            self.assertTrue(widget.widget_id.endswith(f'-{index}'))

        featured, popular = [w for w in snapshot.widgets if w.resource_id == resource]
        self.assertNotEqual(featured.widget_id, popular.widget_id)
        with patch('maestro.android_bridge._event_classes', return_value=(SimpleNamespace, SimpleNamespace)):
            for widget, expected in zip((featured, popular), switches):
                self.assertRegex(widget.widget_id, r'^w[0-9a-f]+$')
                self.assertEqual(('button', (ActionKind.CLICK,)), (widget.widget_type, widget.allowed_actions))
                click = ActionProposal('action', ActionKind.CLICK, widget.widget_id, 3)
                native = bind_event(click, raw, snapshot, self.state.with_pending_action(click))
                self.assertIs(native.view, expected)

    def test_foreign_and_system_navigation_views_are_not_candidates(self):
        only_foreign = (
            view("another.app:id/value", editable=True),
            view("android:id/navigationBarBackground", clickable=True),
            view(None, text="keyboard", package="another.app", clickable=True),
        )
        self.assertFalse(snapshot_from_device("run", 3, page(*only_foreign)).widgets)

    def test_target_with_off_screen_center_is_read_only(self):
        raw = page(dict(self.button, bounds=[[80, 80], [140, 140]]))
        raw.width = 100
        raw.height = 100
        (widget,) = snapshot_from_device("run", 3, raw).widgets
        self.assertEqual("label", widget.widget_type)

    def test_ambiguous_targets_and_passwords_are_not_actionable(self):
        snapshot = snapshot_from_device("run", 0, page(
            self.button,
            dict(self.button, bounds=[[25, 25], [75, 75]]),
            view("example.app:id/password", editable=True, password=True, text="secret"),
            view("example.app:id/disabled", clickable=True, enabled=False, text="Disabled"),
            view("example.app:id/hidden", clickable=True, visible=False, text="Hidden"),
            view("example.app:id/empty", clickable=True, bounds=[[0, 0], [0, 0]]),
        ))
        self.assertTrue(snapshot.widgets)
        self.assertTrue(all(w.widget_type == "label" for w in snapshot.widgets))
        self.assertNotIn("secret", repr(snapshot))
        self.assertNotIn("Hidden", repr(snapshot))

    def test_native_click_uses_current_view_and_confirmed_text_resolves(self):
        with patch("maestro.android_bridge._event_classes", return_value=(SimpleNamespace, SimpleNamespace)):
            click = self.action(ActionKind.CLICK, self.button["resource_id"])
            shifted = page(self.field, dict(self.button, bounds=[[5, 5], [55, 55]]), view(None, text="Confirmation"))
            native = bind_event(click, shifted, self.snapshot, self.state.with_pending_action(click))
            self.assertEqual([[5, 5], [55, 55]], native.view["bounds"])
            text = self.action(ActionKind.TEXT, self.field["resource_id"], value_ref="value")
            pending = self.state.with_variable("value", "typed").with_pending_action(text)
            self.assertEqual("typed", bind_event(text, self.page, self.snapshot, pending).text)

    def test_refuses_stale_action_changed_observation_and_wrong_run(self):
        click = self.action(ActionKind.CLICK, self.button["resource_id"])
        pending = self.state.with_pending_action(click)
        changed = page(self.field, self.button, fingerprint="changed")
        for raw, snap, state in (
            (changed, self.snapshot, pending),
            (self.page, snapshot_from_device("other", 3, self.page), pending),
            (self.page, snapshot_from_device("run", 4, self.page), pending),
            (self.page, self.snapshot, self.state),
            (page(self.field, dict(self.button, enabled=False), view(None, text="Confirmation")),
             self.snapshot, pending),
        ):
            with self.subTest(raw=raw.state_str, snapshot=snap), self.assertRaises(ValueError):
                bind_event(click, raw, snap, state)

    def test_refuses_text_into_non_editable_and_click_on_label(self):
        for kind, resource, values in (
            (ActionKind.TEXT, self.button["resource_id"], {"value": "typed"}),
            (ActionKind.CLICK, None, {}),
        ):
            action = self.action(kind, resource, **values)
            with self.assertRaises(ValueError):
                bind_event(action, self.page, self.snapshot, self.state.with_pending_action(action))

    def test_candidates_only_use_registered_in_app_actionable_states(self):
        cluster = Cluster(7, {
            "Save": self.page,
            "Missing": None,
            "Unregistered": page(self.button, index=-1),
            "Other app": page(self.button, activity="example.app.other/.Main"),
            "Only evidence": page(view(None, text="label")),
        })
        utg = SimpleNamespace(clusters=[cluster])
        (candidate,) = candidates_from_utg("run", utg, "example.app")
        self.assertEqual(("4", "7", "Save"), (
            candidate.state_id, candidate.target_cluster_id, candidate.function))
        self.assertEqual("states/state_4.json", candidate.observation_ref)
        self.assertEqual(self.snapshot.widgets, candidate.widgets)

    def test_candidates_follow_provided_cluster_order_and_tested_fallback(self):
        ignored = Cluster(2, {"ignored": self.page})
        ranked = Cluster(6, {"tested": self.page}, untested=False)
        (candidate,) = candidates_from_utg("run", SimpleNamespace(clusters=[ignored]), "example.app", (ranked,))
        self.assertEqual("tested", candidate.function)
        self.assertEqual([True], ranked.ignore_importance)
        self.assertEqual([], ignored.ignore_importance)

    def test_pool_matches_guidance_order_and_keeps_unbound_candidates_for_diagnosis(self):
        from maestro.android_bridge import read_candidate_pool

        scroll, press, ambiguous = object(), object(), object()
        state = page(
            view('example.app:id/tabs', scrollable=True, widget=scroll),
            view('example.app:id/item', long_clickable=True, widget=press),
            view('example.app:id/ambiguous', clickable=True, widget=ambiguous),
            view('example.app:id/ambiguous', clickable=True, widget=object()),
        )
        entries = {'Swipe tabs': scroll, 'Hold item': press, 'Duplicate control': ambiguous}
        cluster = Cluster(8, {name: state for name in entries})
        cluster.get_function_target_widget = entries.get
        later = Cluster(3, {'Save': self.page})
        later.get_function_target_widget = lambda _: self.button['widget']
        self.button['widget'] = object()
        tested = Cluster(1, {'Already attempted': self.page}, untested=False)
        utg = SimpleNamespace(clusters=[tested, later, cluster])

        pool = read_candidate_pool('run', utg, 'example.app', (cluster, tested, later))
        self.assertEqual(
            tuple((str(cluster_id), name) for cluster_id, name in
                  [(8, 'Swipe tabs'), (8, 'Hold item'), (8, 'Duplicate control'), (3, 'Save')]),
            tuple((item.cluster_id, item.function) for item in pool.functions),
        )
        self.assertEqual(['Swipe tabs', 'Hold item', 'Save'], [item.function for item in pool.candidates])
        self.assertEqual([('Duplicate control', 'unbound_target')],
                         [(item.function, item.reason) for item in pool.rejected])
        self.assertEqual([], tested.ignore_importance)

    def test_binding_failure_does_not_substitute_already_attempted_candidates(self):
        unbound = Cluster(1, {'Missing anchor': self.page})
        unbound.get_function_target_widget = lambda _: None
        tested = Cluster(2, {'Tested save': self.page}, untested=False)
        self.button['widget'] = object()
        tested.get_function_target_widget = lambda _: self.button['widget']
        utg = SimpleNamespace(clusters=[unbound, tested])
        self.assertEqual((), candidates_from_utg('run', utg, 'example.app'))
        self.assertEqual([], tested.ignore_importance)

    def test_repeated_ranked_clusters_follow_original_deduplicated_overview(self):
        from maestro.android_bridge import read_candidate_pool

        first = Cluster(5, {'Save': self.page})
        second = Cluster(2, {'Find entry': self.page})
        third = Cluster(7, {'Open settings': self.page})
        ranked = (first, second, first, third, second)
        pool = read_candidate_pool('run', SimpleNamespace(clusters=ranked), 'example.app')
        self.assertEqual(['Save', 'Find entry', 'Open settings'], [item.function for item in pool.functions])
        self.assertEqual(['c5-f1', 'c2-f1', 'c7-f1'], [item.candidate_id for item in pool.candidates])

    def test_original_and_maestro_read_the_same_ranked_functions_and_cutoffs(self):
        from maestro.android_bridge import read_candidate_pool
        cluster_type = self.native_cluster_type()
        root = Mock()
        root.get_possible_input.return_value = []
        root.find_widget_by_id.return_value = Mock()
        root.get_all_widgets.return_value = []
        root.views = []
        root.get_id.return_value = 8
        root.foreground_activity = 'example.app/.Main'
        names = [f'Function {index}' for index in range(7)]
        clusters = []
        for cluster_id in range(11):
            cluster = cluster_type(root, cluster_id)
            cluster.update_from_overview({'Overview': 'Main page', 'Function List': dict.fromkeys(names, 1)})
            clusters.append(cluster)
        original = {}
        for cluster in clusters[:10]:
            if cluster.has_untested_function():
                cluster.write_overview_top5_tojson(original)
        pool = read_candidate_pool('run', SimpleNamespace(clusters=tuple(clusters)), 'example.app')
        self.assertEqual(
            [(key.removeprefix('State'), name) for key, entry in original.items()
             for name in entry['FunctionList']],
            [(item.cluster_id, item.function) for item in pool.functions],
        )
        self.assertEqual(50, len(pool.functions))
        self.assertEqual(50, len(pool.rejected))

    def native_cluster_type(self):
        sys.path.insert(0, str(Path(__file__).resolve().parents[2] / 'LLMDroid-Droidbot'))
        try:
            from droidbot.desc.state_cluster import StateCluster
            return StateCluster
        except ImportError as error:
            self.skipTest(f'DroidBot dependency unavailable: {error.name}')
        finally:
            sys.path.pop(0)


def test_all_cluster_pool_unmasks_business_functions_after_shared_navigation():
    from maestro.android_bridge import read_candidate_pool
    from maestro.guidance_pool import guidance_overview

    clusters = []
    for i in range(1, 13):
        names = [f"navigate to tab {n}" for n in range(5)] + [f"business {i}-{n}" for n in range(3)]
        widgets = [object() for _ in names]
        raw = page(*(view(f"example.app:id/{'tab' + str(n) if n < 5 else 'business' + str(i) + '_' + str(n)}",
                          clickable=True, widget=widgets[n]) for n in range(8)), index=i)
        cluster = Cluster(i, dict.fromkeys(names, raw))
        cluster.get_function_target_widget = dict(zip(names, widgets)).get
        cluster.to_json = lambda reanalysis=False, names=names: {'Function List': dict.fromkeys(names, 1)}
        cluster.write_overview_top5_tojson = lambda out, ignore_importance=False, i=i, names=names: out.update(
            {f'State{i}': {'FunctionList': names[:5]}})
        clusters.append(cluster)
    utg = SimpleNamespace(clusters=clusters)
    overview = guidance_overview(clusters[:10])
    assert len(overview) == 10 and all(len(x['FunctionList']) == 5 for x in overview.values())
    baseline = read_candidate_pool('run', utg, 'example.app')
    assert len(baseline.functions) == 50
    assert all(int(c.target_cluster_id) <= 10 and not c.function.startswith('business') for c in baseline.candidates)
    pool = read_candidate_pool('run', utg, 'example.app', include_all_clusters=True, per_cluster_limit=5)
    keys = [(c.target_cluster_id, c.function) for c in pool.candidates]
    assert len(keys) == len(set(keys))
    for i in (1, 11, 12):
        assert all((str(i), f'business {i}-{n}') in keys for n in range(3))


def test_all_cluster_pool_defaults_to_ten_and_recovers_zero_importance_functions():
    from maestro.android_bridge import read_candidate_pool

    scores = {'create category': 0, 'get started': 1, 'save category': 0}
    scores.update({f'open section {i}': i for i in range(2, 7)})
    scores.update({f'previously clicked {i}': 0 for i in range(3)})
    ranked = sorted(scores, key=scores.get, reverse=True)
    widget_by_name = {name: object() for name in scores}
    raw = page(*(view(f'example.app:id/control_{i}', clickable=True, widget=target)
                 for i, target in enumerate(widget_by_name.values())))
    cluster = Cluster(1, dict.fromkeys(scores, raw))
    cluster.get_function_target_widget = widget_by_name.get
    cluster.to_json = lambda reanalysis=False: {'Function List': scores}

    def write_top_five(out, ignore_importance=False):
        names = [name for name in ranked if ignore_importance or scores[name] > 0]
        out['State1'] = {'FunctionList': names[:5]}

    cluster.write_overview_top5_tojson = write_top_five
    utg = SimpleNamespace(clusters=(cluster,))
    legacy = read_candidate_pool('run', utg, 'example.app', include_all_clusters=False)
    assert [candidate.function for candidate in legacy.candidates] == ranked[:5]
    assert all(scores[entry.function] > 0 for entry in legacy.functions)

    expanded = read_candidate_pool('run', utg, 'example.app', include_all_clusters=True)
    assert [candidate.function for candidate in expanded.candidates] == ranked[:10]
    assert [entry.function for entry in expanded.functions] == ranked[:10]
    assert {'create category', 'save category'} <= {entry.function for entry in expanded.functions}
