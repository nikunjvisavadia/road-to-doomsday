"""Autopilot entry point.

  python -m pipeline.main plan   -> cheap decision: is there anything to do right now?
  python -m pipeline.main run    -> prepare the due part if needed, publish it when its slot
                                    opens, then prepare the following part for the next slot.
"""
import json
import os
import shutil
import subprocess
import sys
import time
import traceback
from datetime import timedelta

from .common import (Pause, config, due_time, episode, github_output, interval_minutes, load_state, log,
                     narration_hash, now_utc, parse_ts, part_dir, save_state, scene_count, summary)

LOOKAHEAD = timedelta(minutes=8)    # start uploading this long before the slot opens
RENDERER_VERSION = '9.1'            # bump to rebuild reels that were prepared by older code


def video_path(part):
    return part_dir(part) / f'Part_{part:03d}.mp4'


def is_ready(part):
    """A finished, current reel for this part is on disk."""
    d = part_dir(part)
    try:
        report = json.loads((d / 'report.json').read_text(encoding='utf-8'))
        return (report.get('part') == part and report.get('renderer_version') == RENDERER_VERSION
                and report.get('narration_sha256') == narration_hash(episode(part))
                and video_path(part).stat().st_size == report.get('bytes') and (d / 'caption.txt').exists())
    except (OSError, ValueError, KeyError):
        return False


def write_caption(part, cfg, report):
    """Writes caption.txt and notes in the report which caption format it is."""
    from . import captions
    caption, source = captions.build(episode(part), cfg)
    (part_dir(part) / 'caption.txt').write_text(caption, encoding='utf-8')
    report['caption_version'], report['caption_source'] = captions.VERSION, source
    return report


def refresh_caption(part, cfg):
    """A reel prepared before the caption format changed keeps its video and gets a new caption."""
    from . import captions
    path = part_dir(part) / 'report.json'
    report = json.loads(path.read_text(encoding='utf-8'))
    if report.get('caption_version') != captions.VERSION:
        path.write_text(json.dumps(write_caption(part, cfg, report), indent=2), encoding='utf-8')
        log(f'Part {part}: caption rewritten in the current format ({report["caption_source"]})')


def prepare(part, cfg, interval):
    """Images + voice + video for one part. Safe to call again after a failure: finished
    images are reused and only the missing work is done."""
    if is_ready(part):
        log(f'Part {part}: reel already prepared')
        return False
    from . import render, visuals
    started = time.monotonic()
    record = episode(part)
    d = part_dir(part)
    d.mkdir(parents=True, exist_ok=True)
    for stale in (d / 'report.json', video_path(part)):
        stale.unlink(missing_ok=True)
    log(f'=== Preparing Part {part}: {record["title"]} ===')
    scenes = visuals.build(record, d / 'work', scene_count(cfg, interval), cfg.get('max_quota_pause_hours', 0))
    report = render.render(part, record['title'], record['narration'], scenes, d / 'tmp', video_path(part), cfg)
    report['narration_sha256'] = narration_hash(record)
    report['image_providers'] = json.loads((d / 'work' / 'visuals.json').read_text(encoding='utf-8')).get('providers', {})
    (d / 'report.json').write_text(json.dumps(write_caption(part, cfg, report), indent=2), encoding='utf-8')
    shutil.rmtree(d / 'tmp', ignore_errors=True)
    for image in (d / 'work').glob('scene_*.jpg'):
        image.unlink()
    log(f'Part {part} prepared in {time.monotonic() - started:.0f}s: {report["duration_seconds"]}s reel')
    summary(f'- Prepared **Part {part}** — {report["duration_seconds"]}s, {report["scenes"]} scenes')
    return True


def cache_ready(part):
    """Ask GitHub whether a finished reel for this part is already cached (no download)."""
    try:
        out = subprocess.run(['gh', 'cache', 'list', '--key', f'rtd9-part-{part:03d}-ready-', '--limit', '1', '--json', 'key'],
                             capture_output=True, text=True, timeout=30, check=True).stdout
        return bool(json.loads(out or '[]'))
    except Exception:
        return False   # unknown -> let the run decide


