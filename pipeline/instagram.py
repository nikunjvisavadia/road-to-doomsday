"""Instagram publishing that keeps trying instead of stopping.

Every upload attempt uses a fresh, unpublished container; only a container that reaches
FINISHED is ever published, and the account feed is checked first so a part is never
posted twice.
"""
import os
import re
import secrets
import shutil
import subprocess
import sys
import time
import urllib.request
from datetime import timedelta
from pathlib import Path

import requests

from .common import ROOT, interval_minutes, log, now_utc, parse_ts, save_state, summary

BASE = 'https://graph.facebook.com/v26.0'
CLOUDFLARED_URL = 'https://github.com/cloudflare/cloudflared/releases/latest/download/cloudflared-linux-amd64'


class GraphError(RuntimeError):
    def __init__(self, status, payload):
        error = payload.get('error', {}) if isinstance(payload, dict) else {}
        self.status = status
        self.code = error.get('code')
        self.subcode = error.get('error_subcode')
        self.transient = bool(error.get('is_transient')) or status >= 500 or self.code in (1, 2, 4, 17, 32, 613)
        super().__init__(f"Meta HTTP {status} code={self.code} subcode={self.subcode}: {error.get('message') or str(payload)[:300]}")


class Tunnel:
    """Temporary public HTTPS address for one file on this runner, so Instagram can fetch it."""

    def __init__(self, video):
        self.video = Path(video)
        self.procs = []
        self.url = None
        self.dir = ROOT / 'store' / '_public'

    def __enter__(self):
        shutil.rmtree(self.dir, ignore_errors=True)
        folder = self.dir / secrets.token_urlsafe(16)
        folder.mkdir(parents=True)
        shutil.copyfile(self.video, folder / 'reel.mp4')
        binary = ROOT / 'store' / 'cloudflared'
        if not binary.exists():
            urllib.request.urlretrieve(CLOUDFLARED_URL, binary)
            binary.chmod(0o755)
        server_log = open(self.dir / 'server.log', 'w')
        self.procs.append(subprocess.Popen([sys.executable, '-m', 'pipeline.fileserver', '8765', str(self.dir)],
                                           cwd=ROOT, stdout=server_log, stderr=subprocess.STDOUT))
        tunnel_log = self.dir / 'tunnel.log'
        self.procs.append(subprocess.Popen([str(binary), 'tunnel', '--url', 'http://127.0.0.1:8765', '--no-autoupdate'],
                                           stdout=open(tunnel_log, 'w'), stderr=subprocess.STDOUT))
        host = None
        for _ in range(45):
            time.sleep(1)
            m = re.search(r'https://[a-z0-9-]+\.trycloudflare\.com', tunnel_log.read_text(errors='replace'))
            if m:
                host = m.group(0)
                break
        if not host:
            raise RuntimeError('Temporary public address could not be opened')
        url = f'{host}/{folder.name}/reel.mp4'
        for _ in range(25):
            try:
                r = requests.get(url, headers={'Range': 'bytes=0-1023'}, timeout=10)
                if r.status_code in (200, 206) and len(r.content) > 0:
                    self.url = url
                    return self
            except requests.RequestException:
                pass
            time.sleep(2)
        raise RuntimeError('Temporary public address did not come online')

    def __exit__(self, *exc):
        for p in self.procs:
            p.terminate()
        for p in self.procs:
            try:
                p.wait(timeout=5)
            except subprocess.TimeoutExpired:
                p.kill()
        shutil.rmtree(self.dir, ignore_errors=True)


