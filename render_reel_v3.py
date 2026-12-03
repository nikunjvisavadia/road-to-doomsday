"""V8: locked-script captions, scene-local timing, natural narration and 45–60 second gate."""
import os, json, math, subprocess, re, hashlib, unicodedata
from pathlib import Path
from dataclasses import dataclass
from difflib import SequenceMatcher
from PIL import Image, ImageOps, ImageFont

W,H,FPS=1080,1920,30
RATE=48000
VERSION='8.1.0'
FONT_PATH='/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf'
SAFE_WIDTH=740

def run(*args):
    subprocess.run(['ffmpeg','-y','-loglevel','error',*map(str,args)],check=True)

def stamp(t):
    cs=max(0,round(t*100)); h,cs=divmod(cs,360000); m,cs=divmod(cs,6000); s,cs=divmod(cs,100)
    return f'{h}:{m:02d}:{s:02d}.{cs:02d}'

def clean(t):
    # Reject unsupported ASS control characters rather than silently change script text.
    if any(c in t for c in '\\{}'): raise ValueError('Unsafe ASS token in approved script')
    return t.strip()

def norm(t):
    t=unicodedata.normalize('NFKD',t).casefold()
    return ''.join(c for c in t if c.isalnum())

@dataclass
class Word:
    word: str
    start: float
    end: float
    timing: str='interpolated'


def align_words(script, recognized, duration):
    """Whisper is a timing hint only. All displayed tokens come from script.
    Use ordered exact anchors; estimate timings for substitutions/deletions.
    The scene is a hard timing boundary, even when Whisper returns no words.
    """
    tokens=script.split()
    if not tokens or duration<=0: raise ValueError('Empty scene or audio')
    rec=[]; last=0.0
    for w in recognized:
        if not norm(w.word): continue
        a,b=float(w.start),float(w.end)
        if not (math.isfinite(a) and math.isfinite(b)): continue
        a=max(last,min(duration,max(0,a))); b=max(a,min(duration,b))
        if b-a<0.005: continue
        rec.append(Word(w.word,a,b)); last=b
    # Keep punctuation-only tokens in the approved sequence, but don't anchor them.
    sm=SequenceMatcher(None,[norm(t) or '\x00' for t in tokens],[norm(w.word) for w in rec],autojunk=False)
    anchors={}
    for block in sm.get_matching_blocks():
        for k in range(block.size):
            a,b=block.a+k,block.b+k
            anchors[a]=Word(tokens[a],rec[b].start,rec[b].end,'whisper_exact')
    # Equal-count substitutions are reasonable timing hints, not text replacements.
    for op,a,b,c,d in sm.get_opcodes():
        if op=='replace' and b-a==d-c:
            for i,j in zip(range(a,b),range(c,d)):
                anchors[i]=Word(tokens[i],rec[j].start,rec[j].end,'whisper_substitution')
    # A gap between tightly packed anchors can be too short to show missing tokens.
    # In that case, use a monotonic estimate for the whole scene, not dropped words.
    def distribute(a,b,lo,hi,kind):
        weights=[max(1,min(12,len(norm(t)))) for t in tokens[a:b]]
        total=sum(weights); t=lo
        for j,weight in enumerate(weights,a):
            stop=hi if j==b-1 else t+(hi-lo)*weight/total
            anchors[j]=Word(tokens[j],t,stop,kind); t=stop
    def estimated_scene():
        anchors.clear()
        lo=rec[0].start if rec else 0.0; hi=rec[-1].end if rec else duration
        if hi-lo < len(tokens)*0.045: lo,hi=0.0,duration
        distribute(0,len(tokens),lo,hi,'scene_estimate')
    if not anchors:
        estimated_scene()
    else:
        known=sorted(anchors)
        prev=-1; lo=0.0
        for nxt in known+[len(tokens)]:
            hi=anchors[nxt].start if nxt<len(tokens) else duration
            count=nxt-prev-1
            if count:
                if hi-lo < count*0.045:
                    estimated_scene(); break
                distribute(prev+1,nxt,lo,hi,'interpolated')
            if nxt<len(tokens):
                prev=nxt; lo=anchors[nxt].end
    words=[anchors[i] for i in range(len(tokens))]
    if any(w.end-w.start<0.035 for w in words):
        estimated_scene(); words=[anchors[i] for i in range(len(tokens))]
    if any(w.end-w.start<0.02 for w in words): raise RuntimeError('Scene too short for readable captions')
    assert [w.word for w in words]==tokens
    assert all(0<=w.start<w.end<=duration+1e-8 for w in words)
    assert all(a.end<=b.start+1e-8 for a,b in zip(words,words[1:]))
    return words

