"""Diagnostic only: which AI providers / models actually work with the configured keys."""
import os, io, json, time, base64, urllib.parse
from pathlib import Path
import requests
from PIL import Image

OUT = Path('diagimg'); OUT.mkdir(exist_ok=True)
GEM = os.environ.get('GEMINI_API_KEY', ''); CF = os.environ.get('CF_TOKEN', ''); ACC = os.environ.get('CF_ACCOUNT', '')
IG = os.environ.get('IG_TOKEN', ''); IGID = os.environ.get('IG_ID', '')
PROMPT = ('Ultron, a towering silver humanoid robot with glowing crimson eyes, standing in a dim abandoned '
          'industrial hall holding a small ingot of blue-silver vibranium, cinematic photorealistic concept art, '
          'dramatic rim lighting, vertical 9:16 portrait composition, no text, no watermark')

def red(s):
    s = str(s)
    for v in (GEM, CF, ACC, IG, IGID):
        if v: s = s.replace(v, '[REDACTED]')
    return s

def save(name, raw):
    try:
        with Image.open(io.BytesIO(raw)) as im:
            im.load(); size = im.size
            im.convert('RGB').save(OUT / f'{name}.jpg', quality=88)
        return f'image {size[0]}x{size[1]}'
    except Exception as e:
        return f'not an image ({type(e).__name__}); first bytes {raw[:120]!r}'

print('================ GEMINI ================', flush=True)
try:
    r = requests.get('https://generativelanguage.googleapis.com/v1beta/models?pageSize=200', headers={'x-goog-api-key': GEM}, timeout=30)
    print('list models HTTP', r.status_code)
    names = [m['name'].split('/')[-1] for m in r.json().get('models', []) if 'generateContent' in m.get('supportedGenerationMethods', [])]
    print('generateContent models:', ', '.join(names))
except Exception as e:
    print('list failed', type(e).__name__); names = []
candidates = ['gemini-3.1-flash-lite', 'gemini-3.5-flash-lite', 'gemini-3.5-flash', 'gemini-3-flash', 'gemini-2.5-flash-lite', 'gemini-2.5-flash', 'gemini-flash-lite-latest', 'gemini-flash-latest']
for m in candidates:
    t = time.monotonic()
    try:
        r = requests.post(f'https://generativelanguage.googleapis.com/v1beta/models/{m}:generateContent', headers={'x-goog-api-key': GEM},
                          json={'contents': [{'parts': [{'text': 'Return JSON {"ok":true}'}]}], 'generationConfig': {'responseMimeType': 'application/json'}}, timeout=40)
        body = r.text[:160].replace('\n', ' ') if not r.ok else 'ok'
        print(f'{m}: HTTP {r.status_code} in {time.monotonic()-t:.1f}s {red(body)}', flush=True)
    except Exception as e:
        print(f'{m}: {type(e).__name__}', flush=True)

print('================ CLOUDFLARE WORKERS AI ================', flush=True)
H = {'Authorization': 'Bearer ' + CF}
try:
    r = requests.get(f'https://api.cloudflare.com/client/v4/accounts/{ACC}/ai/models/search?task=Text-to-Image&per_page=100', headers=H, timeout=30)
    print('model search HTTP', r.status_code)
    for m in r.json().get('result', []):
        props = {p.get('property_id'): p.get('value') for p in m.get('properties', [])}
        print('  ', m.get('name'), '| beta:', props.get('beta'), '| price:', json.dumps(props.get('price'))[:200])
except Exception as e:
    print('model search failed', type(e).__name__)

