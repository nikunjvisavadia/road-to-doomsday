"""Rehearsal of the real upload code (pipeline/instagram.py).

Creates containers and stops: nothing is ever published. Unpublished containers expire on
their own after 24 hours.
"""
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from pipeline.common import config, log          # noqa: E402
from pipeline.instagram import Instagram         # noqa: E402

video = Path(sys.argv[1])
caption = 'Diagnostic upload - this container is never published'
ig = Instagram(config())
ig.verify_account()
log(f'Account verified; test file is {video.stat().st_size / 1e6:.1f} MB')
results = {}

started = time.monotonic()
try:
    cid = ig.ready_container(video, caption)
    results['normal plan (link first)'] = f'{ig.status(cid)[0]} after {time.monotonic() - started:.0f}s'
except Exception as exc:
    results['normal plan (link first)'] = f'FAILED: {str(exc)[:200]}'

started = time.monotonic()
try:
    cid = ig.upload_direct(video, caption, 150)
    results['direct route'] = f'{ig.status(cid)[0] if cid else "not ready"} after {time.monotonic() - started:.0f}s'
except Exception as exc:
    results['direct route'] = f'FAILED: {str(exc)[:200]}'

for name, outcome in results.items():
    log(f'REHEARSAL {name}: {outcome}')
sys.exit(0 if all(v.startswith('FINISHED') for v in results.values()) else 1)