class Instagram:
    def __init__(self, cfg):
        self.cfg = cfg
        self.token = os.environ.get('IG_TOKEN', '')
        self.account = os.environ.get('IG_ID', '')

    # ------------------------------------------------------------ Graph API

    def call(self, path, data=None, attempts=3):
        last = None
        for attempt in range(attempts):
            try:
                r = requests.request('POST' if data is not None else 'GET', f'{BASE}/{path}',
                                     headers={'Authorization': 'Bearer ' + self.token}, data=data, timeout=90)
                try:
                    payload = r.json()
                except ValueError:
                    payload = {'raw': r.text[:300]}
                if r.ok and 'error' not in payload:
                    return payload
                last = GraphError(r.status_code, payload)
                if not last.transient or data is not None:
                    raise last          # never blindly repeat a write
            except requests.RequestException as exc:
                last = RuntimeError(f'Meta request failed: {type(exc).__name__}')
                if data is not None:
                    raise last
            time.sleep(5 * (attempt + 1))
        raise last

    def verify_account(self):
        profile = self.call(f'{self.account}?fields=id,username')
        if profile.get('username', '').lower() != self.cfg['account_username'].lower():
            raise RuntimeError('The Instagram token belongs to a different account than config.json expects')

    def recent(self):
        return self.call(f'{self.account}/media?fields=id,caption,permalink,timestamp&limit=100').get('data', [])

    @staticmethod
    def matching(items, part):
        return [x for x in items if re.match(rf'^Part\s+0*{part}\b', x.get('caption') or '', re.I)]

    def status(self, cid):
        info = self.call(f'{cid}?fields=status_code,status')
        return info.get('status_code'), str(info.get('status', ''))

    def wait_finished(self, cid, seconds, label):
        """True when the container is ready to publish, False if it failed or timed out."""
        deadline = time.monotonic() + seconds
        last = None
        while True:
            try:
                code, text = self.status(cid)
            except Exception as exc:
                code, text = 'UNKNOWN', str(exc)[:120]
            if code != last:
                log(f'  [{label}] container {code}: {text[:140]}')
                last = code
            if code == 'FINISHED':
                return True
            if code in ('ERROR', 'EXPIRED', 'PUBLISHED'):
                return False
            if time.monotonic() >= deadline:
                return False
            time.sleep(8)

    # ------------------------------------------------------------ upload strategies

    def _create(self, caption, extra):
        data = {'media_type': 'REELS', 'caption': caption, 'share_to_feed': 'true', 'thumb_offset': '1500'}
        data.update(extra)
        c = self.call(f'{self.account}/media', data)
        return str(c['id']), c.get('uri')

    def upload_direct(self, video, caption, wait):
        """Send the file bytes straight to Meta.

        Measured on 6 Dec 2026: Meta spends 20-33 s processing the upload before it answers and
        gives up at about 30 s with HTTP 400 "ProcessingFailedError", even though the file
        arrived. Sending the same file to the SAME container again is then accepted within
        seconds. So the container status decides, and a stuck container gets the file again.
        """
        cid, uri = self._create(caption, {'upload_type': 'resumable'})
        uri = uri or f'https://rupload.facebook.com/ig-api-upload/v26.0/{cid}'
        if not uri.startswith('https://rupload.facebook.com/'):
            raise RuntimeError('Unexpected upload host')
        size = video.stat().st_size
        for send in range(1, 4):
            started = time.monotonic()
            accepted = False
            try:
                with video.open('rb') as stream:
                    r = requests.post(uri, data=stream, timeout=(20, 180), allow_redirects=False,
                                      headers={'Authorization': 'OAuth ' + self.token, 'offset': '0', 'file_size': str(size),
                                               'Content-Type': 'application/octet-stream'})
                accepted = r.status_code == 200
                log(f'  [direct] send {send}: HTTP {r.status_code} after {time.monotonic() - started:.0f}s: {r.text[:160]}')
            except requests.RequestException as exc:
                log(f'  [direct] send {send}: response uncertain ({type(exc).__name__})')
            if self.wait_finished(cid, wait if accepted else 55, 'direct'):
                return cid
            try:
                code, _ = self.status(cid)
            except Exception:
                code = 'UNKNOWN'
            if code in ('ERROR', 'EXPIRED', 'PUBLISHED'):
                return None
        return None

    def upload_by_link(self, video, caption, wait):
        """Let Meta download the file from a temporary public link (no upload time limit)."""
        with Tunnel(video) as tunnel:
            cid, _ = self._create(caption, {'video_url': tunnel.url})
            return cid if self.wait_finished(cid, wait, 'link') else None

    def ready_container(self, video, caption):
        plan = [('link', self.upload_by_link, 240), ('direct', self.upload_direct, 150),
                ('link', self.upload_by_link, 360), ('direct', self.upload_direct, 240),
                ('link', self.upload_by_link, 600), ('direct', self.upload_direct, 420)]
        for n, (label, method, wait) in enumerate(plan, 1):
            log(f'Upload attempt {n}/{len(plan)} ({label})')
            try:
                cid = method(video, caption, wait)
                if cid:
                    return cid
            except GraphError as exc:
                log(f'  [{label}] {exc}')
                if exc.code == 190:
                    raise RuntimeError('The Instagram access token is no longer valid - create a new one and update the INSTAGRAM_ACCESS_TOKEN secret') from exc
            except Exception as exc:
                log(f'  [{label}] {type(exc).__name__}: {str(exc)[:200]}')
            time.sleep(min(10 * n, 30))
        raise RuntimeError('Instagram did not accept the video after all upload attempts in this run')

    # ------------------------------------------------------------ journal

    def _advance(self, state, part, media_id, published_at, permalink=None, slot=None):
        total = self.cfg['total_parts']
        now = now_utc()
        gap = interval_minutes(self.cfg, now, total - part)
        entry = {'media_id': str(media_id), 'published_at': published_at.isoformat()}
        if permalink:
            entry['permalink'] = permalink
        state['published'][str(part)] = entry
        state['next_part'] = part + 1
        state['pending'] = None
        # Count the gap from the planned slot when we were on time (no slow drift), otherwise
        # from the real publication time.
        on_time = slot is not None and timedelta(0) <= published_at - slot <= timedelta(minutes=10)
        base = slot if on_time else max(published_at, now - timedelta(minutes=gap))
        state['schedule'] = {'next_due_at': (base + timedelta(minutes=gap)).replace(microsecond=0).isoformat(),
                             'interval_minutes': round(gap, 1), 'not_before': None}
        save_state(state, f'Part {part} published')
        return state

    def reconcile(self, state):
        """Bring the journal in line with what is really on Instagram."""
        part = state['next_part']
        if part > self.cfg['total_parts']:
            return state
        found = self.matching(self.recent(), part)
        if found:
            newest = max(found, key=lambda x: x['timestamp'])
            log(f'Part {part} is already on Instagram ({newest.get("permalink")}); updating the journal')
            if len(found) > 1:
                log(f'WARNING: {len(found)} posts start with "Part {part}" - please delete the extra one in the app')
            return self.reconcile(self._advance(state, part, newest['id'], parse_ts(newest['timestamp']), newest.get('permalink')))
        pending = state.get('pending')
        if pending:
            cid = pending.get('container_id')
            try:
                code, _ = self.status(cid)
            except Exception:
                code = 'UNKNOWN'
            log(f'Unfinished publish attempt for Part {pending.get("part")}: container {code}')
            if code == 'PUBLISHED':
                # Published but not listed yet: give the feed a moment.
                for _ in range(6):
                    time.sleep(10)
                    found = self.matching(self.recent(), part)
                    if found:
                        return self._advance(state, part, found[0]['id'], parse_ts(found[0]['timestamp']), found[0].get('permalink'))
                raise RuntimeError('Container says PUBLISHED but the post is not in the feed yet; will check again next run')
            state['pending'] = None     # never published: safe to start over
            save_state(state, f'Clear unfinished attempt for Part {part}')
        return state

    # ------------------------------------------------------------ publish

    def publish(self, part, video, caption, state, due):
        if not re.match(rf'^Part\s+0*{part}\b', caption):
            raise RuntimeError('Caption does not start with the part number')
        log(f'=== Publishing Part {part} ===')
        cid = self.ready_container(Path(video), caption)
        wait = (due - now_utc()).total_seconds()
        if wait > 0:
            log(f'Reel is ready; waiting {wait:.0f}s for the slot to open')
            time.sleep(min(wait, 600))
        if self.matching(self.recent(), part):
            log('This part appeared on Instagram meanwhile; not posting it again')
            return self.reconcile(state)
        state['pending'] = {'part': part, 'container_id': cid}
        save_state(state, f'Publishing Part {part}')
        media_id = None
        for attempt in range(3):
            try:
                media_id = str(self.call(f'{self.account}/media_publish', {'creation_id': cid})['id'])
                break
            except Exception as exc:
                log(f'  publish call {attempt + 1}: {str(exc)[:220]}')
                time.sleep(15)
                code, _ = self.status(cid)
                if code == 'PUBLISHED':
                    break
                if code != 'FINISHED':
                    raise
        published_at = now_utc()
        permalink = None
        for _ in range(5):
            found = self.matching(self.recent(), part)
            if found:
                media_id = media_id or found[0]['id']
                permalink = found[0].get('permalink')
                break
            if media_id:
                break
            time.sleep(10)
        if not media_id:
            raise RuntimeError('Publish could not be confirmed; the next run will check the feed before doing anything')
        state = self._advance(state, part, media_id, published_at, permalink, slot=due)
        log(f'Published Part {part}: {permalink or media_id}; next slot {state["schedule"]["next_due_at"]} '
            f'(gap {state["schedule"]["interval_minutes"]} min)')
        summary(f'- Published **Part {part}** {permalink or ""} — next slot {state["schedule"]["next_due_at"]}')
        return state
