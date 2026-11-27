"""Serve a read-only browser view of one DroidBot run."""

import argparse
import json
import mimetypes
import shutil
from bisect import bisect_right
from collections import defaultdict
from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path, PurePosixPath
from urllib.parse import quote, unquote, urlsplit


ASSETS = Path(__file__).parent / 'resources' / 'exploration'
IMAGE_DIRS = {('states',), ('exploration', 'screenshots'), ('maestro-observations', 'screenshots')}
GOAL_EVENTS = {'goal_selected', 'action_proposed', 'execution_record', 'goal_assessed', 'goal_finished'}
AGENT_ROLES = {'Planner', 'Data', 'Oracle'}
AGENT_OUTPUTS = {
    'goal_selected', 'plan_ready', 'navigation_result', 'navigation_anchor_rejected',
    'selection_empty', 'selection_rejected', 'guidance_choice_rejected',
    'goal_preparation_blocked', 'goal_already_satisfied', 'plan_rejected', 'stage_planned',
    'follow_up_planned', 'follow_up_skipped', 'follow_up_finished',
    'action_proposed', 'action_rejected', 'response', 'request_failed',
    'goal_rule_frozen', 'rule_frozen', 'step_assessed', 'goal_assessed',
    'goal_verdict_rejected', 'goal_observation_rejected', 'visual_assessed',
}


def _json(path):
    try:
        return json.loads(path.read_text(encoding='utf-8'))
    except (OSError, ValueError):
        return {}


def _lines(path):
    try:
        with path.open(encoding='utf-8') as stream:
            for line in stream:
                if not line.endswith('\n'):
                    break
                try:
                    row = json.loads(line)
                except ValueError:
                    continue
                if isinstance(row, dict):
                    yield row
    except (OSError, UnicodeError):
        return


def _image_parts(value):
    if not isinstance(value, str) or '\\' in value or ':' in value:
        return None
    parts = PurePosixPath(value).parts
    if (not parts or parts[:-1] not in IMAGE_DIRS or '..' in parts or
            PurePosixPath(value).suffix.lower() not in {'.png', '.jpg', '.jpeg'}):
        return None
    return parts


def _image_url(value):
    parts = _image_parts(value)
    return '/image/' + '/'.join(quote(part, safe='') for part in parts) if parts else None


def _page_url(page):
    return {**page, 'image': _image_url(page.get('image'))}


def _archive_pages(run):
    pages = {}
    images = {path.stem.removeprefix('screen_'): path.relative_to(run).as_posix()
              for path in sorted((run / 'states').glob('screen_*'))}
    for path in sorted((run / 'states').glob('state_*.json')):
        entry = _json(path)
        if isinstance(entry, dict) and (key := entry.get('state_str')):
            pages[key] = {'id': key, 'activity': entry.get('foreground_activity'), 'label': path.stem,
                          'width': entry.get('width'), 'height': entry.get('height'),
                          'image': _image_url(images.get(entry.get('tag')))}
    return pages


def _bounds(view):
    try:
        (left, top), (right, bottom) = view['bounds']
    except (KeyError, TypeError, ValueError):
        return None
    values = [left, top, right, bottom]
    return values if all(type(n) is int for n in values) and left < right and top < bottom else None


def _archive_action(event):
    view = event.get('view')
    if not isinstance(view, dict):
        view = {}
    private = view.get('is_password') or view.get('password')
    label = '' if private else (view.get('text') or view.get('content_description') or '')
    return {'kind': event.get('event_type', 'unknown'),
            'label': label or str(view.get('resource_id') or '').split('/')[-1] or event.get('name') or '',
            'bounds': None if private else _bounds(view)}


def _archived_observations(run, pages):
    observations = {}
    for file in sorted((run / 'maestro-observations').glob('*.json')):
        entry = _json(file)
        if not isinstance(entry, dict):
            continue
        key, ref = entry.get('state_id'), entry.get('event_log')
        if not isinstance(key, str) or not isinstance(ref, str):
            continue
        image = _image_url(entry.get('screenshot_ref'))
        if image:
            side = 'before_view' if file.name.startswith('before-') else 'after_view'
            previous = pages.get(key, {'id': key})
            # Old DroidBot dimensions may differ from the evidence image. The browser
            # uses natural image pixels in this case.
            observation = {**previous, 'width': None, 'height': None, 'image': image}
            observations.setdefault(ref, {})[side] = observation
            if not previous.get('image'):
                pages[key] = observation
    return observations


