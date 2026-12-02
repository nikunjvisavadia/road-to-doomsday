"""V7.4.2 recovery: symbolic Scene 5 illustration and moderation stop; compatible V7.3.1 scene cache."""
import os, json, re, hashlib, base64, io, time, random
from datetime import datetime, timezone
from pathlib import Path
from email.utils import parsedate_to_datetime
import requests
from PIL import Image, ImageOps

SCENES = 10
FLUX = '@cf/black-forest-labs/flux-1-schnell'
GEMINI = 'gemini-3.1-flash-lite'
HORDE = 'https://aihorde.net/api/v2'
MODEL = 'Juggernaut XL'
WIDTH, HEIGHT, STEPS, BATCH = 768, 1344, 30, 5
WORK = Path('work')
OUT = Path('output')
QUOTA = Path('.ai-cache/flux-quota.json')
STYLE = 'Cinematic photorealistic fan concept art, realistic anatomy, detailed materials, dramatic lighting, vertical 9:16 portrait composition, no text, logo or watermark.'
NEGATIVE = 'blurry, low quality, bad anatomy, extra limbs, duplicate characters, wrong costume, malformed hands, watermark, signature, letters, subtitles, flat lighting'

class TemporaryProviderError(RuntimeError): pass
class DailyQuota(TemporaryProviderError): pass
class ModerationReviewRequired(RuntimeError): pass

# A different, non-violent visual concept: no depiction of a person or harm.
PART23_SCENE5 = ("An original cinematic still life symbolizing an early discovery of magic: "
    "a small closed red journal on a wooden desk beside a softly glowing crimson orb, "
    "delicate red light particles, warm lamplight, peaceful mysterious atmosphere. "
    "Objects only, no people, no weapons, no injury. Vertical composition, no text or logos.")

def prompt_digest(prompt):
    return hashlib.sha256(prompt.encode('utf-8')).hexdigest()

def apply_reviewed_visuals(cache, chunks):
    # Keep the original fingerprint and all existing valid images.
    if cache['part'] != 23 or chunks[4] != 'Wanda already had magical potential as a child,':
        return
    if valid_image(WORK/'scene_4.jpg') or os.environ.get('REUSE_ONLY') == 'true':
        return
    if cache['prompts'][4] != PART23_SCENE5:
        cache['prompts'][4] = PART23_SCENE5
        cache.setdefault('visual_revisions', {})['4'] = 'symbolic magic still life v7.4.2'
        atomic_json(WORK/'generation_cache.json', cache)
        print('Part 23 Scene 5: reviewed symbolic visual concept applied', flush=True)

def require_review_if_blocked(cache, missing):
    blocked = cache.get('moderation_review', {})
    scenes = [i+1 for i in missing if blocked.get(str(i)) == prompt_digest(cache['prompts'][i])]
    if scenes:
        raise ModerationReviewRequired(f'Scenes {scenes}: previously moderated visual concept; manual visual review required. No image provider requests made.')


def utc_day(): return datetime.now(timezone.utc).date().isoformat()

def atomic_json(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix('.tmp')
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding='utf-8')
    tmp.replace(path)

def redact(s):
    for name in ('GEMINI_API_KEY','CF_TOKEN','CF_ACCOUNT','AI_HORDE_API_KEY','IG_TOKEN','GH_TOKEN'):
        value = os.environ.get(name)
        if value: s = s.replace(value, '[REDACTED]')
    return s

def retry_delay(value):
    try: return max(0, float(value))
    except (ValueError, TypeError):
        try:
            t = parsedate_to_datetime(value)
            return max(0, (t - datetime.now(timezone.utc)).total_seconds())
        except (ValueError, TypeError, OverflowError): return 0

def is_quota(response):
    try:
        errors = response.json().get('errors', [])
        codes = {str(e.get('code')) for e in errors if isinstance(e, dict)}
    except (ValueError, AttributeError, TypeError): codes = set()
    text = response.text.lower()
    return response.status_code == 429 and (bool(codes & {'3036','4006'}) or 'daily free allocation' in text)

