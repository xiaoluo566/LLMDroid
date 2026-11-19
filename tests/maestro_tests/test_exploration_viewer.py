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
