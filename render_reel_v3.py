"""Cloud renderer for existing Road to Doomsday workflow."""
import os, json, math, subprocess, re
from pathlib import Path
from PIL import Image, ImageOps, ImageFont
from kokoro_onnx import Kokoro
import soundfile as sf
from faster_whisper import WhisperModel

W,H,FPS=1080,1920,30
part=int(os.environ['PART'])
data=json.loads(Path('output/episode.json').read_text(encoding='utf-8'))
Path('work').mkdir(exist_ok=True)
def run(*args):
    subprocess.run(['ffmpeg','-y','-loglevel','error',*map(str,args)],check=True)
def stamp(t):
    cs=max(0,round(t*100)); h,cs=divmod(cs,360000); m,cs=divmod(cs,6000); s,cs=divmod(cs,100)
    return f'{h}:{m:02d}:{s:02d}.{cs:02d}'
def clean(t):
    return t.replace('\\','').replace('{','').replace('}','').replace('\n',' ').strip()
k=Kokoro('models/kokoro.onnx','models/voices.bin')
voices=[]; durations=[]
for i,s in enumerate(data['scenes']):
    samples,rate=k.create(s['narration'],voice='am_michael',speed=1.12,lang='en-us')
    path=f'work/voice_{i}.wav'; sf.write(path,samples,rate); voices.append(path); durations.append(len(samples)/rate)
# Tempo correction applied before transcription, so captions match final audio.
factor=max(1,sum(durations)/58.8)
clips=[]
for i,(voice,duration) in enumerate(zip(voices,durations)):
    duration/=factor
    src=f'work/bg_{i}.jpg'; ImageOps.fit(Image.open(f'work/scene_{i}.jpg').convert('RGB'),(W,H)).save(src,quality=95)
    n=max(1,math.ceil(duration*FPS)); p=f'on/{max(1,n-1)}'
    modes=[(f'1.03+0.20*{p}','(iw-iw/zoom)/2','(ih-ih/zoom)/2'),(f'1.24-0.18*{p}','(iw-iw/zoom)/2','(ih-ih/zoom)/2'),('1.18',f'(iw-iw/zoom)*{p}','(ih-ih/zoom)/2'),('1.18','(iw-iw/zoom)/2',f'(ih-ih/zoom)*(1-{p})')]
    z,x,y=modes[i%4]
    vf=f"scale=2160:3840,zoompan=z='{z}':x='{x}':y='{y}':d={n}:s={W}x{H}:fps={FPS},setsar=1"
    clip=f'work/clip_{i}.mp4'
    run('-i',src,'-i',voice,'-vf',vf,'-af',f'atempo={factor:.6f},apad','-t',f'{n/FPS:.6f}','-c:v','libx264','-preset','veryfast','-crf','22','-pix_fmt','yuv420p','-c:a','aac','-ar','48000','-ac','1','-threads','2',clip)
    clips.append(f"file 'clip_{i}.mp4'")
    print(f'Rendered scene {i+1}',flush=True)
Path('work/concat.txt').write_text('\n'.join(clips)+'\n')
run('-f','concat','-safe','0','-i','work/concat.txt','-c','copy','work/base.mp4')
run('-i','work/base.mp4','-vn','-ar','16000','-ac','1','work/transcribe.wav')
model=WhisperModel('base.en',device='cpu',compute_type='int8',cpu_threads=2)
segments,_=model.transcribe('work/transcribe.wav',language='en',word_timestamps=True,beam_size=3,condition_on_previous_text=False)
words=[w for s in segments for w in (s.words or []) if w.word.strip()]
if not words: raise RuntimeError('No subtitle words recognized')
header='''[Script Info]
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
end=float(subprocess.check_output(['ffprobe','-v','error','-show_entries','format=duration','-of','default=nw=1:nk=1','work/base.mp4'],text=True))
lines=[f'Dialogue: 0,0:00:00.00,{stamp(end)},Brand,,0,0,0,,ROAD TO DOOMSDAY · {part:03d}']
groups=[]; group=[]
for w in words:
    if group and (len(group)>=4 or w.start-group[-1].end>0.45 or len(' '.join(x.word.strip() for x in group+[w]))>25):
        groups.append(group); group=[]
    group.append(w)
    if len(group)>=3 and re.search(r'[.!?]$',w.word.strip()): groups.append(group); group=[]
if group: groups.append(group)
# Measure the rendered uppercase text, not just its character count.
FONT_PATH='/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf'
SAFE_WIDTH=740

def layout(tokens):
    size=64
    while size>=12:
        font=ImageFont.truetype(FONT_PATH,size)
        def width(items):
            return font.getlength(' '.join(tokens[j] for j in items))
        indices=list(range(len(tokens)))
        if width(indices)<=SAFE_WIDTH:
            return size,[indices]
        candidates=[(indices[:n],indices[n:]) for n in range(1,len(indices))]
        valid=[pair for pair in candidates if all(width(line)<=SAFE_WIDTH for line in pair)]
        if valid:
            return size,list(min(valid,key=lambda pair:abs(width(pair[0])-width(pair[1]))))
        size-=2
    raise ValueError('Caption cannot fit safe width')

for i,g in enumerate(groups):
    tokens=[clean(v.word).upper() for v in g]
    size, rows=layout(tokens)
    stop=min(end,g[-1].end+0.08,groups[i+1][0].start if i+1<len(groups) else end)
    for j,w in enumerate(g):
        start=max(0,w.start); finish=min(stop,g[j+1].start if j+1<len(g) else stop)
        if stamp(finish)==stamp(start) or finish<=start: continue
        def word(a):
            return (r'{\c&H0000DFFF&}'+tokens[a]+r'{\c&H00FFFFFF&}') if a==j else tokens[a]
        text=r'{\an2\pos(510,1410)\fs'+str(size)+'}'+r'\N'.join(' '.join(word(a) for a in row) for row in rows)
        lines.append(f'Dialogue: 1,{stamp(start)},{stamp(finish)},Caption,,0,0,0,,{text}')
Path('output/captions.ass').write_text(header+'\n'.join(lines)+'\n',encoding='utf-8')
out=f'output/Part_{part:03d}.mp4'
run('-i','work/base.mp4','-vf','ass=output/captions.ass','-c:v','libx264','-preset','veryfast','-crf','21','-pix_fmt','yuv420p','-c:a','aac','-movflags','+faststart','-threads','2','-t','60',out)
print('Completed',out,flush=True)
