import sys
import unittest
from dataclasses import replace
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / 'LLMDroid-Droidbot' / 'droidbot'))

from maestro import goal_selection
from maestro.decision_backend import FakeDecisionBackend
from maestro.goal_selection import GoalCandidate, ModelGoalSelector
from maestro.schemas import ActionKind, Budget, WidgetSnapshot


def candidate(candidate_id, function, state='state1', widget=None, *, run='run'):
    target = widget or WidgetSnapshot('misc', 'button', 'Misc', 'app:id/misc')
    return GoalCandidate(run, candidate_id, state, function, f'states/{state}.json',
                         f'cluster-{candidate_id}', (target,), target.widget_id)


class GoalCandidateDedupTests(unittest.TestCase):
    def test_native_stem_unifies_abbreviations_and_shares_verified_identity(self):
        from maestro.guidance_evidence import verification_key

        for stem, labels in (('misc', ('Misc', 'Miscellaneous')),
                             ('stat', ('Stat', 'Stats', 'Statistics'))):
            with self.subTest(stem=stem):
                first = replace(candidate('c1', f"navigate to '{labels[0]}'"),
                                navigation_identity=('app/.Main', f'app:id/{stem}_button', ('native',)))
                for number, label in enumerate(labels[1:], 2):
                    alias = replace(first, candidate_id=f'c{number}', function=f"navigate to '{label}'")
                    self.assertEqual(((first,), ((alias, first),)),
                                     goal_selection.deduplicate_candidates((first, alias)))
                    self.assertEqual(verification_key(first), verification_key(alias))

    def test_native_stem_unifies_bilingual_parenthetical_navigation(self):
        from maestro.guidance_evidence import verification_key

        first = replace(candidate('c1', "navigate to 'Log'"),
                        navigation_identity=('app/.Main', 'app:id/log_button', ('native',)))
        for number, label in enumerate(("'Log' (记录)", "'记录' (Log)", 'Log（记录）',
                                         '记录（Log）'), 2):
            with self.subTest(label=label):
                alias = replace(first, candidate_id=f'c{number}', function=f'navigate to {label}')
                self.assertEqual(((first,), ((alias, first),)),
                                 goal_selection.deduplicate_candidates((first, alias)))
                self.assertEqual(verification_key(first), verification_key(alias))

    def test_stem_normalization_does_not_erase_route_or_business_semantics(self):
        first = replace(candidate('c1', "navigate to 'Log'"),
                        navigation_identity=('app/.Main', 'app:id/log_button', ('native',)))
        for number, label in enumerate(("'Log' via filters", "'Log' then save", "'Log via bottom bar'",
                                         "'Schedule' (日程)", "'Log' (记录) then save",
                                         "'Log' (记录) via filters", "'Log' (Schedule) extra",
                                         "'Log' (via filters)", "'Log' (then save)", "'Log' (Schedule)",
                                         "'Log'（经由筛选）", "'Log'（然后保存）"), 2):
            with self.subTest(label=label):
                other = replace(first, candidate_id=f'c{number}', function=f'navigate to {label}')
                self.assertEqual(((first, other), ()), goal_selection.deduplicate_candidates((first, other)))

        no_native = replace(first, navigation_identity=None)
        alias = replace(no_native, candidate_id='c99', function="navigate to 'Log' (记录)")
        self.assertEqual(((no_native, alias), ()), goal_selection.deduplicate_candidates((no_native, alias)))

    def test_stem_prefix_requires_three_letters_and_one_alpha_word(self):
        for resource, label in (('lo_button', 'Log'), ('log_2_button', 'Log_2other'),
                                ('log_button', 'Log entries')):
            with self.subTest(resource=resource, label=label):
                first = replace(candidate('c1', f"navigate to '{resource.removesuffix('_button')}'"),
                                navigation_identity=('app/.Main', f'app:id/{resource}', ('native',)))
                alias = replace(first, candidate_id='c2', function=f"navigate to '{label}'")
                self.assertEqual(((first, alias), ()), goal_selection.deduplicate_candidates((first, alias)))

    def test_all_supported_native_suffixes_and_bilingual_full_names(self):
        for suffix in ('button', 'btn', 'tab', 'nav', 'item', 'icon', 'view'):
            with self.subTest(suffix=suffix):
                first = replace(candidate('c1', "navigate to 'Stat'"),
                                navigation_identity=('app/.Main', f'app:id/stat_{suffix}', ('native',)))
                alias = replace(first, candidate_id='c2', function="navigate to '统计' (Statistics)")
                self.assertEqual(((first,), ((alias, first),)),
                                 goal_selection.deduplicate_candidates((first, alias)))

    def test_trusted_navigation_alias_location_suffix_does_not_change_action(self):
        from maestro.guidance_evidence import verification_key

        first = replace(candidate('c1', "navigate to 'Schedule'"),
                        navigation_identity=('app/.Main', 'app:id/schedule', ('native',)))
        for suffix in ('via bottom bar', 'via the bottom bar', 'via bottom navigation bar',
                       'via the bottom nav bar', 'via nav bar', 'via the nav bar'):
            with self.subTest(suffix=suffix):
                alias = replace(first, candidate_id='c2', function=f"navigate to 'Schedule' {suffix}")
                self.assertEqual(((first,), ((alias, first),)),
                                 goal_selection.deduplicate_candidates((first, alias)))
                self.assertEqual(verification_key(first), verification_key(alias))

    def test_navigation_location_suffix_keeps_other_destinations_and_route_semantics(self):
        first = replace(candidate('c1', "navigate to 'Schedule'"),
                        navigation_identity=('app/.Main', 'app:id/schedule', ('native',)))
        for label in ("navigate to 'Schedule' via filters", "navigate to 'Log' via bottom bar",
                      "navigate to 'Schedule via bottom bar'", "navigate to 'Schedule' via bottom bar then save"):
            with self.subTest(label=label):
                other = replace(first, candidate_id='c2', function=label)
                self.assertEqual(((first, other), ()),
                                 goal_selection.deduplicate_candidates((first, other)))
        same_name_other_control = replace(first, candidate_id='c2',
            function="navigate to 'Schedule' via bottom bar",
            navigation_identity=('app/.Main', 'app:id/other_schedule', ('different',)))
        self.assertEqual(((first, same_name_other_control), ()),
                         goal_selection.deduplicate_candidates((first, same_name_other_control)))

    def test_trusted_navigation_aliases_share_the_real_action(self):
        first = replace(candidate('c1', 'navigate to schedule'),
                        navigation_identity=('app/.Main', 'app:id/schedule', ('native', 'Button', '', None)))
        labels = ("navigate to 'Schedule' tab", 'navigate to Schedule tab', "navigate to 'Schedule'",
                  'navigate to Schedule bottom tab', "navigate to 'Schedule' bottom navigation tab")
        aliases = tuple(replace(first, candidate_id=f'alias{i}', state_id=f'state{i}', function=label)
                        for i, label in enumerate(labels, 2))
        kept, duplicates = goal_selection.deduplicate_candidates((first, *aliases))
        self.assertEqual((first,), kept)
        self.assertEqual(tuple((alias, first) for alias in aliases), duplicates)

    def test_navigation_aliases_require_native_identity_and_matching_destination(self):
        first = candidate('c1', 'navigate to schedule')
        alias = replace(first, candidate_id='c2', function="navigate to 'Schedule' tab")
        self.assertEqual(((first, alias), ()), goal_selection.deduplicate_candidates((first, alias)))
        trusted = replace(first, navigation_identity=('app/.Main', 'app:id/schedule', ('native',)))
        for variant in (replace(alias, navigation_identity=('app/.Other', 'app:id/schedule', ('native',))),
                        replace(trusted, candidate_id='c2', function='navigate to Log'),
                        replace(trusted, candidate_id='c2', function='swipe left to schedule')):
            self.assertEqual(((trusted, variant), ()),
                             goal_selection.deduplicate_candidates((trusted, variant)))

    def test_binding_dedup_keeps_first_rank_and_reports_each_removed_source(self):
        first = candidate('c1', 'Edit entry')
        unrelated = candidate('c2', 'Open settings')
        alias = candidate('c3', '  Edit   entry  ')
        kept, duplicates = goal_selection.deduplicate_candidates(iter((first, unrelated, alias, first)))
        self.assertEqual((first, unrelated), kept)
        self.assertEqual(((alias, first), (first, first)), duplicates)

    def test_same_tab_navigation_can_deduplicate_across_states(self):
        first = candidate('c1', "navigate to 'Misc'")
        alias = candidate('c2', "Navigate to 'Misc'", state='state6')
        alias = replace(alias, widgets=(replace(alias.widgets[0], selected=True),))
        different_destination = candidate('c3', "navigate to 'Log'", state='state6')
        kept, duplicates = goal_selection.deduplicate_candidates((first, alias, different_destination))
        self.assertEqual((first, different_destination), kept)
        self.assertEqual(((alias, first),), duplicates)

    def test_distinct_business_states_targets_capabilities_and_runs_are_preserved(self):
        first = candidate('c1', 'Edit entry')
        other_state = candidate('c2', 'Edit entry', state='state6')
        anchor = first.widgets[0]
        other_target = candidate('c3', 'Edit entry', widget=replace(anchor, widget_id='duplicate-resource'))
        long_press = candidate('c4', 'Edit entry', widget=replace(
            anchor, supported_actions=(ActionKind.CLICK, ActionKind.LONG_PRESS)))
        other_run = candidate('c5', 'Edit entry', run='other')
        candidates = (first, other_state, other_target, long_press, other_run)
        self.assertEqual((candidates, ()), goal_selection.deduplicate_candidates(candidates))

    def test_business_target_can_contain_case_sensitive_literal_values(self):
        first = candidate('c1', 'Enter code AbC')
        second = candidate('c2', 'Enter code abc')
        self.assertEqual(((first, second), ()), goal_selection.deduplicate_candidates((first, second)))

    def test_conflicting_candidate_id_reaches_selector_validation_without_model_call(self):
        first = candidate('c1', 'Edit entry')
        alias = candidate('c2', 'Edit entry')
        conflict = replace(alias, target_cluster_id='another-source')
        kept, duplicates = goal_selection.deduplicate_candidates((first, alias, conflict))
        self.assertEqual((first, alias, conflict), kept)
        self.assertEqual((), duplicates)
        backend = FakeDecisionBackend()
        outcome = ModelGoalSelector(backend).select('run', kept, Budget(), 'request')
        self.assertIsNone(outcome.selection)
        self.assertIsNotNone(outcome.error)
        self.assertEqual([], backend.requests)

    def test_missing_anchor_cannot_establish_equivalence(self):
        first, second = (replace(candidate(f'c{i}', 'Edit entry'), target_widget_id=None)
                         for i in range(2))
        self.assertEqual(((first, second), ()), goal_selection.deduplicate_candidates((first, second)))

    def test_navigation_dedup_and_verification_ignore_fragment_view_str_drift(self):
        from maestro.guidance_evidence import verification_key

        first = replace(candidate('c1', "navigate to 'Misc'", state='state1'),
                        navigation_identity=('app/.Main', 'app:id/misc_button',
                                             ('hash_frag_a', 'android.widget.LinearLayout', '', None)))
        across_fragment = replace(first, candidate_id='c2', state_id='state130',
                                  navigation_identity=('app/.Main', 'app:id/misc_button',
                                                       ('hash_frag_b', 'android.widget.LinearLayout', '', None)))
        kept, duplicates = goal_selection.deduplicate_candidates((first, across_fragment))
        self.assertEqual((first,), kept)
        self.assertEqual(((across_fragment, first),), duplicates)
        self.assertEqual(verification_key(first), verification_key(across_fragment))

        counterexamples = (
            replace(across_fragment, navigation_identity=('app/.Main', 'app:id/misc_button',
                                                          ('hash_frag_b', 'android.widget.Button', '', None))),
            replace(across_fragment, navigation_identity=('app/.Main', 'app:id/misc_button',
                                                          ('hash_frag_b', 'android.widget.LinearLayout', 'Other', None))),
            replace(across_fragment, navigation_identity=('app/.Main', 'app:id/misc_button',
                                                          ('hash_frag_b', 'android.widget.LinearLayout', '', 'Desc'))),
            replace(across_fragment, navigation_identity=('app/.Other', 'app:id/misc_button',
                                                          ('hash_frag_b', 'android.widget.LinearLayout', '', None))),
            replace(across_fragment, navigation_identity=('app/.Main', 'app:id/other_button',
                                                          ('hash_frag_b', 'android.widget.LinearLayout', '', None))),
            replace(across_fragment, function="navigate to 'Timer'"),
        )
        for distinct in counterexamples:
            with self.subTest(distinct=distinct.navigation_identity, fn=distinct.function):
                self.assertEqual(((first, distinct), ()),
                                 goal_selection.deduplicate_candidates((first, distinct)))
                self.assertNotEqual(verification_key(first), verification_key(distinct))


if __name__ == '__main__':
    unittest.main()
