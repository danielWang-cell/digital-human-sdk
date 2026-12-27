"""Check live queue persistence and worker protocol without claiming GPU inference."""

import argparse
import json
import urllib.error
import urllib.request
from pathlib import Path


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('phase', choices=['create', 'verify'])
    parser.add_argument('--base-url', required=True)
    parser.add_argument('--client-token-file', required=True)
    parser.add_argument('--worker-token-file', required=True)
    parser.add_argument('--record', required=True)
    args = parser.parse_args()
    client_token = Path(args.client_token_file).read_text().strip()
    worker_token = Path(args.worker_token_file).read_text().strip()
    record = Path(args.record)

    def request(path, body=None, worker=False, expected=200, method=None, headers=None):
        all_headers = {'Authorization': 'Bearer ' + (worker_token if worker else client_token)}
        data = None
        if body is not None:
            data = json.dumps(body).encode() if isinstance(body, dict) else body
            all_headers['Content-Type'] = 'application/json' if isinstance(body, dict) else 'video/mp4'
        all_headers.update(headers or {})
        req = urllib.request.Request(args.base_url + path, data, all_headers, method=method)
        try:
            response = urllib.request.urlopen(req, timeout=30)
        except urllib.error.HTTPError as error:
            response = error
        with response:
            payload = response.read()
            assert response.code == expected, (path, response.code, payload[:100])
        return payload

    if args.phase == 'create':
        task = json.loads(request('/api/gpu/tasks', {'sample_id': 'default'}, expected=202))
        assert task['status'] == 'queued' and 'lease_token' not in task
        record.write_text(json.dumps(task, indent=2))
        print('QUEUED_FOR_RESTART_TEST', task['task_id'])
        return
    task = json.loads(record.read_text())
    task_id = task['task_id']
    task_url = '/api/gpu/tasks/' + task_id
    assert json.loads(request(task_url))['status'] == 'queued'
    request(task_url, worker=True, expected=401)
    request('/api/worker/claim', {'worker_id': 'protocol-validation'}, expected=401)
    lease = json.loads(request('/api/worker/claim', {'worker_id': 'protocol-validation'}, worker=True))
    assert lease['task_id'] == task_id
    owner = {'worker_id': 'protocol-validation', 'lease_token': lease['lease_token']}
    prefix = '/api/worker/tasks/' + task_id
    request(prefix + '/heartbeat', owner, worker=True)
    request(prefix + '/heartbeat', {**owner, 'lease_token': '中'}, worker=True, expected=409)
    headers = {'X-Worker-ID': owner['worker_id'], 'X-Lease-Token': owner['lease_token']}
    input_sizes = {kind: len(request(url, worker=True, headers=headers)) for kind, url in lease['inputs'].items()}
    assert all(input_sizes.values())
    request(prefix + '/result', b'not an MP4', worker=True, expected=422, method='PUT', headers=headers)
    request(prefix + '/complete', owner, worker=True, expected=409)
    request(prefix + '/fail', {**owner, 'error': 'protocol verification only; GPU inference was not requested'}, worker=True)
    final = json.loads(request(task_url))
    assert final['status'] == 'failed' and 'lease_token' not in final
    request(task_url + '/result', expected=409)
    record.write_text(json.dumps({'task': final, 'input_sizes': input_sizes,
                                  'restart_persistence': True, 'protocol': 'passed',
                                  'real_gpu_inference': False}, indent=2))
    print('RESTART_AND_WORKER_PROTOCOL_OK', task_id, 'real_gpu_inference=false')


if __name__ == '__main__':
    main()