def _archive_rows(run, pages):
    seen = set()
    operated = set()
    rows = []
    observations = _archived_observations(run, pages)
    for path in sorted((run / 'events').glob('event_*.json')):
        entry = _json(path)
        if not isinstance(entry, dict) or not isinstance(entry.get('event'), dict):
            continue
        before, after = entry.get('start_state'), entry.get('stop_state')
        new_pages = []
        for key in (before, after):
            if isinstance(key, str) and key not in seen:
                seen.add(key)
                new_pages.append(key)
                pages.setdefault(key, {'id': key, 'image': None})
        action = _archive_action(entry['event'])
        if action['bounds']:
            target = (before, action['label'], tuple(action['bounds']), action['kind'])
            action['first_operated'] = target not in operated
            operated.add(target)
        views = observations.get(path.relative_to(run).as_posix(), {})
        rows.append({'seq': len(rows) + 1, 'tag': entry.get('tag', path.stem),
                     'before': before, 'after': after, 'new_pages': new_pages, 'new_controls': [],
                     'action': action, 'phase': 'maestro' if views else 'unknown',
                     '_event_ref': path.relative_to(run).as_posix(), **views})
    return rows


def _goal_events(trace):
    for row in trace:
        event = row.get('event')
        if not isinstance(event, str) or event not in GOAL_EVENTS:
            continue
        source = _object(row.get('source'))
        assessment = _object(row.get('assessment'))
        action = _object(row.get('action'))
        summary = _short(source.get('function') or assessment.get('reason') or row.get('reason')
                         or action.get('kind') or row.get('evidence_ref'))
        yield {'seq': row.get('seq'), 'tag': row.get('timestamp'), 'role': row.get('role'),
               'event': event, 'goal_id': row.get('goal_id'), 'summary': summary,
               'status': assessment.get('status') or row.get('status')}


def _object(value):
    return value if isinstance(value, dict) else {}


def _short(value):
    return value[:320] if isinstance(value, str) else ''


def _plan_steps(row):
    value = row.get('steps') or _object(row.get('proposal')).get('subgoals')
    if not isinstance(value, list):
        return ''
    return ' → '.join(_short(step) for step in value[:8] if isinstance(step, str))


def _output_summary(row):
    event = row['event']
    if event in {'goal_selected', 'plan_ready'}:
        return ' · '.join(filter(None, (_short(_object(row.get('source')).get('function')), _plan_steps(row))))
    if event == 'navigation_result':
        if row.get('arrived') is True:
            return '已在实时页面确认目标控件' if row.get('arrival_source') == 'live_anchor' else '已到达目标页面'
        return _short(row.get('reason')) or '未到达目标页面'
    if event == 'action_proposed':
        action = _object(row.get('action'))
        return ' · '.join(filter(None, (_short(action.get('kind')), _short(action.get('widget_id')))))
    if event == 'follow_up_planned':
        target = _object(row.get('target'))
        return _short(target.get('label') or target.get('resource_id'))
    if event in {'goal_rule_frozen', 'rule_frozen'}:
        rule = _object(row.get('rule') or row.get('contract'))
        return _short(rule.get('kind'))
    if event == 'response':
        proposal = _object(row.get('proposal'))
        return (_plan_steps(row) or _short(proposal.get('candidate_id')) or
                _short(proposal.get('kind')) or _short(proposal.get('status')))
    details = _object(row.get('assessment') or row.get('visual'))
    return (_short(details.get('reason')) or _short(row.get('reason')) or
            _short(row.get('error_type')) or _short(row.get('function')) or _plan_steps(row))


def _agent_output(row):
    role, event, seq = row.get('role'), row.get('event'), row.get('seq')
    if (not isinstance(role, str) or role not in AGENT_ROLES or
            not isinstance(event, str) or event not in AGENT_OUTPUTS or
            type(seq) is not int or seq <= 0):
        return None
    assessment = _object(row.get('assessment') or row.get('visual'))
    return {'seq': seq, 'tag': row.get('timestamp'), 'event': event,
            'summary': _output_summary(row),
            'status': _short(assessment.get('status') or row.get('status')) or None,
            'goal_id': row.get('goal_id'), 'parent_goal_id': row.get('parent_goal_id'),
            'follow_up_step': row.get('follow_up_step')}