def post(provider, url, attempts=3, **kwargs):
    for n in range(attempts):
        try:
            r = requests.post(url, **kwargs)
        except (requests.Timeout, requests.ConnectionError) as exc:
            reason = type(exc).__name__; retry = 0
        else:
            if r.ok: return r
            print(f'[{provider}] HTTP {r.status_code}: {redact(r.text[:1200])}', flush=True)
            if provider == 'FLUX' and is_quota(r):
                atomic_json(QUOTA, {'utc_day': utc_day(), 'reason': 'daily free allocation exhausted'})
                raise DailyQuota('FLUX daily quota exhausted')
            if r.status_code not in (429,500,502,503,504):
                raise RuntimeError(f'{provider}: non-retryable HTTP {r.status_code}')
            reason = f'HTTP {r.status_code}'; retry = retry_delay(r.headers.get('Retry-After',''))
        if n == attempts-1 or retry > 90:
            raise TemporaryProviderError(f'{provider}: {reason}; bounded retry exhausted')
        delay = max(5 * 2**n, retry) + random.random()
        print(f'[{provider}] {reason}; retry in {delay:.1f}s', flush=True)
        time.sleep(delay)
    raise TemporaryProviderError(provider)

def load_episode(part):
    records = json.loads(Path('episodes.json').read_text(encoding='utf-8-sig'))
    if not isinstance(records,list) or sorted(r['part'] for r in records) != list(range(1,201)):
        raise ValueError('Expected approved episodes 1–200 exactly once')
    if not 1 <= part <= 200: raise ValueError('Part out of range')
    return next(r for r in records if r['part']==part)

def split_narration(text, count=SCENES):
    words=text.split(); n=len(words)
    if n<count: raise ValueError('Narration too short')
    cuts=[0]
    for i in range(1,count):
        ideal=round(n*i/count)
        lo=max(cuts[-1]+1,ideal-2); hi=min(n-(count-i),ideal+2)
        cuts.append(min(range(lo,hi+1),key=lambda j:(abs(j-ideal)+(0 if re.search(r'[.!?,;:]$',words[j-1]) else 2),abs(j-ideal))))
    cuts.append(n)
    result=[' '.join(words[a:b]) for a,b in zip(cuts,cuts[1:])]
    assert ' '.join(result)==' '.join(text.split())
    return result

def valid_image(path):
    try:
        with Image.open(path) as im:
            im.verify()
        with Image.open(path) as im:
            im.load()
            return im.size == (1080,1920)
    except (OSError,ValueError): return False

def store_image(raw, path, expected=None):
    tmp = path.with_suffix('.tmp')
    try:
        with Image.open(io.BytesIO(raw)) as im:
            im.load()
            if expected and im.size != expected:
                raise ValueError(f'Native image size {im.size} != {expected}')
            if min(im.size) < 256: raise ValueError('Image too small')
            ImageOps.fit(im.convert('RGB'), (1080,1920), method=Image.Resampling.LANCZOS).save(tmp,format='JPEG',quality=95,subsampling=0)
        if not valid_image(tmp): raise ValueError('Invalid output image')
        tmp.replace(path)
    finally: tmp.unlink(missing_ok=True)

