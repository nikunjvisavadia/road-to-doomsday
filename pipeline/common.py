"""Shared helpers: config, episodes, logging, the publication journal and schedule maths."""
import hashlib
import json
import os
import subprocess
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
STATE = ROOT / 'publication_state.json'
STORE = ROOT / 'store'
SECRET_ENV = ('GEMINI_API_KEY', 'CF_TOKEN', 'CF_ACCOUNT', 'IG_TOKEN', 'IG_ID', 'GH_TOKEN')


GEMINI_MODELS = ('gemini-3.1-flash-lite', 'gemini-3.5-flash-lite', 'gemini-flash-lite-latest')


class Pause(Exception):
    """Nothing more can be done until `until` (for example a daily quota reset)."""

    def __init__(self, message, until):
        super().__init__(message)
        self.until = until


def now_utc():
    return datetime.now(timezone.utc)


def parse_ts(value):
    dt = datetime.fromisoformat(str(value).replace('Z', '+00:00'))
    return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)


def redact(text):
    text = str(text)
    for name in SECRET_ENV:
        value = os.environ.get(name)
        if value and len(value) >= 6:
            text = text.replace(value, f'[{name}]')
    return text


def log(*parts):
    text = redact(' '.join(str(p) for p in parts))
    try:
        print(text, flush=True)
    except UnicodeEncodeError:       # a console that cannot show emoji must never stop a run
        print(text.encode('ascii', 'replace').decode('ascii'), flush=True)


def config():
    return json.loads((ROOT / 'config.json').read_text(encoding='utf-8'))


def episodes():
    return json.loads((ROOT / 'episodes.json').read_text(encoding='utf-8-sig'))


def episode(part):
    for record in episodes():
        if record['part'] == part:
            return record
    raise KeyError(f'Part {part} is not in episodes.json')


def narration_hash(record):
    return hashlib.sha256(record['narration'].encode('utf-8')).hexdigest()


def part_dir(part):
    return STORE / f'part_{part:03d}'


# ---------------------------------------------------------------- schedule

def interval_minutes(cfg, now, parts_left):
    """Gap to the next post. Normally the target (90 min); shorter only when that is the
    only way to still publish every remaining part before the deadline."""
    target = float(cfg['target_interval_minutes'])
    if parts_left <= 0:
        return target
    minutes_left = (parse_ts(cfg['deadline_utc']) - now).total_seconds() / 60
    fit = minutes_left / parts_left
    return max(float(cfg['min_interval_minutes']), min(target, fit))


def scene_count(cfg, interval):
    """Ten images per reel at the normal pace; fewer when posting faster so the free daily
    image allowance still covers every reel of the day."""
    per_day = 1440 / max(1.0, interval)
    fit = int(cfg['daily_image_budget'] // per_day)
    return max(int(cfg['min_scenes']), min(int(cfg['scenes']), fit))


def due_time(state):
    """When the next part may be published."""
    schedule = state.get('schedule') or {}
    if schedule.get('next_due_at'):
        return parse_ts(schedule['next_due_at'])
    previous = state['published'].get(str(state['next_part'] - 1), {})
    if previous.get('published_at'):
        return parse_ts(previous['published_at']) + timedelta(minutes=90)
    return now_utc()


# ---------------------------------------------------------------- journal

def load_state():
    return json.loads(STATE.read_text(encoding='utf-8'))


def git(*args, check=True):
    return subprocess.run(['git', *args], cwd=ROOT, check=check, capture_output=True, text=True)


def save_state(state, message):
    """Write the journal and push it. Retries with a rebase if main moved meanwhile."""
    STATE.write_text(json.dumps(state, indent=2) + '\n', encoding='utf-8')
    if os.environ.get('DRY_RUN') == 'true' or not os.environ.get('GITHUB_ACTIONS'):
        log('Journal written locally (not pushed):', message)
        return
    git('add', str(STATE.name))
    if git('diff', '--cached', '--quiet', check=False).returncode == 0:
        return
    git('commit', '-m', message)
    for attempt in range(6):
        if git('push', 'origin', 'HEAD:main', check=False).returncode == 0:
            log('Journal pushed:', message)
            return
        time.sleep(2 + attempt * 2)
        git('pull', '--rebase', '--autostash', 'origin', 'main', check=False)
    raise RuntimeError('Could not push the publication journal after several attempts')


def github_output(**values):
    path = os.environ.get('GITHUB_OUTPUT')
    if not path:
        return
    with open(path, 'a', encoding='utf-8') as handle:
        for key, value in values.items():
            handle.write(f'{key}={value}\n')


def summary(line):
    path = os.environ.get('GITHUB_STEP_SUMMARY')
    if path:
        with open(path, 'a', encoding='utf-8') as handle:
            handle.write(redact(line) + '\n')