def _action_key(row):
    action_id = (row.get('action_id') or _object(row.get('action')).get('action_id')
                 or _object(row.get('assessment')).get('action_id') or _object(row.get('record')).get('action_id'))
    goal_id = row.get('goal_id')
    if isinstance(action_id, str) and isinstance(goal_id, str):
        return _run_id(row), goal_id, action_id
    # Step Oracle request IDs encode the run, goal, action and revision.
    run_id, request = _run_id(row), row.get('request_id')
    if run_id and isinstance(goal_id, str) and isinstance(request, str) and row.get('role') == 'Oracle':
        prefix = f'{run_id}:{goal_id}:'
        candidate, separator, revision = request.removeprefix(prefix).rpartition(':oracle:')
        if request.startswith(prefix) and candidate and separator and revision.isdecimal():
            return run_id, goal_id, candidate
    return None


def _run_id(row):
    run_id = row.get('run_id')
    return run_id if isinstance(run_id, str) else None


def _group_output(group, row, output, scope):
    group.setdefault(row['role'], []).append({**output, 'scope': scope})


def _trace_time(value):
    try:
        stamp = datetime.fromisoformat(value.removesuffix('Z') + '+00:00' if value.endswith('Z') else value)
    except (AttributeError, ValueError):
        return None
    return stamp if stamp.tzinfo else None


def _native_time(value):
    try:
        return datetime.strptime(value.removeprefix('event_'), '%Y-%m-%d_%H%M%S')
    except (AttributeError, ValueError):
        return None


def _row_time_index(run, rows, trace):
    initial = _trace_time(_object(_json(run / 'manifest.json')).get('started_at'))
    if initial is None:
        initial = next((_trace_time(row.get('timestamp')) for row in trace
                        if row.get('role') == 'Runner' and row.get('event') == 'start'), None)
    local_start = next((stamp for row in rows if (stamp := _native_time(row.get('tag')))), None)
    zone = None
    # Older native journals use wall time without an offset. Recover it from the
    # first event and the run start so copied archives keep the same timeline.
    if initial is not None and local_start is not None:
        difference = (local_start - initial.astimezone(timezone.utc).replace(tzinfo=None)).total_seconds()
        minutes = round(difference / 900) * 15
        if abs(minutes) <= 14 * 60 and abs(difference - minutes * 60) < 120:
            zone = timezone(timedelta(minutes=minutes))
    index = []
    for row in rows:
        tag = row.get('tag')
        stamp = _trace_time(tag) or _native_time(tag)
        if stamp is not None and type(row.get('seq')) is int:
            if stamp.tzinfo is None:
                stamp = stamp.replace(tzinfo=zone) if zone is not None else stamp.astimezone()
            index.append((stamp, row['seq']))
    return sorted(index)


def _marker_row(stamp, time_index):
    if stamp is None or not time_index:
        return None
    since = bisect_right(time_index, (stamp, float('inf')))
    return time_index[max(0, since - 1)][1]


def _trace_replay(run, rows, trace):
    time_index = _row_time_index(run, rows, trace)
    by_ref = {}
    for row in rows:
        tag = row.get('tag')
        ref = row.pop('_event_ref', None)
        if not ref and isinstance(tag, str):
            ref = f'events/event_{tag}.json'
        if ref:
            by_ref[ref] = row if ref not in by_ref else None
        row['agent_events'] = {}

    action_rows, request_goals = {}, {}
    for row in trace:
        event = row.get('event')
        if event == 'execution_record' and (key := _action_key(row)):
            ref = row.get('evidence_ref')
            if isinstance(ref, str) and (linked := by_ref.get(ref)):
                if _object(row.get('record')).get('dispatched') is not False:
                    previous = action_rows.get(key, linked)
                    action_rows[key] = linked if previous is linked else None
        if event == 'goal_selected':
            request_id = _object(row.get('source')).get('request_id')
            if isinstance(request_id, str) and isinstance(row.get('goal_id'), str):
                request_goals[_run_id(row), request_id] = row['goal_id']

    markers, active_markers = [], {}
    actions, goals = defaultdict(list), defaultdict(list)
    for row in trace:
        run_id = _run_id(row)
        if (row.get('role') == 'Policy' and row.get('event') == 'low_growth'
                and type(row.get('seq')) is int):
            stamp = _trace_time(row.get('timestamp'))
            candidate_count = row.get('candidate_count')
            marker = {'seq': row['seq'], 'tag': row.get('timestamp'),
                      'row_seq': _marker_row(stamp, time_index),
                      'summary': '覆盖增长放缓，触发模型指导',
                      'candidate_count': candidate_count if type(candidate_count) is int else None,
                      'agent_events': {}}
            markers.append(marker)
            active_markers[run_id] = marker
        output = _agent_output(row)
        if output is None:
            continue
        if marker := active_markers.get(run_id):
            _group_output(marker['agent_events'], row, output, 'guidance')
        if (key := _action_key(row)) is not None:
            actions[key].append((row, output))
        elif row['role'] == 'Planner' or row['event'] in {
                'goal_rule_frozen', 'goal_assessed', 'goal_verdict_rejected'}:
            request = row.get('request_id')
            goal = row.get('goal_id')
            if not isinstance(goal, str) and isinstance(request, str):
                goal = request_goals.get((run_id, request))
            if isinstance(goal, str):
                goals[run_id, goal].append((row, output))

    for key, row in action_rows.items():
        if row is None:
            continue
        if row.get('phase') == 'unknown':
            row['phase'] = 'maestro'
        for scope, outputs in (('goal', goals[key[:2]]), ('action', actions[key])):
            for trace_row, output in outputs:
                record_scope = 'goal' if output['event'] == 'goal_assessed' else scope
                _group_output(row['agent_events'], trace_row, output, record_scope)
        for outputs in row['agent_events'].values():
            outputs.sort(key=lambda output: output['seq'])
    return markers


