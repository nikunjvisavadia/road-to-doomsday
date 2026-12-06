"""V8: verified 45–60 second artifact-only publisher with original journal and upload safety."""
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
            try:
                report=json.loads(z.read('render_report.json'))
                approved=next(x for x in json.loads(Path('episodes.json').read_text(encoding='utf-8-sig')) if x['part']==p)
                if report.get('renderer_version')!='8.1.0' or report.get('part')!=p or report.get('narration_sha256')!=hashlib.sha256(approved['narration'].encode()).hexdigest() or not 45<=float(report['duration_seconds'])<=60:
                    print('Skipping old or incompatible artifact',a['id'],flush=True); continue
            except (ValueError,KeyError,TypeError):
                print('Skipping malformed artifact',a['id'],flush=True); continue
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
    due=posted+timedelta(minutes=90)
    print('Previous publication:',posted.isoformat(),'Next eligible UTC:',due.isoformat(),flush=True)
    return datetime.now(timezone.utc)>=due

def gate_result(ready):
    if os.environ.get('GITHUB_OUTPUT'):
        with open(os.environ['GITHUB_OUTPUT'],'a') as f: f.write('ready='+str(ready).lower()+'\n')

def normalize_for_instagram(video):
    """Make a separate upload copy; never overwrite the validated render."""
    target=Path('work') / (video.stem + '_instagram.mp4')
    target.parent.mkdir(exist_ok=True)
    original_duration=float(subprocess.check_output(['ffprobe','-v','error','-show_entries','format=duration','-of','default=nw=1:nk=1',str(video)],text=True))
    subprocess.run([
        'ffmpeg','-y','-loglevel','error','-i',str(video),
        '-map','0:v:0','-map','0:a:0',
        '-vf','scale=1080:1920:in_range=auto:out_range=tv,setsar=1,format=yuv420p',
        '-c:v','libx264','-preset','veryfast','-profile:v','high','-level:v','4.0',
        '-crf','21','-maxrate','8M','-bufsize','16M','-r','30',
        '-g','60','-keyint_min','30','-flags','+cgop','-x264-params','open-gop=0',
        '-pix_fmt','yuv420p','-color_range','tv','-threads','2',
        '-c:a','aac','-b:a','112k','-ar','48000','-ac','2',
        '-movflags','+faststart','-map_metadata','-1',
        str(target)
    ],check=True)
    d=json.loads(subprocess.check_output([
        'ffprobe','-v','error','-show_streams','-show_format','-of','json',str(target)
    ]))
    v=next(x for x in d['streams'] if x['codec_type']=='video')
    a=next(x for x in d['streams'] if x['codec_type']=='audio')
    duration=float(d['format']['duration'])
    if (v['width'],v['height'])!=(1080,1920) or v['codec_name']!='h264' or v['pix_fmt']!='yuv420p' or v['avg_frame_rate']!='30/1' or a['codec_name']!='aac' or int(a['sample_rate'])!=48000 or a['channels']!=2 or not 0<int(a.get('bit_rate',0))<=128000 or not 45<=duration<=60 or abs(duration-original_duration)>0.15 or abs(float(v['duration'])-float(a['duration']))>0.15:
        raise RuntimeError('Instagram upload copy failed format validation')
    print('Instagram upload copy:',target.name,'video:',v['pix_fmt'],'audio bitrate:',a['bit_rate'],'duration:',duration,'bytes:',target.stat().st_size,flush=True)
    return target