def prompts_for(record, chunks):
    instruction = ('You are the visual director for an unofficial Marvel film recap. The narration is immutable. '
        'Return JSON with only image_prompts: exactly ten nonempty strings, one per numbered segment in order. '
        'Use original cinematic fan illustrations, movie-era accurate character appearance, costumes, props and settings. '
        'Explicitly describe signature weapons, faces, skin, armor and actions when relevant; distinguish opponents by appearance and position. '
        'Do not introduce events, costumes or weapons from later films. Vary wide shots, action shots, closeups and environments; '
        'avoid ten generic standing portraits. For an abstract or teaser segment use relevant atmospheric imagery. '
        'When a specific prop is important, describe its physical form and explicitly exclude conflicting props (e.g. a rectangular short-handled hammer, not a sword). '
        'Use the named character and concrete visual traits; never swap opposing characters or depict unrelated characters. '
        'For the 2008 Incredible Hulk only when relevant: Emil Blonsky is human before transformation; Abomination is a hairless olive/tan mutant with bony ridges and exposed spine-like protrusions, not a green human in armor. '
        'Distinguish Hulk by green skin, dark hair and torn trousers. Do not show them together unless the segment calls for it. '
        'Vertical composition, no text or watermarks. Do not return narration.\n')
    request = instruction + json.dumps({'title':record['title'],'source_titles':record['source_titles'],'segments':chunks},ensure_ascii=False)
    try:
        r=post('Gemini',f'https://generativelanguage.googleapis.com/v1beta/models/{GEMINI}:generateContent',
            headers={'x-goog-api-key':os.environ['GEMINI_API_KEY']},
            json={'contents':[{'parts':[{'text':request}]}],'generationConfig':{'responseMimeType':'application/json'}},timeout=45)
    except TemporaryProviderError:
        # No extra paid model. Deterministic prompts are less specific; label them in the report.
        print('Gemini temporarily unavailable; using script-grounded visual prompt templates',flush=True)
        shots=['wide establishing shot','medium action shot','close-up','low-angle shot','environmental wide shot']
        sources=record['source_titles']
        sources=sources if isinstance(sources,str) else ', '.join(sources)
        return [f"Original fan illustration inspired by {record['title']} ({sources}). Depict only the event or character described here: {s}. {shots[i%len(shots)]}. Match the film era. {STYLE}" for i,s in enumerate(chunks)], 'template'
    text=''.join(p.get('text','') for p in r.json()['candidates'][0]['content']['parts'] if not p.get('thought',False))
    prompts=json.loads(text)['image_prompts']
    if not isinstance(prompts,list) or len(prompts)!=SCENES or any(not isinstance(p,str) or not p.strip() for p in prompts) or len({p.strip().casefold() for p in prompts})!=SCENES:
        raise ValueError('Expected exactly ten image prompts')
    return prompts,'gemini'

def load_cache(record, chunks, part):
    path=WORK/'generation_cache.json'
    fp=hashlib.sha256(json.dumps({'record':record,'version':('7.3' if part==5 else '7.3.1'),'flux_steps':4,'horde':[MODEL,WIDTH,HEIGHT,STEPS]},sort_keys=True,ensure_ascii=False).encode()).hexdigest()
    try:
        cache=json.loads(path.read_text(encoding='utf-8'))
        if cache.get('part')==part and cache.get('fingerprint')==fp and len(cache['prompts'])==SCENES and all(isinstance(p,str) and p.strip() for p in cache['prompts']):
            print('Restored matching prompts and scene cache',flush=True)
            return cache
    except (OSError,ValueError,KeyError,TypeError): pass
    if os.environ.get('REUSE_ONLY')=='true':
        raise RuntimeError('Reuse-only test: compatible prompt cache missing; no AI calls made')
    for image in WORK.glob('scene_*.jpg'): image.unlink()
    path.unlink(missing_ok=True)
    prompts, source=prompts_for(record,chunks)
    cache={'part':part,'fingerprint':fp,'prompts':prompts,'prompt_source':source,'providers':{}}
    atomic_json(path,cache)
    return cache

def mark(cache,i,provider):
    cache.setdefault('providers',{})[str(i)]=provider
    atomic_json(WORK/'generation_cache.json',cache)

def flux_blocked():
    try: return json.loads(QUOTA.read_text())['utc_day']==utc_day()
    except (OSError,ValueError,KeyError,TypeError): return False

def flux_image(prompt,path):
    r=post('FLUX',f"https://api.cloudflare.com/client/v4/accounts/{os.environ['CF_ACCOUNT']}/ai/run/{FLUX}",attempts=2,
        headers={'Authorization':f"Bearer {os.environ['CF_TOKEN']}"},json={'prompt':prompt,'steps':4},timeout=60)
    store_image(base64.b64decode(r.json()['result']['image']),path)

def horde_headers():
    return {'apikey':os.environ.get('AI_HORDE_API_KEY') or '0000000000','Client-Agent':'RoadToDoomsday:1.3','Content-Type':'application/json'}

def horde_available(headers):
    r=requests.get(HORDE+'/status/models',params={'type':'image'},headers=headers,timeout=20)
    r.raise_for_status()
    m=next((m for m in r.json() if m.get('name')==MODEL and m.get('count',0)>0),None)
    if not m: raise TemporaryProviderError('Juggernaut XL has no available worker; retry later')
    print('Juggernaut XL workers:',m['count'],flush=True)

