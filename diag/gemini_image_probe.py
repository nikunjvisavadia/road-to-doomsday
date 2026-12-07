"""Diagnostic only: can the configured Gemini key make pictures, and on which tier?
Makes at most three test pictures. Nothing is published."""
import base64
import io
import json
import os
import sys
import time
from pathlib import Path

import requests
from PIL import Image

KEY = os.environ.get('GEMINI_API_KEY', '')
OUT = Path('diagimg'); OUT.mkdir(exist_ok=True)
PROMPT = ('Ultron, a towering silver humanoid robot with glowing crimson eyes, standing in a dim abandoned '
          'industrial hall holding a small ingot of blue-silver vibranium. Cinematic photorealistic fan concept art, '
          'dramatic rim lighting, main subject centred in a tall vertical composition, no text, no logo, no watermark.')
MODELS = (sys.argv[1].split(',') if len(sys.argv) > 1 and sys.argv[1] else
          ['gemini-3.1-flash-lite-image', 'gemini-3.1-flash-image', 'gemini-2.5-flash-image'])


def red(s):
    return str(s).replace(KEY, '[REDACTED]') if KEY else str(s)


made = 0
for model in MODELS:
    for cfg_name, gen in (('9:16', {'responseModalities': ['IMAGE'], 'imageConfig': {'aspectRatio': '9:16'}}),
                          ('plain', {'responseModalities': ['TEXT', 'IMAGE']})):
        t = time.monotonic()
        try:
            r = requests.post(f'https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent',
                              headers={'x-goog-api-key': KEY},
                              json={'contents': [{'parts': [{'text': PROMPT}]}], 'generationConfig': gen}, timeout=120)
        except Exception as e:
            print(f'{model} [{cfg_name}]: {type(e).__name__}', flush=True)
            break
        el = time.monotonic() - t
        if not r.ok:
            text = red(r.text).replace('\n', ' ')
            print(f'{model} [{cfg_name}]: HTTP {r.status_code} in {el:.1f}s {text[:900]}', flush=True)
            if r.status_code == 400 and cfg_name == '9:16':
                continue          # maybe the image settings are spelled differently: try the plain form
            break
        j = r.json()
        cand = (j.get('candidates') or [{}])[0]
        parts = cand.get('content', {}).get('parts', [])
        img = next((p['inlineData'] for p in parts if isinstance(p, dict) and p.get('inlineData')), None)
        usage = j.get('usageMetadata', {})
        if img:
            raw = base64.b64decode(img['data'])
            with Image.open(io.BytesIO(raw)) as im:
                im.load()
                im.convert('RGB').save(OUT / f'{model}_{cfg_name.replace(":", "x")}.jpg', quality=90)
                print(f'{model} [{cfg_name}]: OK in {el:.1f}s image {im.size[0]}x{im.size[1]} {img.get("mimeType")} '
                      f'{len(raw) // 1024} KB; usage {json.dumps(usage)[:300]}', flush=True)
            made += 1
        else:
            print(f'{model} [{cfg_name}]: no image in {el:.1f}s finish={cand.get("finishReason")} '
                  f'feedback={json.dumps(j.get("promptFeedback"))[:200]} text={red(json.dumps(parts))[:300]}', flush=True)
        break
    if made >= 3:
        break
print('pictures made:', made)