def plan():
    cfg, state = config(), load_state()
    part = state['next_part']
    total = cfg['total_parts']
    if part > total:
        log('Campaign complete: nothing to do')
        github_output(work='false', part='', next='')
        return 0
    due = due_time(state)
    now = now_utc()
    not_before = (state.get('schedule') or {}).get('not_before')
    paused = bool(not_before) and now < parse_ts(not_before)
    due_soon = due - now <= LOOKAHEAD
    following = part + 1 if part < total else None
    manual = os.environ.get('GITHUB_EVENT_NAME') == 'workflow_dispatch'
    work = not paused and (due_soon or not cache_ready(part)) or (manual and os.environ.get('FORCE') == 'true')
    log(f'Next part {part}; slot opens {due.isoformat()} (in {(due - now).total_seconds() / 60:.1f} min); '
        f'paused={paused}; work to do={bool(work)}')
    github_output(work=str(bool(work)).lower(), part=f'{part:03d}', next=f'{following:03d}' if following else '')
    return 0


def run():
    from .instagram import Instagram
    cfg, state = config(), load_state()
    total = cfg['total_parts']
    publish_allowed = os.environ.get('AUTO_PUBLISH') == 'true' and os.environ.get('MODE', 'auto') == 'auto'
    log(f'Trigger: {os.environ.get("GITHUB_EVENT_NAME")}; reason: {os.environ.get("REASON", "-")}; publishing allowed: {publish_allowed}')
    if os.environ.get('TOKEN_EXPIRES'):
        log('Scheduler GitHub token expires:', os.environ['TOKEN_EXPIRES'])

    ig = Instagram(cfg)
    if publish_allowed:
        ig.verify_account()
        state = ig.reconcile(state)
    part = state['next_part']
    if part > total:
        log('Campaign complete')
        return 0

    failures = []
    saved = {}

    def mark(p):
        """Remember that this part's folder changed in this run and should be cached."""
        saved[p] = 'ready' if is_ready(p) else ('partial' if part_dir(p).exists() and any(part_dir(p).rglob('*')) else '')

    def pause(exc):
        log('PAUSE:', exc)
        state.setdefault('schedule', {})['not_before'] = exc.until.isoformat()
        save_state(state, f'Pause until {exc.until.isoformat()}: {exc}')
        summary(f'- Paused until {exc.until.isoformat()}: {exc}')

    interval = interval_minutes(cfg, now_utc(), total - part + 1)
    fresh = not is_ready(part)
    try:
        prepare(part, cfg, interval)
    except Pause as exc:
        mark(part)
        _outputs(part, saved, published=False)
        pause(exc)
        return 0
    except Exception:
        traceback.print_exc()
        mark(part)
        _outputs(part, saved, published=False)
        log(f'Part {part} could not be prepared in this run; the scheduler will try again shortly')
        return 1
    if fresh:
        mark(part)

    published = False
    due = due_time(state)
    if not publish_allowed:
        log('Publishing is switched off for this run (prepare only)')
    elif due - now_utc() > LOOKAHEAD:
        log(f'Part {part} is ready; its slot opens at {due.isoformat()}')
    else:
        try:
            refresh_caption(part, cfg)
        except Exception:
            traceback.print_exc()      # the caption already on disk is still valid
        try:
            caption = (part_dir(part) / 'caption.txt').read_text(encoding='utf-8')
            log('Caption for this post:' + chr(10) + caption)
            state = ig.publish(part, video_path(part), caption, state, due)
            published = True
            saved[part] = ''          # no need to keep the cache of a published part
        except Exception:
            traceback.print_exc()
            failures.append(f'publish Part {part}')

    following = part + 1
    if published and following <= total and not is_ready(following):
        try:
            prepare(following, cfg, interval_minutes(cfg, now_utc(), total - following + 1))
        except Pause as exc:
            pause(exc)
        except Exception:
            traceback.print_exc()
            failures.append(f'prepare Part {following}')
        mark(following)
    _outputs(part, saved, published)
    if failures:
        log('This run did not finish:', ', '.join(failures), '- the scheduler retries automatically')
        return 1
    return 0


def _outputs(part, saved, published):
    github_output(published=str(published).lower(),
                  save_part=saved.get(part, ''), save_next=saved.get(part + 1, ''))


if __name__ == '__main__':
    command = sys.argv[1] if len(sys.argv) > 1 else 'run'
    sys.exit({'plan': plan, 'run': run}[command]())