def wait_for_container(cid, *, attempts=6, interval=60):
    """Only FINISHED permits publishing. Never retry media_publish blindly."""
    for i in range(attempts):
        try:
            info=api(f'{cid}?fields=status_code,status')
        except (requests.RequestException, RuntimeError, ValueError) as exc:
            print('Container status request failed:',type(exc).__name__,flush=True)
            if i+1==attempts: raise
        else:
            status=info.get('status_code')
            print('Container status:',status,str(info.get('status','')).replace(TOKEN,'[REDACTED]'),flush=True)
            if status=='FINISHED': return
            if status in ('ERROR','EXPIRED','PUBLISHED'):
                raise RuntimeError(f'Container {cid} reached {status}; no publish attempted')
            if status!='IN_PROGRESS':
                raise RuntimeError(f'Unexpected status for container {cid}; no publish attempted')
        if i+1<attempts: time.sleep(interval)
    raise RuntimeError(f'Container {cid} not ready after polling; no publish attempted')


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
    if not due: print('Not due: 90-minute buffer active');gate_result(False);return
    if not public: print('Preview: eligible; no publication or generation');gate_result(False);return
    if gate: print('Eligible for production');gate_result(True);return
    Path('output').mkdir(exist_ok=True)
    if os.environ.get('FORCE_FRESH','false')=='true':
        raise RuntimeError('Use prepare-only workflow to generate fresh video; public publisher is artifact-only')
    if not artifact(p):
        raise RuntimeError('No prepared video artifact; run preparation workflow first')
    print(f'Reusing verified-candidate artifact for Part {p}',flush=True)
    approved=next(x for x in json.loads(Path('episodes.json').read_text(encoding='utf-8-sig')) if x['part']==p)
    meta=json.loads(Path('output/episode.json').read_text());caption=Path('output/caption.txt').read_text().strip();video=Path(f'output/Part_{p:03d}.mp4')
    if meta['part']!=p or Path('output/script.txt').read_text().split()!=approved['narration'].split() or not re.match(rf'^Part\s+0*{p}\b',caption) or len(caption)>2200: raise RuntimeError('Artifact validation failed')
    report=json.loads(Path('output/render_report.json').read_text())
    aligned=json.loads(Path('output/caption_alignment.json').read_text())
    if report.get('renderer_version')!='8.1.0' or report.get('part')!=p or report.get('narration_sha256')!=hashlib.sha256(approved['narration'].encode()).hexdigest() or report.get('video_sha256')!=hashlib.sha256(video.read_bytes()).hexdigest() or [w['word'] for w in aligned]!=approved['narration'].split(): raise RuntimeError('V8 render validation failed')
    d=json.loads(subprocess.check_output(['ffprobe','-v','error','-show_streams','-show_format','-of','json',str(video)]));v=next(x for x in d['streams'] if x['codec_type']=='video')
    if (v['width'],v['height'])!=(1080,1920) or not (45 if p>=23 else 0.001)<=float(d['format']['duration'])<=60 or not any(x['codec_type']=='audio' for x in d['streams']): raise RuntimeError('Video validation failed')
    upload_video=normalize_for_instagram(video)
    c=api(f'{ACCOUNT}/media',{'media_type':'REELS','upload_type':'resumable','caption':caption,'share_to_feed':'true'});cid=str(c['id']);uri=c.get('uri',f'https://rupload.facebook.com/ig-api-upload/v26.0/{cid}')
    from urllib.parse import urlparse
    u=urlparse(uri)
    if u.scheme!='https' or u.hostname!='rupload.facebook.com' or u.username or u.password or u.port not in (None,443): raise RuntimeError('Unexpected upload host')
    print('Container ID:',cid,flush=True)
    upload_confirmed=False
    try:
        with upload_video.open('rb') as stream:
            r=requests.post(uri,headers={'Authorization':'OAuth '+TOKEN,'offset':'0','file_size':str(upload_video.stat().st_size),'Content-Type':'application/octet-stream'},data=stream,timeout=(20,180),allow_redirects=False)
        print('========== META UPLOAD RESPONSE ==========',flush=True)
        print('HTTP status:',r.status_code,flush=True)
        print('API response:',r.text.replace(TOKEN,'[REDACTED]')[:4000],flush=True)
        try: result=r.json()
        except ValueError: result={}
        upload_confirmed=r.ok and isinstance(result,dict) and result.get('success') is True
        if not upload_confirmed:
            info=result.get('debug_info',{}) if isinstance(result,dict) else {}
            processing_error=isinstance(info,dict) and info.get('type')=='ProcessingFailedError'
            if not processing_error and r.status_code not in (408,429,500,502,503,504) and not r.ok:
                raise RuntimeError(f'Meta upload rejected: HTTP {r.status_code}; no publish attempted')
    except (requests.Timeout,requests.ConnectionError) as exc:
        print('Upload response uncertain:',type(exc).__name__,flush=True)
    if not upload_confirmed:
        print('Upload not acknowledged. Checking existing container; no duplicate upload.',flush=True)
    wait_for_container(cid)
    # Recheck account feed before creating the irreversible public post.
    if matching(recent(),p):
        raise RuntimeError('Part appeared during processing; reconcile on next run, no publish attempted')
    # Journal must be successfully pushed BEFORE irreversible publish.
    s['pending']={'part':p,'container_id':cid};save(s)
    post=api(f'{ACCOUNT}/media_publish',{'creation_id':cid});mid=str(post['id'])
    s['published'][str(p)]={'media_id':mid,'published_at':datetime.now(timezone.utc).isoformat()};s['next_part']=p+1;s['pending']=None;save(s)
    print('Published Part',p,'media ID:',mid)
if __name__=='__main__':main()
