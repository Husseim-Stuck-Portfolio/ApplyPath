from __future__ import annotations

import json
import os
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.parse import urlsplit
from urllib.request import Request, urlopen

from application_autopilot.db import connect

BATCH_SIZE = 50
TIMEOUT_SECONDS = 45


class CloudSyncError(RuntimeError):
    pass


def _cloud_configuration() -> tuple[str, str]:
    base_url = os.environ.get('APPLICATION_AUTOPILOT_API_URL', '').strip().rstrip('/')
    token = os.environ.get('APPLICATION_AUTOPILOT_API_TOKEN', '').strip()
    if not base_url or not token:
        raise CloudSyncError(
            'Cloud sync is not configured. Set APPLICATION_AUTOPILOT_API_URL and '
            'APPLICATION_AUTOPILOT_API_TOKEN in your local .env file.'
        )
    parsed = urlsplit(base_url)
    local_http = parsed.scheme == 'http' and parsed.hostname in {'localhost', '127.0.0.1'}
    if parsed.scheme != 'https' and not local_http:
        raise CloudSyncError('Cloud API URL must use HTTPS outside local development.')
    if not parsed.netloc or parsed.username or parsed.password:
        raise CloudSyncError('Cloud API URL is invalid.')
    return base_url, token


def _worker_get(url: str, token: str | None = None) -> tuple[int | None, dict | None]:
    headers = {
        'Accept': 'application/json',
        'User-Agent': 'ApplicationAutopilot/0.1',
    }
    if token:
        headers['Authorization'] = 'Bearer ' + token
    request = Request(url, headers=headers, method='GET')
    try:
        with urlopen(request, timeout=15) as response:
            status = response.status
            raw = response.read(1_000_001)
    except HTTPError as exc:
        return exc.code, None
    except (URLError, TimeoutError, OSError):
        return None, None
    if len(raw) > 1_000_000:
        return status, None
    try:
        decoded = json.loads(raw.decode('utf-8'))
    except (UnicodeDecodeError, json.JSONDecodeError):
        return status, None
    return status, decoded if isinstance(decoded, dict) else None


def check_cloud_status() -> dict:
    """Read-only health and authenticated storage probe; returns no secrets or job contents."""
    try:
        base_url, token = _cloud_configuration()
    except CloudSyncError as exc:
        return {
            'configured': False,
            'worker_ok': False,
            'storage_ok': False,
            'message': str(exc),
        }

    worker_status, worker_body = _worker_get(base_url + '/health')
    storage_status, storage_body = _worker_get(base_url + '/api/v1/jobs?limit=1', token)
    worker_ok = worker_status == 200 and worker_body is not None and worker_body.get('status') == 'ok'
    storage_ok = storage_status == 200 and storage_body is not None and isinstance(storage_body.get('jobs'), list)
    return {
        'configured': True,
        'worker_ok': worker_ok,
        'storage_ok': storage_ok,
        'worker_http_status': worker_status,
        'api_http_status': storage_status,
        'sample_job_count': len(storage_body['jobs']) if storage_ok else None,
        'message': '' if storage_ok else 'The authenticated Worker-to-Supabase read did not complete successfully.',
    }


def _local_jobs(connection, job_ids: list[int] | None = None) -> list[dict]:
    records: list[dict] = []
    if job_ids is not None:
        normalized_ids = list(dict.fromkeys(int(job_id) for job_id in job_ids))
        if not normalized_ids:
            return records
        placeholders = ','.join('?' for _ in normalized_ids)
        jobs = connection.execute(f'SELECT * FROM jobs WHERE id IN ({placeholders}) ORDER BY id', normalized_ids).fetchall()
    else:
        jobs = connection.execute('SELECT * FROM jobs ORDER BY id').fetchall()
    for row in jobs:
        job = dict(row)
        job.pop('id', None)
        sources = connection.execute(
            '''SELECT source, source_key, first_seen_at, last_seen_at, payload_json
               FROM job_sources WHERE job_id = ? ORDER BY source, source_key''',
            (row['id'],),
        ).fetchall()
        job['sources'] = []
        for source in sources:
            try:
                payload = json.loads(source['payload_json'])
            except json.JSONDecodeError:
                payload = {}
            job['sources'].append({
                'source': source['source'],
                'source_key': source['source_key'],
                'first_seen_at': source['first_seen_at'],
                'last_seen_at': source['last_seen_at'],
                'source_payload': payload if isinstance(payload, dict) else {},
            })
        records.append(job)
    return records


