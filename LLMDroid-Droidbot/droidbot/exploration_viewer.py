"""Serve a read-only browser view of one DroidBot run."""

import argparse
import json
import mimetypes
import shutil
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path, PurePosixPath
from urllib.parse import quote, unquote, urlsplit


ASSETS = Path(__file__).parent / 'resources' / 'exploration'
IMAGE_DIRS = {('states',), ('exploration', 'screenshots'), ('maestro-observations', 'screenshots')}
GOAL_EVENTS = {'goal_selected', 'action_proposed', 'execution_record', 'goal_assessed', 'goal_finished'}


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
                     'action': action, 'phase': 'maestro' if views else 'unknown', **views})
    return rows


def _goal_events(run):
    for row in _lines(run / 'maestro-trace.jsonl'):
        event = row.get('event')
        if event not in GOAL_EVENTS:
            continue
        source = row.get('source') or {}
        assessment = row.get('assessment') or {}
        action = row.get('action') or {}
        summary = (source.get('function') or assessment.get('reason') or row.get('reason')
                   or action.get('kind') or row.get('evidence_ref') or '')
        yield {'seq': row.get('seq'), 'tag': row.get('timestamp'), 'role': row.get('role'),
               'event': event, 'goal_id': row.get('goal_id'), 'summary': summary,
               'status': assessment.get('status') or row.get('status')}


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
    return {'run_name': run.name, 'mode': mode or 'archive', 'captured_controls': captured,
            'rows': rows, 'pages': pages, 'goal_events': list(_goal_events(run))}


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
