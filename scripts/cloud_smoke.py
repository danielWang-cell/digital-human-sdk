"""Validate the authenticated API; --render runs the real CPU sample."""

import argparse
import hashlib
import json
import time
import urllib.error
import urllib.request
from pathlib import Path


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--base-url', default='http://127.0.0.1:8080')
    parser.add_argument('--token-file', required=True)
    parser.add_argument('--output-dir', required=True)
    parser.add_argument('--render', action='store_true')
    args = parser.parse_args()
    token = Path(args.token_file).read_text().strip()
    destination = Path(args.output_dir)
    destination.mkdir(parents=True, exist_ok=True)

    def request(path, data=None, authenticated=True):
        headers = {'Authorization': 'Bearer ' + token} if authenticated else {}
        body = None
        if data is not None:
            headers['Content-Type'] = 'application/json'
            body = json.dumps(data).encode()
        req = urllib.request.Request(args.base_url.rstrip('/') + path, body, headers)
        with urllib.request.urlopen(req, timeout=30) as response:
            return response.read()

    assert json.loads(request('/api/health', authenticated=False)) == {'status': 'ok'}
    try:
        request('/api/samples', authenticated=False)
    except urllib.error.HTTPError as error:
        assert error.code == 401, error.code
    else:
        raise AssertionError('API accepted an unauthenticated request')
    readiness = json.loads(request('/api/ready'))
    assert readiness['ready'] and all(readiness['checks'].values())
    samples = json.loads(request('/api/samples'))
    assert any(item['sample_id'] == 'default' and item['available'] for item in samples)
    report = {'health': 'ok', 'unauthenticated': 401, 'ready': readiness, 'samples': samples}
    print('HEALTH_AUTH_READY_OK', flush=True)
    if args.render:
        started = time.monotonic()
        task = json.loads(request('/api/tasks', {'sample_id': 'default'}))
        task_id = task['task_id']
        print('TASK_ID', task_id, flush=True)
        deadline = time.monotonic() + 360
        while task['status'] not in ('completed', 'failed') and time.monotonic() < deadline:
            time.sleep(2)
            task = json.loads(request('/api/tasks/' + task_id))
        report['task'] = task
        report['request_to_terminal_s'] = round(time.monotonic() - started, 3)
        (destination / 'smoke-report.json').write_text(json.dumps(report, indent=2))
        assert task['status'] == 'completed', task
        video = request('/api/tasks/' + task_id + '/result')
        assert video
        (destination / (task_id + '.mp4')).write_bytes(video)
        report['result_size'] = len(video)
        report['result_sha256'] = hashlib.sha256(video).hexdigest()
        report['metrics'] = json.loads(request('/api/tasks/' + task_id + '/metrics'))
        print('REAL_CPU_TASK_COMPLETED', task_id, 'bytes', len(video), flush=True)
    (destination / 'smoke-report.json').write_text(json.dumps(report, indent=2))
    print('SMOKE_OK', flush=True)


if __name__ == '__main__':
    main()