def _send_batch(base_url: str, token: str, jobs: list[dict]) -> tuple[int, int]:
    endpoint = base_url + '/api/v1/jobs/sync'
    payload = json.dumps({'jobs': jobs}, ensure_ascii=False).encode('utf-8')
    request = Request(
        endpoint,
        data=payload,
        headers={
            'Accept': 'application/json',
            'Content-Type': 'application/json',
            'Authorization': 'Bearer ' + token,
            'User-Agent': 'ApplicationAutopilot/0.1',
        },
        method='POST',
    )
    try:
        with urlopen(request, timeout=TIMEOUT_SECONDS) as response:
            result = json.loads(response.read().decode('utf-8'))
    except HTTPError as exc:
        detail = ''
        try:
            raw_error = exc.read(4096)
            decoded_error = json.loads(raw_error.decode('utf-8')) if raw_error else None
            if isinstance(decoded_error, dict) and isinstance(decoded_error.get('error'), str):
                detail = decoded_error['error'].strip().rstrip('.')[:500]
        except (OSError, UnicodeDecodeError, json.JSONDecodeError):
            pass
        message = f'Cloud Worker returned HTTP {exc.code}'
        if detail:
            message += f': {detail}'
            if 'invalid response' in detail.lower():
                message += ('. The deployed Worker cannot read Supabase\'s empty "return=minimal" reply; '
                            'redeploy the fixed Worker with `cd cloudflare && npx wrangler deploy`, then retry. '
                            'Nothing was written to Reactive Resume or the employer site')
        else:
            message += '; check its deployment, token, and Supabase migration.'
        raise CloudSyncError(message + '.') from None
    except URLError:
        raise CloudSyncError('Could not reach the Cloudflare Worker.') from None
    except (TimeoutError, json.JSONDecodeError, UnicodeDecodeError):
        raise CloudSyncError('Cloud Worker timed out or returned invalid JSON.') from None
    except OSError:
        raise CloudSyncError('Could not complete the cloud sync request.') from None

    if not isinstance(result, dict):
        raise CloudSyncError('Cloud Worker returned an unexpected response.')
    try:
        return int(result['jobs_synced']), int(result['sources_synced'])
    except (KeyError, TypeError, ValueError):
        raise CloudSyncError('Cloud Worker returned an unexpected sync summary.') from None


def sync_local_jobs(data_dir: str | Path | None = None, job_ids: list[int] | None = None) -> dict[str, int]:
    connection = connect(data_dir)
    try:
        records = _local_jobs(connection, job_ids=job_ids)
    finally:
        connection.close()
    if not records:
        return {'jobs_synced': 0, 'sources_synced': 0}

    missing_urls = sum(1 for record in records if not str(record.get('url') or '').strip())
    if missing_urls:
        raise CloudSyncError(
            f'{missing_urls} selected tracker record(s) have no original posting URL. '
            'Add a real employer posting link before syncing them to Supabase.'
        )

    base_url, token = _cloud_configuration()
    jobs_synced = 0
    sources_synced = 0
    for start in range(0, len(records), BATCH_SIZE):
        batch = records[start:start + BATCH_SIZE]
        batch_jobs, batch_sources = _send_batch(base_url, token, batch)
        jobs_synced += batch_jobs
        sources_synced += batch_sources
    return {'jobs_synced': jobs_synced, 'sources_synced': sources_synced}