def horde_wave(indices, cache, headers):
    """Submit at most five jobs, poll existing IDs, preserve each completed scene."""
    active={}; failed=[]; moderated=[]; deadline=time.monotonic()+1800
    try:
        for i in indices:
            payload={'prompt':cache['prompts'][i]+' '+STYLE+' ### '+NEGATIVE,'models':[MODEL],
                'params':{'width':WIDTH,'height':HEIGHT,'steps':STEPS,'cfg_scale':7,'sampler_name':'k_dpmpp_2m','karras':True,'seed':str(random.SystemRandom().randrange(1, 2147483647)),'n':1},
                'nsfw':False,'censor_nsfw':True,'r2':True,'shared':False,'slow_workers':True,'allow_downgrade':False}
            try:
                r=requests.post(HORDE+'/generate/async',headers=headers,json=payload,timeout=30)
                if not r.ok:
                    print(f'Horde submission scene {i+1}: HTTP {r.status_code}: {redact(r.text[:1000])}',flush=True)
                    failed.append(i)
                    # Do not hammer shared anonymous account on rejection.
                    if r.status_code in (401,403,429): break
                    continue
                job=r.json()['id']; active[job]=i
                print(f'Horde accepted scene {i+1}; outstanding={len(active)}',flush=True)
            except (requests.RequestException,ValueError,KeyError) as exc:
                failed.append(i); print(f'Horde submission failed scene {i+1}: {type(exc).__name__}',flush=True)
                break # submission result may be ambiguous; no blind duplicate POST
            finally: time.sleep(1.2)
        while active and time.monotonic()<deadline:
            for job,i in list(active.items()):
                if time.monotonic()>=deadline: break
                try:
                    r=requests.get(HORDE+f'/generate/check/{job}',headers=headers,timeout=15)
                    if r.status_code==429:
                        time.sleep(min(60,max(15,retry_delay(r.headers.get('Retry-After',''))))); break
                    r.raise_for_status(); status=r.json()
                    print(f"Horde scene {i+1}: queue={status.get('queue_position')} ETA={status.get('wait_time')} done={status.get('done')}",flush=True)
                    if status.get('faulted'):
                        print(f'Horde faulted scene {i+1}: provider reported faulted job',flush=True)
                        failed.append(i); active.pop(job); continue
                    if not status.get('done'): continue
                    r=requests.get(HORDE+f'/generate/status/{job}',headers=headers,timeout=30); r.raise_for_status()
                    generations=r.json().get('generations',[])
                    if not generations: raise ValueError('No generation')
                    g=generations[0]
                    if g.get('censored') or g.get('state') == 'censored':
                        cache.setdefault('moderation_review', {})[str(i)] = prompt_digest(cache['prompts'][i])
                        atomic_json(WORK/'generation_cache.json',cache)
                        moderated.append(i)
                        raise ValueError('Provider censored the image; manual visual review required')
                    if g.get('model') != MODEL:
                        raise ValueError(f"Unexpected model: {g.get('model')!r}; expected {MODEL}")
                    if g.get('state') not in (None,'ok'):
                        raise ValueError(f"Invalid generation state: {g.get('state')!r}")
                    img=g.get('img')
                    if not isinstance(img,str) or not img.strip():
                        raise ValueError('Missing or invalid image field')
                    if img.startswith('https://'):
                        download=requests.get(img,timeout=30); download.raise_for_status(); raw=download.content
                    else: raw=base64.b64decode(img)
                    store_image(raw,WORK/f'scene_{i}.jpg',expected=(WIDTH,HEIGHT))
                    mark(cache,i,MODEL); active.pop(job)
                    print(f'Horde completed scene {i+1}',flush=True)
                except requests.RequestException as exc:
                    print(f'Horde polling scene {i+1}: {type(exc).__name__}; retry existing ID',flush=True)
                except (ValueError,KeyError,OSError,TypeError) as exc:
                    reason=redact(str(exc))[:250]
                    print(f'Horde invalid scene {i+1}: {type(exc).__name__}: {reason}',flush=True)
                    failed.append(i); active.pop(job)
            if active: time.sleep(15)
    finally:
        for job,i in list(active.items()):
            try: requests.delete(HORDE+f'/generate/status/{job}',headers=headers,timeout=10)
            except requests.RequestException: pass
            failed.append(i)
    missing=[i for i in indices if not valid_image(WORK/f'scene_{i}.jpg')]
    if moderated: raise ModerationReviewRequired(f'Horde moderated scenes {[i+1 for i in moderated]}; completed images preserved; review visual concept')
    if missing: raise TemporaryProviderError(f'Horde incomplete scenes {[i+1 for i in missing]}; completed images saved for next run')

