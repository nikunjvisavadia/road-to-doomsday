"""Diagnostic only: creates UNPUBLISHED Instagram containers to learn why uploads fail.
Never calls media_publish. Containers expire on their own after 24 hours."""
import os, sys, json, time, re, subprocess, secrets, threading
from pathlib import Path
import requests

BASE = 'https://graph.facebook.com/v26.0'
TOKEN = os.environ['IG_TOKEN']; ACCOUNT = os.environ['IG_ID']
T0 = time.monotonic()

def log(*a):
    print(f'[{time.monotonic()-T0:7.1f}s]', *a, flush=True)

def red(s):
    return str(s).replace(TOKEN, '[TOKEN]').replace(ACCOUNT, '[ACCOUNT]')

def api(path, data=None):
    r = requests.request('POST' if data is not None else 'GET', BASE + '/' + path,
                         headers={'Authorization': 'Bearer ' + TOKEN}, data=data, timeout=90)
    return r

def ff(*args):
    subprocess.run(['ffmpeg', '-y', '-loglevel', 'error', *map(str, args)], check=True)

def encode(src, dst, *, w=1080, h=1920, crf=21, maxrate='8M', fps=30, abr='112k', seconds=None, extra=()):
    args = ['-i', src]
    if seconds: args += ['-t', seconds]
    args += ['-map', '0:v:0', '-map', '0:a:0',
             '-vf', f'scale={w}:{h}:in_range=auto:out_range=tv,setsar=1,format=yuv420p',
             '-c:v', 'libx264', '-preset', 'veryfast', '-profile:v', 'high', '-crf', crf,
             '-maxrate', maxrate, '-bufsize', '16M', '-r', fps, '-g', int(fps) * 2,
             '-keyint_min', fps, '-flags', '+cgop', '-pix_fmt', 'yuv420p', '-color_range', 'tv',
             '-c:a', 'aac', '-b:a', abr, '-ar', 48000, '-ac', 2,
             '-movflags', '+faststart', '-map_metadata', '-1', *extra, dst]
    ff(*args)
    d = json.loads(subprocess.check_output(['ffprobe', '-v', 'error', '-show_format', '-of', 'json', dst]))
    return float(d['format']['duration']), os.path.getsize(dst)

class Reader:
    """File wrapper that records when the last byte was handed to the socket."""
    def __init__(self, path):
        self.f = open(path, 'rb'); self.size = os.path.getsize(path)
        self.sent = 0; self.start = None; self.done = None
    def __len__(self): return self.size
    def read(self, n=-1):
        if self.start is None: self.start = time.monotonic()
        b = self.f.read(n if n and n > 0 else 1 << 20)
        self.sent += len(b)
        if not b and self.done is None: self.done = time.monotonic()
        return b

def new_container(label, extra=None):
    data = {'media_type': 'REELS', 'caption': 'diagnostic container - never published', 'share_to_feed': 'true'}
    data.update(extra or {'upload_type': 'resumable'})
    r = api(f'{ACCOUNT}/media', data)
    log(label, 'create container HTTP', r.status_code, red(r.text)[:600])
    r.raise_for_status()
    j = r.json()
    return str(j['id']), j.get('uri')

def push(label, cid, uri, path=None, file_url=None):
    uri = uri or f'https://rupload.facebook.com/ig-api-upload/v26.0/{cid}'
    h = {'Authorization': 'OAuth ' + TOKEN}
    t = time.monotonic()
    try:
        if file_url:
            h['file_url'] = file_url
            r = requests.post(uri, headers=h, timeout=(20, 240))
            sent = None
        else:
            body = Reader(path)
            h.update({'offset': '0', 'file_size': str(body.size), 'Content-Type': 'application/octet-stream'})
            r = requests.post(uri, headers=h, data=body, timeout=(20, 240))
            sent = (body.done or time.monotonic()) - t
    except requests.RequestException as e:
        log(label, 'upload exception', type(e).__name__, red(e)[:300]); return None
    total = time.monotonic() - t
    log(label, f'upload HTTP {r.status_code}; bytes handed to socket after {sent if sent is None else round(sent,1)}s; response after {total:.1f}s;',
        red(r.text)[:400])
    return r.status_code

def status(cid):
    for fields in ('status_code,status,video_status', 'status_code,status'):
        try: r = api(f'{cid}?fields={fields}')
        except requests.RequestException as e: return f'EXC {type(e).__name__}'
        if r.ok:
            j = r.json(); j.pop('id', None); return json.dumps(j, sort_keys=True)
    return f'HTTP {r.status_code} {red(r.text)[:200]}'