HEADER='''[Script Info]
ScriptType: v4.00+
PlayResX: 1080
PlayResY: 1920
WrapStyle: 2
ScaledBorderAndShadow: yes
[V4+ Styles]
Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding
Style: Caption,DejaVu Sans,64,&H00FFFFFF,&H0000DFFF,&H00000000,&H80000000,-1,0,0,0,100,100,0,0,1,5,2,2,120,180,510,1
Style: Brand,DejaVu Sans,38,&H00C6F5AA,&H00FFFFFF,&H00000000,&H80000000,-1,0,0,0,100,100,0,0,1,3,1,8,80,80,155,1
[Events]
Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text
'''

def layout(tokens):
    size=64
    while size>=12:
        font=ImageFont.truetype(FONT_PATH,size)
        def width(items): return font.getlength(' '.join(tokens[j] for j in items))
        indices=list(range(len(tokens)))
        if width(indices)<=SAFE_WIDTH: return size,[indices]
        candidates=[(indices[:n],indices[n:]) for n in range(1,len(indices))]
        valid=[pair for pair in candidates if all(width(line)<=SAFE_WIDTH for line in pair)]
        if valid: return size,list(min(valid,key=lambda pair:abs(width(pair[0])-width(pair[1]))))
        size-=2
    raise ValueError('Caption cannot fit safe width')

def caption_lines(scene_words, end, part):
    lines=[f'Dialogue: 0,0:00:00.00,{stamp(end)},Brand,,0,0,0,,ROAD TO DOOMSDAY · {part:03d}']
    groups=[]
    for words in scene_words:
        group=[]
        for w in words:
            if group and (len(group)>=4 or w.start-group[-1].end>0.45 or len(' '.join(x.word for x in group+[w]))>25):
                groups.append(group); group=[]
            group.append(w)
            if len(group)>=3 and re.search(r'[.!?]$',w.word): groups.append(group); group=[]
        if group: groups.append(group)
    count=0
    for i,g in enumerate(groups):
        tokens=[clean(v.word).upper() for v in g]
        size,rows=layout(tokens)
        stop=min(end,g[-1].end+0.08,groups[i+1][0].start if i+1<len(groups) else end)
        for j,w in enumerate(g):
            start=max(0,w.start); finish=min(stop,g[j+1].start if j+1<len(g) else stop)
            if stamp(finish)==stamp(start) or finish<=start: raise RuntimeError('Caption would disappear; inspect timing')
            def word(a):
                return (r'{\c&H0000DFFF&}'+tokens[a]+r'{\c&H00FFFFFF&}') if a==j else tokens[a]
            text=r'{\an2\pos(510,1410)\fs'+str(size)+'}'+r'\N'.join(' '.join(word(a) for a in row) for row in rows)
            lines.append(f'Dialogue: 1,{stamp(start)},{stamp(finish)},Caption,,0,0,0,,{text}'); count+=1
    assert count==sum(map(len,scene_words))
    return lines

def loudness(path):
    cmd=['ffmpeg','-hide_banner','-nostats','-i',str(path),'-vn','-af','loudnorm=I=-14:TP=-1.5:LRA=7:print_format=json','-f','null','-']
    r=subprocess.run(cmd,capture_output=True,text=True,check=True)
    blocks=re.findall(r'\{[^{}]*"input_i"[^{}]*\}',r.stderr,re.S)
    if not blocks: raise RuntimeError('Could not measure audio loudness')
    d=json.loads(blocks[-1]);
    if not all(math.isfinite(float(d[k])) for k in ('input_i','input_tp','input_lra','input_thresh','target_offset')):
        raise RuntimeError('Invalid or silent narration loudness')
    return d

