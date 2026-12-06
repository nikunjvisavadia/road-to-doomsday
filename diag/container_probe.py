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

for name, method, wait in (('direct route', ig.upload_direct, 150), ('link route', ig.upload_by_link, 240)):
    started = time.monotonic()
    try:
        cid = method(video, caption, wait)
        results[name] = f'{ig.status(cid)[0] if cid else "not ready"} after {time.monotonic() - started:.0f}s'
    except Exception as exc:
        results[name] = f'FAILED: {type(exc).__name__}: {str(exc)[:600]}'

for name, outcome in results.items():
    log(f'REHEARSAL {name}: {outcome}')
sys.exit(0 if all(v.startswith('FINISHED') for v in results.values()) else 1)