def cf(name, model, payload, multipart=False):
    t = time.monotonic()
    try:
        url = f'https://api.cloudflare.com/client/v4/accounts/{ACC}/ai/run/{model}'
        if multipart:
            r = requests.post(url, headers=H, files={k: (None, str(v)) for k, v in payload.items()}, timeout=120)
        else:
            r = requests.post(url, headers=H, json=payload, timeout=120)
        el = time.monotonic() - t
        ct = r.headers.get('content-type', '')
        if not r.ok:
            print(f'{name}: HTTP {r.status_code} in {el:.1f}s {red(r.text)[:300]}', flush=True); return
        if 'json' in ct:
            j = r.json(); res = j.get('result', j)
            img = res.get('image') if isinstance(res, dict) else None
            if img: print(f'{name}: OK in {el:.1f}s {save(name, base64.b64decode(img))}', flush=True)
            else: print(f'{name}: JSON without image in {el:.1f}s {red(json.dumps(j))[:300]}', flush=True)
        else:
            print(f'{name}: OK in {el:.1f}s ({ct}) {save(name, r.content)}', flush=True)
    except Exception as e:
        print(f'{name}: {type(e).__name__} {red(e)[:200]}', flush=True)

cf('flux_schnell_default', '@cf/black-forest-labs/flux-1-schnell', {'prompt': PROMPT, 'steps': 4})
cf('flux_schnell_8steps', '@cf/black-forest-labs/flux-1-schnell', {'prompt': PROMPT, 'steps': 8})
cf('flux_schnell_portrait', '@cf/black-forest-labs/flux-1-schnell', {'prompt': PROMPT, 'steps': 4, 'width': 768, 'height': 1344})
cf('sdxl_lightning_portrait', '@cf/bytedance/stable-diffusion-xl-lightning', {'prompt': PROMPT, 'width': 768, 'height': 1344, 'num_steps': 8})
cf('dreamshaper_portrait', '@cf/lykon/dreamshaper-8-lcm', {'prompt': PROMPT, 'width': 576, 'height': 1024})
cf('sdxl_base_portrait', '@cf/stabilityai/stable-diffusion-xl-base-1.0', {'prompt': PROMPT, 'width': 768, 'height': 1344})
cf('lucid_origin_portrait', '@cf/leonardo/lucid-origin', {'prompt': PROMPT, 'width': 768, 'height': 1344})
cf('phoenix_portrait', '@cf/leonardo/phoenix-1.0', {'prompt': PROMPT, 'width': 768, 'height': 1344})
cf('flux2_klein4b_portrait', '@cf/black-forest-labs/flux-2-klein-4b', {'prompt': PROMPT, 'width': 768, 'height': 1344}, multipart=True)
cf('flux2_klein9b_portrait', '@cf/black-forest-labs/flux-2-klein-9b', {'prompt': PROMPT, 'width': 768, 'height': 1344}, multipart=True)

print('================ POLLINATIONS (no key) ================', flush=True)
for model in ('flux', 'turbo'):
    t = time.monotonic()
    try:
        r = requests.get('https://image.pollinations.ai/prompt/' + urllib.parse.quote(PROMPT) + f'?width=768&height=1344&model={model}&nologo=true&seed=7', timeout=120)
        print(f'pollinations {model}: HTTP {r.status_code} in {time.monotonic()-t:.1f}s', save(f'pollinations_{model}', r.content) if r.ok else red(r.text)[:200], flush=True)
    except Exception as e:
        print(f'pollinations {model}: {type(e).__name__}', flush=True)

print('================ INSTAGRAM ACCOUNT ================', flush=True)
B = 'https://graph.facebook.com/v26.0'
def ig(path):
    try:
        r = requests.get(B + '/' + path, headers={'Authorization': 'Bearer ' + IG}, timeout=60)
        return r.status_code, r.json()
    except Exception as e:
        return 0, {'exception': type(e).__name__}
code, j = ig(f'{IGID}/content_publishing_limit?fields=quota_usage,config')
print('content_publishing_limit HTTP', code, red(json.dumps(j))[:400])
code, j = ig(f'{IGID}?fields=username,media_count,followers_count')
print('profile HTTP', code, json.dumps({k: j.get(k) for k in ('username', 'media_count', 'followers_count')}))
code, j = ig(f'{IGID}/media?fields=id,caption,timestamp,media_product_type&limit=8')
for x in (j.get('data', []) if isinstance(j, dict) else []):
    print('  ', x.get('timestamp'), x.get('media_product_type'), (x.get('caption') or '')[:60].replace('\n', ' '))