def main():
    src = sys.argv[1]
    work = Path('diagwork'); work.mkdir(exist_ok=True)
    which = set(os.environ.get('VARIANTS', 'A1,A2,B,C,D,E').split(','))
    log('source', src, os.path.getsize(src), 'bytes')
    files = {}
    files['A'] = str(work / 'A.mp4'); log('A baseline 1080x1920 crf21:', encode(src, files['A']))
    files['B'] = str(work / 'B.mp4'); log('B 720x1280 crf23:', encode(src, files['B'], w=720, h=1280, crf=23, maxrate='4M', abr='96k'))
    files['C'] = str(work / 'C.mp4'); log('C baseline, first 25s only:', encode(src, files['C'], seconds=25))

    public = None
    if which & {'D', 'E'}:
        pub = work / 'pub' / secrets.token_urlsafe(12); pub.mkdir(parents=True)
        os.link(files['A'], pub / 'reel.mp4') if hasattr(os, 'link') else None
        srv_log = open(work / 'server.log', 'w')
        subprocess.Popen([sys.executable, '-m', 'RangeHTTPServer', '8080', '--bind', '127.0.0.1'],
                         cwd=work / 'pub', stdout=srv_log, stderr=subprocess.STDOUT)
        tun_log = work / 'tunnel.log'
        subprocess.Popen(['./cloudflared', 'tunnel', '--url', 'http://127.0.0.1:8080', '--no-autoupdate'],
                         stdout=open(tun_log, 'w'), stderr=subprocess.STDOUT)
        host = None
        for _ in range(60):
            time.sleep(1)
            m = re.search(r'https://[a-z0-9-]+\.trycloudflare\.com', tun_log.read_text(errors='replace'))
            if m: host = m.group(0); break
        log('tunnel host found:', bool(host))
        if host:
            public = f'{host}/{pub.name}/reel.mp4'
            for i in range(30):
                try:
                    r = requests.get(public, headers={'Range': 'bytes=0-99'}, timeout=10)
                    log('tunnel self-check HTTP', r.status_code, r.headers.get('content-type'), r.headers.get('content-range'))
                    if r.status_code in (200, 206): break
                except requests.RequestException as e:
                    log('tunnel self-check', type(e).__name__)
                time.sleep(2)
            else: public = None

    tracked = {}   # label -> dict(cid, uri, file, state)
    def start(label, file=None, extra=None, file_url=None):
        try: cid, uri = new_container(label, extra)
        except Exception as e:
            log(label, 'container creation failed', type(e).__name__); return
        code = None
        if extra is None:
            code = push(label, cid, uri, path=file, file_url=file_url)
        tracked[label] = {'cid': cid, 'uri': uri, 'file': file, 'code': code, 'born': time.monotonic(), 'last': None, 'final': None, 'retried': False}

    if 'A1' in which: start('A1 baseline (wait only)', files['A'])
    if 'B' in which: start('B 720p', files['B'])
    if 'C' in which: start('C 25s cut', files['C'])
    if 'A2' in which: start('A2 baseline (re-upload if stuck)', files['A'])
    if public and 'D' in which: start('D video_url via tunnel', extra={'video_url': public})
    if public and 'E' in which: start('E resumable file_url via tunnel', file_url=public)

    deadline = time.monotonic() + float(os.environ.get('POLL_MINUTES', '11')) * 60
    while time.monotonic() < deadline and any(v['final'] is None for v in tracked.values()):
        for label, v in tracked.items():
            if v['final'] is not None: continue
            s = status(v['cid'])
            if s != v['last']:
                log(label, f"(+{time.monotonic()-v['born']:.0f}s since upload)", s); v['last'] = s
            if '"FINISHED"' in s or '"ERROR"' in s or '"EXPIRED"' in s:
                v['final'] = s; v['took'] = time.monotonic() - v['born']
            elif label.startswith('A2') and not v['retried'] and time.monotonic() - v['born'] > 120:
                v['retried'] = True
                log(label, 're-uploading the same file to the SAME container')
                push(label + ' retry', v['cid'], v['uri'], path=v['file'])
        time.sleep(10)
    log('================ SUMMARY ================')
    for label, v in tracked.items():
        log(label, '| upload HTTP', v['code'], '| final:', v['final'] or ('still ' + str(v['last'])), '| seconds to final:', round(v.get('took', -1)))
    if (work / 'server.log').exists():
        lines = (work / 'server.log').read_text(errors='replace').splitlines()
        log('local file server saw', len(lines), 'requests; sample:')
        for line in lines[:25]: print('   ', line[:220], flush=True)

if __name__ == '__main__':
    main()