def read_run(run):
    run = Path(run)
    status = _json(run / 'exploration' / 'status.json')
    journal = run / 'exploration' / 'timeline.jsonl'
    mode = status.get('mode') if isinstance(status, dict) else None
    captured = mode in {'live', 'finished'} or journal.is_file()
    pages = {}
    if captured:
        rows = []
        for row in _lines(journal):
            for key, page in row.pop('pages', {}).items():
                pages[key] = _page_url(page)
            for side in ('before_view', 'after_view'):
                if isinstance(row.get(side), dict):
                    row[side] = _page_url(row[side])
            rows.append(row)
    else:
        pages = _archive_pages(run)
        rows = _archive_rows(run, pages)
        mode = 'archive' if pages or rows else 'live'
    trace = list(_lines(run / 'maestro-trace.jsonl'))
    markers = _trace_replay(run, rows, trace)
    return {'run_name': run.name, 'mode': mode or 'archive', 'captured_controls': captured,
            'rows': rows, 'pages': pages, 'goal_events': list(_goal_events(trace)),
            'guidance_markers': markers}


def create_server(run, port=8765):
    root = Path(run).resolve()

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            port = self.server.server_port
            if self.headers.get('Host') not in {f'127.0.0.1:{port}', f'localhost:{port}'}:
                self.send_error(403)
                return
            path = unquote(urlsplit(self.path).path)
            if path == '/api/run':
                payload = json.dumps(read_run(root), ensure_ascii=False).encode('utf-8')
                self._send('application/json; charset=utf-8', len(payload))
                self.wfile.write(payload)
                return
            assets = {'/': 'index.html', '/app.js': 'app.js', '/style.css': 'style.css'}
            if path in assets:
                return self._file(ASSETS / assets[path])
            if path.startswith('/image/'):
                parts = _image_parts(path.removeprefix('/image/'))
                if parts:
                    image = root.joinpath(*parts)
                    resolved = image.resolve()
                    if resolved == image:
                        return self._file(resolved)
            self.send_error(404)

        def _send(self, content_type, length):
            self.send_response(200)
            self.send_header('Content-Type', content_type)
            self.send_header('Content-Length', str(length))
            self.send_header('Cache-Control', 'no-store')
            self.send_header('X-Content-Type-Options', 'nosniff')
            self.send_header('Cross-Origin-Resource-Policy', 'same-origin')
            self.send_header('Content-Security-Policy',
                             "default-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline'; "
                             "object-src 'none'; frame-ancestors 'none'; base-uri 'none'")
            self.end_headers()

        def _file(self, file):
            try:
                stream = file.open('rb')
            except OSError:
                self.send_error(404)
                return
            with stream:
                content_type = mimetypes.guess_type(file.name)[0] or 'application/octet-stream'
                if file.suffix in {'.html', '.css', '.js'}:
                    content_type += '; charset=utf-8'
                self._send(content_type, file.stat().st_size)
                shutil.copyfileobj(stream, self.wfile)

        def log_message(self, _format, *_args):
            pass

    return ThreadingHTTPServer(('127.0.0.1', port), Handler)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--run', required=True, type=Path, help='DroidBot output directory')
    parser.add_argument('--port', default=8765, type=int)
    args = parser.parse_args()
    with create_server(args.run, args.port) as server:
        print(f'http://127.0.0.1:{server.server_port}', flush=True)
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass


if __name__ == '__main__':
    main()
