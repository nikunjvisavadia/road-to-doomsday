"""Load approved narration verbatim; Gemini supplies illustrations only."""
import os, json, base64, re, hashlib
from pathlib import Path

def load_episode(part, path=Path('episodes.json')):
    records=json.loads(path.read_text(encoding='utf-8-sig'))
    if not isinstance(records,list) or sorted(r['part'] for r in records)!=list(range(1,201)):
        raise ValueError('Expected approved episodes 1–200 exactly once')
    if not 1<=part<=200: raise ValueError('Part must be 1–200')
    return next(r for r in records if r['part']==part)

def split_narration(text, count=10):
    # Choose nearby punctuation boundaries when possible; preserve every word.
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

def post_with_retry(url, *, attempts=5, **kwargs):
    """Retry transient provider failures, never switch to a paid model."""
    import requests, time, random
    for attempt in range(1, attempts + 1):
        try:
            response = requests.post(url, **kwargs)
            if response.status_code not in (429, 500, 502, 503, 504):
                response.raise_for_status()
                return response
            if attempt == attempts:
                response.raise_for_status()
            retry_after = response.headers.get('Retry-After', '')
            delay = max(5 * 2 ** (attempt - 1), float(retry_after) if retry_after.isdigit() else 0)
            if delay > 120:
                raise RuntimeError('Provider requested a long cooldown; retry in a later run')
            reason = f'HTTP {response.status_code}'
        except (requests.ConnectionError, requests.Timeout) as exc:
            if attempt == attempts:
                raise
            delay = 5 * 2 ** (attempt - 1)
            reason = type(exc).__name__
        delay += random.uniform(0, 2)
        print(f'{reason}: attempt {attempt}/{attempts}; retry in {delay:.1f}s', flush=True)
        time.sleep(delay)

def main():
    import requests
    from PIL import Image
    part=int(os.environ['PART']); record=load_episode(part)
    narration=record['narration']; chunks=split_narration(narration)
    Path('output').mkdir(exist_ok=True); Path('work').mkdir(exist_ok=True)
    prompt='''You are the visual director for an unofficial Marvel recap. The narration is approved and immutable. Return JSON with a single key image_prompts, an array of exactly ten nonempty strings, one for each numbered narration segment in order. Design original cinematic fan illustrations that faithfully depict the specific events described. Keep character appearance and costume consistent, vary shot size and camera angle, use vertical composition and no text, logos, captions or watermarks. Do not invent story events or depict future speculation as fact. Intro or teaser may use atmospheric imagery of the relevant character. Do not return narration.\n'''+json.dumps({'title':record['title'],'source_titles':record['source_titles'],'segments':chunks},ensure_ascii=False)
    r=post_with_retry('https://generativelanguage.googleapis.com/v1beta/models/gemini-3.1-flash-lite:generateContent',headers={'x-goog-api-key':os.environ['GEMINI_API_KEY']},json={'contents':[{'parts':[{'text':prompt}]}],'generationConfig':{'responseMimeType':'application/json'}},timeout=120)
    r.raise_for_status(); result=r.json(); text=''.join(p.get('text','') for p in result['candidates'][0]['content']['parts'] if not p.get('thought',False))
    prompts=json.loads(text)['image_prompts']
    if not isinstance(prompts,list) or len(prompts)!=10 or any(not isinstance(p,str) or not p.strip() for p in prompts): raise ValueError('Expected exactly ten image prompts')
    caption=f"Part {part:03d} — {record['title']}\n\n{record['body']}"
    if part<200: caption+=f"\n\n{record['teaser']} Follow for Part {part+1}."
    caption+='\n\n#AvengersDoomsday #MCU #MarvelRecap #RoadToDoomsday\n\nUnofficial fan series. AI-generated illustrations.'
    scenes=[{'narration':s,'image_prompt':p} for s,p in zip(chunks,prompts)]
    assert ' '.join(s['narration'] for s in scenes)==' '.join(narration.split())
    data={'part':part,'title':record['title'],'caption':caption,'hashtags':['#AvengersDoomsday','#MCU','#MarvelRecap','#RoadToDoomsday'],'scenes':scenes,'source_titles':record['source_titles'],'source_urls':record.get('source_urls',[]),'narration_sha256':hashlib.sha256(narration.encode()).hexdigest()}
    Path('output/episode.json').write_text(json.dumps(data,ensure_ascii=False,indent=2),encoding='utf-8')
    Path('output/script.txt').write_text(narration,encoding='utf-8')
    Path('output/caption.txt').write_text(caption,encoding='utf-8')
    for i,scene in enumerate(scenes):
        r=post_with_retry(f"https://api.cloudflare.com/client/v4/accounts/{os.environ['CF_ACCOUNT']}/ai/run/@cf/black-forest-labs/flux-1-schnell",headers={'Authorization':f"Bearer {os.environ['CF_TOKEN']}"},json={'prompt':scene['image_prompt'],'steps':4},timeout=120)
        r.raise_for_status(); path=Path(f'work/scene_{i}.jpg'); path.write_bytes(base64.b64decode(r.json()['result']['image']))
        with Image.open(path) as im: im.verify()
        print(f'Scene {i+1}: image generated',flush=True)
    print(f'Part {part}: approved narration preserved ({len(narration.split())} words)',flush=True)
if __name__=='__main__': main()
