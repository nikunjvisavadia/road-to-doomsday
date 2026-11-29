"""One ordered episode per run. Persistent journal in repository; fail closed on ambiguous publishing."""
import os,json,time,re,subprocess,zipfile,io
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
    return api(f'{ACCOUNT}/media?fields=id,caption,permalink&limit=100')['data']

def matching(items,p):
    return [x for x in items if re.match(rf'^Part\s+0*{p}\b',x.get('caption',''),re.I)]

def artifact(p):
    h={'Authorization':'Bearer '+GH,'Accept':'application/vnd.github+json'}
    r=requests.get(f'https://api.github.com/repos/{REPO}/actions/artifacts',headers=h,params={'name':f'Doomsday-Reel-{p}','per_page':100},timeout=30);r.raise_for_status()
    for a in r.json()['artifacts']:
        if a['expired']: continue
        r=requests.get(f'https://api.github.com/repos/{REPO}/actions/artifacts/{a["id"]}/zip',headers=h,timeout=120);r.raise_for_status()
        with zipfile.ZipFile(io.BytesIO(r.content)) as z:
            for name in ('episode.json','script.txt','caption.txt',f'Part_{p:03d}.mp4'):
                Path('output',name).write_bytes(z.read(name))
        return True
    return False

def main():
    profile=api(f'{ACCOUNT}?fields=id,username')
    if profile.get('username','').lower()!='themarveltimeline': raise RuntimeError('Wrong account')
    s=json.loads(STATE.read_text()); p=s['next_part']; items=recent()
    if p>200: print('Campaign complete');return
    found=matching(items,p)
    if len(found)>1: raise RuntimeError('Duplicate posts detected; manual review')
    if found:
        s['published'][str(p)]={'media_id':found[0]['id'],'permalink':found[0].get('permalink')};s['next_part']=p+1;s['pending']=None;save(s);print('Reconciled existing post; no new post');return
    if s.get('pending'): raise RuntimeError('Unresolved publish attempt. Inspect Instagram and container; do not blindly clear journal.')
    if p==2 and not matching(items,1): raise RuntimeError('Part 1 not found; verify existing publication before continuing')
    if os.environ.get('PUBLISH','false')!='true': print(f'Preview: next part {p}; no publication or generation');return
    Path('output').mkdir(exist_ok=True)
    if not artifact(p):
        e=dict(os.environ,PART=str(p));subprocess.run(['python','prepare_episode.py'],env=e,check=True);subprocess.run(['python','render_reel_v3.py'],env=e,check=True)
    approved=next(x for x in json.loads(Path('episodes.json').read_text(encoding='utf-8-sig')) if x['part']==p)
    meta=json.loads(Path('output/episode.json').read_text());caption=Path('output/caption.txt').read_text().strip();video=Path(f'output/Part_{p:03d}.mp4')
    if meta['part']!=p or Path('output/script.txt').read_text().split()!=approved['narration'].split() or not re.match(rf'^Part\s+0*{p}\b',caption) or len(caption)>2200: raise RuntimeError('Artifact validation failed')
    d=json.loads(subprocess.check_output(['ffprobe','-v','error','-show_streams','-show_format','-of','json',str(video)]));v=next(x for x in d['streams'] if x['codec_type']=='video')
    if (v['width'],v['height'])!=(1080,1920) or not 0<float(d['format']['duration'])<=60.1 or not any(x['codec_type']=='audio' for x in d['streams']): raise RuntimeError('Video validation failed')
    c=api(f'{ACCOUNT}/media',{'media_type':'REELS','upload_type':'resumable','caption':caption,'share_to_feed':'true'});cid=str(c['id']);uri=c.get('uri',f'https://rupload.facebook.com/ig-api-upload/v26.0/{cid}')
    from urllib.parse import urlparse
    u=urlparse(uri)
    if u.scheme!='https' or u.hostname!='rupload.facebook.com': raise RuntimeError('Unexpected upload host')
    r=requests.post(uri,headers={'Authorization':'OAuth '+TOKEN,'offset':'0','file_size':str(video.stat().st_size),'Content-Type':'application/octet-stream'},data=video.read_bytes(),timeout=120)
    if not r.ok or r.json().get('success') is not True: raise RuntimeError('Upload failed')
    for _ in range(30):
        status=api(f'{cid}?fields=status_code')['status_code'];print('Container status:',status,flush=True)
        if status=='FINISHED':break
        if status in ('ERROR','EXPIRED','PUBLISHED'):raise RuntimeError('Unexpected container state')
        time.sleep(10)
    else:raise RuntimeError('Processing timeout')
    # Journal must be successfully pushed BEFORE irreversible publish.
    s['pending']={'part':p,'container_id':cid};save(s)
    post=api(f'{ACCOUNT}/media_publish',{'creation_id':cid});mid=str(post['id'])
    s['published'][str(p)]={'media_id':mid};s['next_part']=p+1;s['pending']=None;save(s)
    print('Published Part',p,'media ID:',mid)
if __name__=='__main__':main()