def duration(path):
    return float(subprocess.check_output(['ffprobe','-v','error','-show_entries','format=duration','-of','default=nw=1:nk=1',str(path)],text=True))

def main():
    import numpy as np
    import soundfile as sf
    from kokoro_onnx import Kokoro
    from faster_whisper import WhisperModel
    part=int(os.environ['PART'])
    data=json.loads(Path('output/episode.json').read_text(encoding='utf-8'))
    script=Path('output/script.txt').read_text(encoding='utf-8')
    scenes=data['scenes']
    if data['part']!=part or len(scenes)!=10 or ' '.join(s['narration'] for s in scenes).split()!=script.split():
        raise RuntimeError('Scene narration does not match locked script')
    if hashlib.sha256(script.encode()).hexdigest()!=data['narration_sha256']:
        raise RuntimeError('Narration checksum mismatch')
    Path('work').mkdir(exist_ok=True)
    k=Kokoro('models/kokoro.onnx','models/voices.bin')
    voices=[]; durations=[]
    for i,s in enumerate(scenes):
        samples,rate=k.create(s['narration'],voice='am_michael',speed=1.12,lang='en-us')
        if not len(samples) or not np.isfinite(samples).all(): raise RuntimeError('Invalid TTS output')
        path=f'work/voice_{i}.wav'; sf.write(path,samples,rate); voices.append(path); durations.append(len(samples)/rate)
    if part>=23 and sum(durations)<45:
        raise RuntimeError(f'Natural narration only {sum(durations):.2f}s; expand script before rendering. No silence padding.')
    # Build a frame-exact PCM timeline. Avoid per-clip AAC padding/concat drift.
    factor=max(1,sum(durations)/58.0)
    for attempt in range(4):
        pcm=[]; lengths=[]; speech=[]
        for i,voice in enumerate(voices):
            path=f'work/tempo_{i}.wav'
            # atempo values above 2 are chained to avoid sample skipping.
            factors=[]; f=factor
            while f>2: factors.append(2.0); f/=2
            factors.append(f)
            run('-i',voice,'-af',','.join(f'atempo={v:.8f}' for v in factors),'-ar',RATE,'-ac',1,'-c:a','pcm_f32le',path)
            a,sr=sf.read(path,dtype='float32'); assert sr==RATE and a.ndim==1
            if not len(a): raise RuntimeError('Empty tempo-adjusted voice')
            speech.append(len(a)/RATE)
            n=max(1,math.ceil(len(a)/(RATE//FPS))); lengths.append(n)
            pcm.append(np.pad(a,(0,n*(RATE//FPS)-len(a))))
        total=sum(lengths)/FPS
        if total<=59.5: break
        factor*=total/58.0
    else: raise RuntimeError('Could not fit complete narration within 60 seconds')
    sf.write('work/narration.wav',np.concatenate(pcm),RATE,subtype='FLOAT')
    model=WhisperModel('base.en',device='cpu',compute_type='int8',cpu_threads=2)
    scene_words=[]; alignment=[]; offset=0.0; clips=[]
    for i,(s,n) in enumerate(zip(scenes,lengths)):
        run('-i',f'work/tempo_{i}.wav','-ar',16000,'-ac',1,f'work/transcribe_{i}.wav')
        segments,_=model.transcribe(f'work/transcribe_{i}.wav',language='en',word_timestamps=True,beam_size=3,condition_on_previous_text=False)
        recognized=[w for seg in segments for w in (seg.words or []) if w.word.strip()]
        words=align_words(s['narration'],recognized,speech[i])
        shifted=[Word(w.word,w.start+offset,w.end+offset,w.timing) for w in words]
        scene_words.append(shifted)
        alignment.extend({'scene':i+1,'word':w.word,'start':round(w.start,4),'end':round(w.end,4),'timing':w.timing} for w in shifted)
        print(f'Scene {i+1}: {sum(w.timing=="whisper_exact" for w in words)}/{len(words)} exact timing anchors',flush=True)
        src=f'work/bg_{i}.jpg'
        with Image.open(f'work/scene_{i}.jpg') as image: ImageOps.fit(image.convert('RGB'),(W,H)).save(src,quality=95)
        p=f'on/{max(1,n-1)}'
        modes=[(f'1.03+0.20*{p}','(iw-iw/zoom)/2','(ih-ih/zoom)/2'),(f'1.24-0.18*{p}','(iw-iw/zoom)/2','(ih-ih/zoom)/2'),('1.18',f'(iw-iw/zoom)*{p}','(ih-ih/zoom)/2'),('1.18','(iw-iw/zoom)/2',f'(ih-ih/zoom)*(1-{p})')]
        z,x,y=modes[i%4]
        vf=f"scale=2160:3840,zoompan=z='{z}':x='{x}':y='{y}':d={n}:s={W}x{H}:fps={FPS},setsar=1"
        clip=f'work/clip_{i}.mp4'
        run('-i',src,'-vf',vf,'-frames:v',n,'-an','-c:v','libx264','-preset','veryfast','-crf','22','-pix_fmt','yuv420p','-threads','2',clip)
        clips.append(f"file 'clip_{i}.mp4'"); offset+=n/FPS
        print(f'Rendered scene {i+1}',flush=True)
    Path('work/concat.txt').write_text('\n'.join(clips)+'\n')
    run('-f','concat','-safe','0','-i','work/concat.txt','-c','copy','work/base.mp4')
    if abs(duration('work/base.mp4')-total)>0.1: raise RuntimeError('Video/audio timeline mismatch')
    assert [w['word'] for w in alignment]==script.split()
    lines=caption_lines(scene_words,total,part)
    Path('output/captions.ass').write_text(HEADER+'\n'.join(lines)+'\n',encoding='utf-8')
    Path('output/caption_alignment.json').write_text(json.dumps(alignment,ensure_ascii=False,indent=2),encoding='utf-8')
    d=loudness('work/narration.wav')
    af=('loudnorm=I=-14:TP=-1.5:LRA=7:'
        f'measured_I={d["input_i"]}:measured_TP={d["input_tp"]}:measured_LRA={d["input_lra"]}:'
        f'measured_thresh={d["input_thresh"]}:offset={d["target_offset"]}:linear=true')
    out=f'output/Part_{part:03d}.mp4'
    run('-i','work/base.mp4','-i','work/narration.wav','-map','0:v:0','-map','1:a:0','-vf','ass=output/captions.ass','-af',af,'-c:v','libx264','-preset','veryfast','-crf','21','-pix_fmt','yuv420p','-c:a','aac','-b:a','192k','-ar',RATE,'-ac',1,'-movflags','+faststart','-threads','2',out)
    final=duration(out)
    if not (45.0 if part>=23 else 0.001)<=final<=60: raise RuntimeError('Final video outside required duration; no truncation or padding permitted')
    post=loudness(out)
    report={'renderer_version':VERSION,'part':part,'narration_sha256':data['narration_sha256'],'video_sha256':hashlib.sha256(Path(out).read_bytes()).hexdigest(),'approved_word_count':len(script.split()),'caption_word_count':len(alignment),'exact_timing_anchors':sum(w['timing']=='whisper_exact' for w in alignment),'estimated_or_substitution_timings':sum(w['timing']!='whisper_exact' for w in alignment),'duration_seconds':final,'tempo_factor':factor,'audio_before_lufs':float(d['input_i']),'audio_after_lufs':float(post['input_i']),'audio_after_true_peak_dbtp':float(post['input_tp'])}
    Path('output/render_report.json').write_text(json.dumps(report,indent=2)+'\n')
    print(json.dumps(report,indent=2),flush=True)
    if abs(report['audio_after_lufs']+14)>2 or report['audio_after_true_peak_dbtp']>-0.8: print('WARNING: final loudness differs from target; review audio',flush=True)
    print('Completed',out,flush=True)

if __name__=='__main__': main()
