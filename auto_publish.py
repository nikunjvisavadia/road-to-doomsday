"""One ordered episode per run. Persistent journal in repository; fail closed on ambiguous publishing."""
import os,json,time,re,subprocess,zipfile,io,sys,hashlib
from datetime import datetime, timezone, timedelta
from pathlib import Path
import requests
BASE='https://graph.facebook.com/v26.0'
STATE=Path('publication_state.json')
TOKEN=os.environ['IG_TOKEN']; ACCOUNT=os.environ['IG_ID']
GH=os.environ['GH_TOKEN']; REPO=os.environ['GITHUB_REPOSITORY']

def api(path,data=None):
    r=requests.request('POST' if data is not None else 'GET',BASE+'/'+path,headers={'Authorization':'Bearer '+TOKEN},data=data,timeout=90)
    if not r.ok: raise RuntimeError(f'Meta HTTP {r.status_code}; inspect container before retrying')
    return r.json()

def save(s):
    STATE.write_text(json.dumps(s,indent=2)+'\n')
    subprocess.run(['git','add',str(STATE)],check=True)
    subprocess.run(['git','commit','-m','Update publication journal'],check=True)
    subprocess.run(['git','push','origin','HEAD:main'],check=True)

def recent():
    return api(f'{ACCOUNT}/media?fields=id,caption,permalink,timestamp&limit=100')['data']

def matching(items,p):
    return [x for x in items if re.match(rf'^Part\s+0*{p}\b',x.get('caption',''),re.I)]

def artifact(p):
    h={'Authorization':'Bearer '+GH,'Accept':'application/vnd.github+json'}
    r=requests.get(f'https://api.github.com/repos/{REPO}/actions/artifacts',headers=h,params={'name':f'Doomsday-Reel-v731-{p}','per_page':100},timeout=30);r.raise_for_status()
    for a in sorted(r.json()['artifacts'],key=lambda x:x.get('created_at',''),reverse=True):
        if a['expired'] or a.get('name')!=f'Doomsday-Reel-v731-{p}': continue
        r=requests.get(f'https://api.github.com/repos/{REPO}/actions/artifacts/{a["id"]}/zip',headers=h,timeout=120);r.raise_for_status()
        with zipfile.ZipFile(io.BytesIO(r.content)) as z:
            for name in ('episode.json','script.txt','caption.txt','render_report.json','caption_alignment.json',f'Part_{p:03d}.mp4'):
                Path('output',name).write_bytes(z.read(name))
        return True
    return False

def timestamp(value):
    dt=datetime.fromisoformat(value.replace('Z','+00:00'))
    if dt.tzinfo is None: raise RuntimeError('Timestamp missing timezone')
    return dt

def eligible(s,p,items):
    if p<=1: return True
    previous=s['published'].get(str(p-1),{})
    mid=previous.get('media_id')
    matches=[x for x in items if x['id']==mid] if mid else matching(items,p-1)
    if len(matches)!=1: raise RuntimeError(f'Cannot verify previous Part {p-1}; inspect Instagram and journal')
    posted=timestamp(matches[0]['timestamp'])
    if previous.get('published_at'):
        posted=max(posted,timestamp(previous['published_at']))
    due=posted+timedelta(hours=2)
    print('Previous publication:',posted.isoformat(),'Next eligible UTC:',due.isoformat(),flush=True)
    return datetime.now(timezone.utc)>=due

def gate_result(ready):
    if os.environ.get('GITHUB_OUTPUT'):
        with open(os.environ['GITHUB_OUTPUT'],'a') as f: f.write('ready='+str(ready).lower()+'\n')