def main():
    part=int(os.environ['PART']); record=load_episode(part); narration=record['narration']; chunks=split_narration(narration)
    WORK.mkdir(exist_ok=True); OUT.mkdir(exist_ok=True)
    cache=load_cache(record,chunks,part)
    apply_reviewed_visuals(cache,chunks)
    caption=f"Part {part:03d} — {record['title']}\n\n{record['body']}"
    if part<200: caption+=f"\n\n{record['teaser']} Follow for Part {part+1}."
    caption+='\n\n#AvengersDoomsday #MCU #MarvelRecap #RoadToDoomsday\n\nUnofficial fan series. AI-generated illustrations.'
    scenes=[{'narration':s,'image_prompt':p} for s,p in zip(chunks,cache['prompts'])]
    assert ' '.join(s['narration'] for s in scenes)==' '.join(narration.split())
    data={'part':part,'title':record['title'],'caption':caption,'hashtags':['#AvengersDoomsday','#MCU','#MarvelRecap','#RoadToDoomsday'],'scenes':scenes,'source_titles':record['source_titles'],'source_urls':record.get('source_urls',[]),'narration_sha256':hashlib.sha256(narration.encode()).hexdigest()}
    atomic_json(OUT/'episode.json',data)
    (OUT/'script.txt').write_text(narration,encoding='utf-8'); (OUT/'caption.txt').write_text(caption,encoding='utf-8')
    print(f'V7.4.2 Part {part:03d}: {record["title"]}; 10 unique scene slots',flush=True)
    missing=[i for i in range(SCENES) if not valid_image(WORK/f'scene_{i}.jpg')]
    print(f'Restored {SCENES-len(missing)}/10 images',flush=True)
    if missing and os.environ.get('REUSE_ONLY')=='true':
        raise RuntimeError(f'Reuse-only test: missing scenes {[i+1 for i in missing]}; no AI calls made')
    require_review_if_blocked(cache, missing)
    force=os.environ.get('IMAGE_PROVIDER','auto')=='horde'
    if missing and not force and not flux_blocked():
        for i in missing:
            try:
                flux_image(cache['prompts'][i],WORK/f'scene_{i}.jpg'); mark(cache,i,'FLUX')
                print(f'FLUX completed scene {i+1}',flush=True); time.sleep(3)
            except TemporaryProviderError as exc:
                print(f'{exc}; switching remaining scenes to Horde',flush=True); break
    elif missing: print('Skipping FLUX: forced test or daily quota marker',flush=True)
    missing=[i for i in range(SCENES) if not valid_image(WORK/f'scene_{i}.jpg')]
    if missing:
        headers=horde_headers(); horde_available(headers)
        for offset in range(0,len(missing),BATCH):
            horde_wave(missing[offset:offset+BATCH],cache,headers)
    assert all(valid_image(WORK/f'scene_{i}.jpg') for i in range(SCENES))
    if len({hashlib.sha256((WORK/f'scene_{i}.jpg').read_bytes()).hexdigest() for i in range(SCENES)}) != SCENES:
        raise RuntimeError('Duplicate scene images detected; inspect cache before retrying')
    atomic_json(OUT/'generation_report.json',{'part':part,'prompt_source':cache['prompt_source'],'providers':cache['providers'],'scene_count':SCENES,'fallback_max_concurrency':BATCH,'visual_revisions':cache.get('visual_revisions',{})})
    print(f'Part {part}: all 10 images ready; approved narration unchanged',flush=True)

if __name__=='__main__': main()
