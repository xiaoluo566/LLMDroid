import json
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from urllib.error import HTTPError
from urllib.request import Request, urlopen

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / 'LLMDroid-Droidbot'))
from droidbot.exploration_viewer import create_server, read_run


class ExplorationViewerTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)

    def put(self, name, data):
        file = self.root / name
        file.parent.mkdir(parents=True, exist_ok=True)
        file.write_text(json.dumps(data), encoding='utf-8')

    def put_lines(self, name, rows):
        file = self.root / name
        file.parent.mkdir(parents=True, exist_ok=True)
        file.write_text(''.join(json.dumps(row) + '\n' for row in rows), encoding='utf-8')

    def test_trace_is_joined_to_exact_native_action_and_guidance_markers(self):
        self.put('manifest.json', {'started_at': '2026-11-23T04:00:00+00:00'})
        self.put('exploration/status.json', {'mode': 'finished'})
        self.put_lines('exploration/timeline.jsonl', [
            {'seq': seq, 'tag': f'2026-11-23_1200{second}', 'before': 'a', 'after': 'a',
             'phase': 'maestro' if seq in (3, 4) else 'explore'}
            for seq, second in ((1, '00'), (2, '04'), (3, '10'), (4, '14'), (5, '19'))
        ])
        self.put_lines('maestro-trace.jsonl', [
            {'seq': seq, 'timestamp': f'2026-11-23T04:00:{second}+00:00', 'role': role, 'event': event,
             'run_id': 'run', **details}
            for seq, second, role, event, details in (
                (1, '07', 'Policy', 'low_growth', {'candidate_count': 2}),
                (2, '08', 'Planner', 'goal_selected', {'goal_id': 'g', 'source': {'function': 'Open category'}}),
                (3, '09', 'Data', 'action_proposed', {'goal_id': 'g', 'action': {
                    'action_id': 'a1', 'kind': 'TEXT', 'widget_id': 'w1', 'value': 'hide private text'}}),
                (4, '13', 'InputManager', 'execution_record', {'goal_id': 'g', 'record': {'action_id': 'a1'},
                    'evidence_ref': 'events/event_2026-11-23_120010.json'}),
                (5, '13', 'Oracle', 'step_assessed', {'goal_id': 'g', 'assessment': {'action_id': 'a1', 'status': 'PASS'}}),
                (6, '14', 'Data', 'action_proposed', {'goal_id': 'g', 'action': {'action_id': 'a2', 'kind': 'CLICK'}}),
                (7, '16', 'InputManager', 'execution_record', {'goal_id': 'g', 'record': {'action_id': 'a2'},
                    'evidence_ref': 'events/event_2026-11-23_120014.json'}),
                (8, '16', 'Oracle', 'step_assessed', {'goal_id': 'g', 'assessment': {'action_id': 'a2', 'status': 'UNKNOWN'}}),
                (9, '17', 'Oracle', 'response', {'goal_id': 'g', 'request_id': 'run:g:a1:oracle:2',
                    'proposal': {'kind': 'UI_CHANGE'}}),
                (10, '17', 'Policy', 'guidance_retry', {'candidate_count': 1}),
                (11, '18', 'Planner', 'response', {'request_id': 'r', 'proposal': {'candidate_id': 'x', 'raw': 'secret reply'}}),
                (12, '18', 'Oracle', 'goal_verdict_rejected', {'goal_id': 'g', 'error_type': 'APITimeoutError'}),
                (13, '21', 'Policy', 'low_growth', {'candidate_count': 0}),
                (14, '22', 'Planner', 'selection_empty', {'reason': 'no_known_utg_path'}),
            )
        ])
        data = read_run(self.root)
        first, ordinary, first_action, second_action, after = data['rows']
        self.assertEqual([{}, {}, {}], [row['agent_events'] for row in (first, ordinary, after)])
        for action, proposal, status in ((first_action, 3, 'PASS'), (second_action, 6, 'UNKNOWN')):
            roles = action['agent_events']
            self.assertEqual('goal', roles['Planner'][0]['scope'])
            self.assertIn('Open category', roles['Planner'][0]['summary'])
            self.assertEqual([proposal], [record['seq'] for record in roles['Data']])
            self.assertEqual('action', roles['Data'][0]['scope'])
            step, *responses, verdict = roles['Oracle']
            self.assertEqual((status, 'action'), (step['status'], step['scope']))
            self.assertEqual(('APITimeoutError', 'goal'), (verdict['summary'], verdict['scope']))
            expected = ['UI_CHANGE'] if action is first_action else []
            self.assertEqual(expected, [record['summary'] for record in responses])
        red, last = data['guidance_markers']
        self.assertEqual((1, 2, 2), (red['seq'], red['row_seq'], red['candidate_count']))
        self.assertEqual((13, 5, 0), (last['seq'], last['row_seq'], last['candidate_count']))
        self.assertEqual('selection_empty', last['agent_events']['Planner'][0]['event'])
        self.assertNotIn('hide private text', json.dumps(data))
        self.assertNotIn('secret reply', json.dumps(data))

    def test_archive_join_and_pending_live_marker_without_a_device_action(self):
        self.put_lines('maestro-trace.jsonl', [
            {'seq': 1, 'timestamp': '2026-11-23T04:00:10Z', 'role': 'Policy',
             'event': 'low_growth', 'candidate_count': 1},
            {'seq': 2, 'timestamp': '2026-11-23T04:00:11Z', 'role': 'Planner', 'event': 'goal_selected',
             'goal_id': 'g', 'source': {'function': 'Search'}},
            {'seq': 3, 'timestamp': '2026-11-23T04:00:12Z', 'role': 'Data', 'event': 'action_proposed',
             'goal_id': 'g', 'action': {'action_id': 'action-1', 'kind': 'CLICK'}},
            {'seq': 4, 'timestamp': '2026-11-23T04:00:13Z', 'role': 'InputManager', 'event': 'execution_record',
             'goal_id': 'g', 'record': {'action_id': 'action-1'}, 'evidence_ref': 'events/event_01.json'}
        ])
        data = read_run(self.root)
        self.assertEqual([], data['rows'])
        marker, = data['guidance_markers']
        self.assertIsNone(marker['row_seq'])
        self.assertEqual('guidance', marker['agent_events']['Data'][0]['scope'])
        self.put('events/event_01.json', {'tag': '01', 'start_state': 'a', 'stop_state': 'b',
                                         'event': {'event_type': 'touch'}})
        data = read_run(self.root)
        action, = data['rows']
        self.assertEqual('CLICK', action['agent_events']['Data'][0]['summary'])
        self.assertEqual('maestro', action['phase'])

    def test_follow_up_replay_links_the_live_plan_to_its_native_action(self):
        self.put('events/event_01.json', {'tag': '01', 'start_state': 'schedule', 'stop_state': 'filters',
                                        'event': {'event_type': 'touch'}})
        self.put_lines('maestro-trace.jsonl', [
            {'seq': 1, 'role': 'Planner', 'event': 'follow_up_planned', 'goal_id': 'child',
             'parent_goal_id': 'parent', 'target': {'label': 'Filter', 'resource_id': 'app:id/filter'}},
            {'seq': 2, 'role': 'Data', 'event': 'action_proposed', 'goal_id': 'child',
             'action': {'action_id': 'a', 'kind': 'CLICK'}},
            {'seq': 3, 'role': 'InputManager', 'event': 'execution_record', 'goal_id': 'child',
             'record': {'action_id': 'a', 'dispatched': True}, 'evidence_ref': 'events/event_01.json'},
            {'seq': 4, 'role': 'Oracle', 'event': 'follow_up_finished', 'goal_id': 'child',
             'action_id': 'a', 'status': 'PASS', 'reason': 'UI changed'},
        ])
        action, = read_run(self.root)['rows']
        agent_events = action['agent_events']
        self.assertEqual('Filter', agent_events['Planner'][0]['summary'])
        self.assertEqual('CLICK', agent_events['Data'][0]['summary'])
        self.assertEqual('PASS', agent_events['Oracle'][0]['status'])

    def test_two_follow_up_steps_keep_separate_events_images_and_parent_window(self):
        self.put('exploration/status.json', {'mode': 'finished'})
        self.put_lines('exploration/timeline.jsonl', [
            {'seq': 1, 'tag': '2026-11-23_120010', 'before': 'a', 'after': 'b',
             'before_view': 'screenshots/before1.png', 'after_view': 'screenshots/after1.png'},
            {'seq': 2, 'tag': '2026-11-23_120020', 'before': 'b', 'after': 'c',
             'before_view': 'screenshots/before2.png', 'after_view': 'screenshots/after2.png'},
        ])
        trace = [{'seq': 1, 'role': 'Policy', 'event': 'low_growth', 'run_id': 'run',
                  'timestamp': '2026-11-23T12:00:00+08:00', 'candidate_count': 2}]
        for step, tag in ((1, '2026-11-23_120010'), (2, '2026-11-23_120020')):
            common = {'run_id': 'run', 'goal_id': f'child-{step}', 'parent_goal_id': 'parent',
                      'follow_up_step': step}
            trace.extend([
                {'seq': len(trace) + 1, 'role': 'Planner', 'event': 'follow_up_planned',
                 'target': {'label': f'Button {step}'}, **common},
                {'seq': len(trace) + 2, 'role': 'Data', 'event': 'action_proposed',
                 'action': {'action_id': f'a{step}', 'kind': 'CLICK'}, **common},
                {'seq': len(trace) + 3, 'role': 'InputManager', 'event': 'execution_record',
                 'record': {'action_id': f'a{step}', 'dispatched': True},
                 'evidence_ref': f'events/event_{tag}.json', **common},
                {'seq': len(trace) + 4, 'role': 'Oracle', 'event': 'follow_up_finished',
                 'action_id': f'a{step}', 'status': 'PASS', **common},
            ])
        self.put_lines('maestro-trace.jsonl', trace)
        replay = read_run(self.root)
        for step, row in enumerate(replay['rows'], 1):
            self.assertEqual(f'screenshots/after{step}.png', row['after_view'])
            self.assertEqual(step, row['agent_events']['Planner'][0]['follow_up_step'])
            self.assertEqual('parent', row['agent_events']['Planner'][0]['parent_goal_id'])
            self.assertEqual(f'Button {step}', row['agent_events']['Planner'][0]['summary'])
            self.assertEqual(step, row['agent_events']['Oracle'][0]['follow_up_step'])
        marker, = replay['guidance_markers']
        self.assertEqual([1, 2], [row['follow_up_step'] for row in marker['agent_events']['Planner']])

    def test_bad_or_ambiguous_rows_do_not_hide_the_replay_or_invent_attribution(self):
        self.put('exploration/status.json', {'mode': 'live'})
        self.put_lines('exploration/timeline.jsonl', [
            {'seq': seq, 'tag': '2026-11-23_120010', 'phase': 'maestro'} for seq in (1, 2)
        ])
        path = 'maestro-trace.jsonl'
        self.put_lines(path, [
            {'seq': 1, 'timestamp': 'not-a-date', 'role': 'Policy', 'event': 'low_growth',
             'candidate_count': 1, 'run_id': 'r'},
            {'seq': 2, 'role': 'Oracle', 'event': 'goal_assessed', 'assessment': ['invalid']},
            {'seq': 3, 'role': ['invalid'], 'event': 'response'},
            {'seq': 4, 'role': 'Planner', 'event': 'goal_selected', 'goal_id': 'g', 'run_id': 'r',
             'source': {'function': 'Search'}},
            {'seq': 5, 'role': 'Data', 'event': 'action_proposed', 'goal_id': 'g', 'run_id': 'another-run',
             'action': {'action_id': 'a', 'kind': 'CLICK'}},
            {'seq': 'invalid', 'role': 'Data', 'event': 'action_proposed', 'goal_id': 'g', 'run_id': 'r',
             'action': {'action_id': 'a', 'kind': 'CLICK'}},
            {'seq': 7, 'role': 'InputManager', 'event': 'execution_record', 'goal_id': 'g', 'run_id': 'r',
             'record': {'action_id': 'a'}, 'evidence_ref': 'events/event_2026-11-23_120010.json'},
            {'seq': 8, 'role': 'Data', 'event': 'action_proposed', 'goal_id': 'g', 'run_id': 'r',
             'action': {'action_id': 'a', 'kind': 'CLICK'}},
            'not an object',
        ])
        with (self.root / path).open('a', encoding='utf-8') as stream:
            stream.write('{"seq":9')
        data = read_run(self.root)
        self.assertEqual([{}, {}], [row['agent_events'] for row in data['rows']])
        marker, = data['guidance_markers']
        self.assertIsNone(marker['row_seq'])
        self.assertEqual([4], [out['seq'] for out in marker['agent_events']['Planner']])
        self.assertEqual([8], [out['seq'] for out in marker['agent_events']['Data']])

    def test_live_observations_are_retained_after_finish(self):
        self.put('exploration/status.json', {'mode': 'live'})
        log = self.root / 'exploration/timeline.jsonl'
        row = {'seq': 1, 'pages': {'p1': {'id': 'p1', 'image': 'exploration/screenshots/one.png'}},
               'new_pages': ['p1'], 'new_controls': [{'id': 'w1', 'page_id': 'p1'}]}
        log.write_text(json.dumps(row) + '\n{"seq":2', encoding='utf-8')
        view = read_run(self.root)
        self.assertEqual(view['mode'], 'live')
        self.assertTrue(view['captured_controls'])
        self.assertEqual([1], [item['seq'] for item in view['rows']])
        self.assertEqual('/image/exploration/screenshots/one.png', view['pages']['p1']['image'])
        self.put('exploration/status.json', {'mode': 'finished'})
        self.assertEqual(view['rows'], read_run(self.root)['rows'])
        self.assertEqual('finished', read_run(self.root)['mode'])

    def test_archive_includes_same_page_action_and_real_goal_observation(self):
        self.put('states/state_0.json', {'state_str': 'a', 'tag': '01', 'foreground_activity': 'app/.A'})
        self.put('events/event_01.json', {'tag': '01', 'start_state': 'a', 'stop_state': 'a',
                 'event': {'event_type': 'touch', 'view': {'text': 'Filter', 'bounds': [[1, 2], [3, 4]]}}})
        self.put('events/event_02.json', {'tag': '02', 'start_state': 'a', 'stop_state': 'b',
                 'event': {'event_type': 'touch', 'view': {'text': 'Open'}}})
        self.put('maestro-observations/page-1.json', {'state_id': 'b', 'event_log': 'events/event_02.json',
                 'screenshot_ref': 'maestro-observations/screenshots/after.png', 'widgets': []})
        view = read_run(self.root)
        self.assertFalse(view['captured_controls'])
        self.assertEqual('archive', view['mode'])
        self.assertEqual(['a', 'a'], [view['rows'][0][key] for key in ('before', 'after')])
        self.assertEqual([1, 2, 3, 4], view['rows'][0]['action']['bounds'])
        self.assertEqual('/image/maestro-observations/screenshots/after.png', view['pages']['b']['image'])
        self.assertEqual('maestro', view['rows'][1]['phase'])

    def test_http_repolls_and_does_not_serve_arbitrary_run_files(self):
        self.put('config.json', {'secret': 'do not serve'})
        self.put('exploration/status.json', {'mode': 'live'})
        image = self.root / 'exploration/screenshots/page.png'
        image.parent.mkdir()
        image.write_bytes(b'png fixture')
        with create_server(self.root, 0) as server:
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            try:
                url = f'http://127.0.0.1:{server.server_port}'
                with urlopen(url + '/api/run') as reply:
                    self.assertEqual('live', json.load(reply)['mode'])
                self.put('exploration/status.json', {'mode': 'finished'})
                with urlopen(url + '/api/run') as reply:
                    self.assertEqual('finished', json.load(reply)['mode'])
                with urlopen(url + '/image/exploration/screenshots/page.png') as reply:
                    self.assertEqual(b'png fixture', reply.read())
                with self.assertRaises(HTTPError) as rebinding:
                    urlopen(Request(url + '/api/run', headers={'Host': 'untrusted.example'}))
                self.assertEqual(403, rebinding.exception.code)
                for forbidden in ('/config.json', '/image/config.json',
                                  '/image/exploration/screenshots/%2e%2e/status.json'):
                    with self.subTest(path=forbidden), self.assertRaises(HTTPError) as answer:
                        urlopen(url + forbidden)
                    self.assertEqual(404, answer.exception.code)
            finally:
                server.shutdown()
                thread.join()