def main():
    gate='--check' in sys.argv
    public=os.environ.get('PUBLISH','false')=='true'
    print('Trigger:',os.environ.get('GITHUB_EVENT_NAME'),'Public publishing:',public,flush=True)
    profile=api(f'{ACCOUNT}?fields=id,username')
    if profile.get('username','').lower()!='themarveltimeline': raise RuntimeError('Wrong account')
    s=json.loads(STATE.read_text()); p=s['next_part']; print('Next part:',p,flush=True)
    if p>200: print('Campaign complete');gate_result(False);return
    items=recent();found=matching(items,p)
    if len(found)>1: raise RuntimeError('Duplicate posts detected; manual review')
    if found:
        print('Existing post found; reconciliation needed')
        if gate: gate_result(public);return
        if not public: return
        s['published'][str(p)]={'media_id':found[0]['id'],'permalink':found[0].get('permalink'),'published_at':found[0]['timestamp']};s['next_part']=p+1;s['pending']=None;save(s);print('Reconciled existing post; no new post');return
    if s.get('pending'): raise RuntimeError('Unresolved publish attempt. Inspect Instagram and container; do not blindly clear journal.')
    due=eligible(s,p,items)
    if not due: print('Not due: two-hour buffer active');gate_result(False);return
    if not public: print('Preview: eligible; no publication or generation');gate_result(False);return
    if gate: print('Eligible for production');gate_result(True);return
    Path('output').mkdir(exist_ok=True)
    if not artifact(p):
        print(f'Generating new Part {p}',flush=True)
        e=dict(os.environ,PART=str(p));subprocess.run(['python','prepare_episode.py'],env=e,check=True);subprocess.run(['python','render_reel_v3.py'],env=e,check=True)
    else: print(f'Reusing artifact for Part {p}',flush=True)
    approved=next(x for x in json.loads(Path('episodes.json').read_text(encoding='utf-8-sig')) if x['part']==p)
    meta=json.loads(Path('output/episode.json').read_text());caption=Path('output/caption.txt').read_text().strip();video=Path(f'output/Part_{p:03d}.mp4')
    if meta['part']!=p or Path('output/script.txt').read_text().split()!=approved['narration'].split() or not re.match(rf'^Part\s+0*{p}\b',caption) or len(caption)>2200: raise RuntimeError('Artifact validation failed')
    report=json.loads(Path('output/render_report.json').read_text())
    aligned=json.loads(Path('output/caption_alignment.json').read_text())
    if report.get('renderer_version')!='7.3.1' or report.get('part')!=p or report.get('narration_sha256')!=hashlib.sha256(approved['narration'].encode()).hexdigest() or report.get('video_sha256')!=hashlib.sha256(video.read_bytes()).hexdigest() or [w['word'] for w in aligned]!=approved['narration'].split(): raise RuntimeError('V7.3.1 render validation failed')
    d=json.loads(subprocess.check_output(['ffprobe','-v','error','-show_streams','-show_format','-of','json',str(video)]));v=next(x for x in d['streams'] if x['codec_type']=='video')
    if (v['width'],v['height'])!=(1080,1920) or not 0<float(d['format']['duration'])<=60 or not any(x['codec_type']=='audio' for x in d['streams']): raise RuntimeError('Video validation failed')
    c=api(f'{ACCOUNT}/media',{'media_type':'REELS','upload_type':'resumable','caption':caption,'share_to_feed':'true'});cid=str(c['id']);uri=c.get('uri',f'https://rupload.facebook.com/ig-api-upload/v26.0/{cid}')
    from urllib.parse import urlparse
    u=urlparse(uri)
    if u.scheme!='https' or u.hostname!='rupload.facebook.com': raise RuntimeError('Unexpected upload host')
    r=requests.post(uri,headers={'Authorization':'OAuth '+TOKEN,'offset':'0','file_size':str(video.stat().st_size),'Content-Type':'application/octet-stream'},data=video.read_bytes(),timeout=120)
    # V7.3.2: expose the actual Meta upload response without exposing credentials.
    print("========== META UPLOAD RESPONSE ==========", flush=True)
    print("Container ID:", cid, flush=True)
    print("Video file:", video.name, flush=True)
    print("Video size:", video.stat().st_size, "bytes", flush=True)
    print("HTTP status:", r.status_code, flush=True)
    print("Content-Type:", r.headers.get("Content-Type"), flush=True)
    print("Meta request ID:", r.headers.get("x-fb-request-id"), flush=True)
    print("Meta trace ID:", r.headers.get("x-fb-trace-id"), flush=True)
    safe_response = r.text.replace(TOKEN, "[REDACTED]")
    print("API response:", safe_response[:4000], flush=True)
    try:
        upload_result = r.json()
    except ValueError:
        upload_result = {}
    if not r.ok or not isinstance(upload_result, dict) or upload_result.get("success") is not True:
        try:
            container_info = api(f"{cid}?fields=status_code,status")
            print("Container details:", json.dumps(container_info).replace(TOKEN, "[REDACTED]"), flush=True)
        except Exception as exc:
            print("Container status check failed:", type(exc).__name__, flush=True)
        raise RuntimeError(f"Meta video upload failed. HTTP {r.status_code}. Review API response above.")
    print("Meta video upload successful", flush=True)
    print("==========================================", flush=True)
    for _ in range(30):
        status=api(f'{cid}?fields=status_code')['status_code'];print('Container status:',status,flush=True)
        if status=='FINISHED':break
        if status in ('ERROR','EXPIRED','PUBLISHED'):raise RuntimeError('Unexpected container state')
        time.sleep(10)
    else:raise RuntimeError('Processing timeout')
    # Journal must be successfully pushed BEFORE irreversible publish.
    s['pending']={'part':p,'container_id':cid};save(s)
    post=api(f'{ACCOUNT}/media_publish',{'creation_id':cid});mid=str(post['id'])
    s['published'][str(p)]={'media_id':mid,'published_at':datetime.now(timezone.utc).isoformat()};s['next_part']=p+1;s['pending']=None;save(s)
    print('Published Part',p,'media ID:',mid)
if __name__=='__main__':main()
