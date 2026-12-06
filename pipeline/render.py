"""Voice, word-timed captions and the final 1080x1920 reel (one ffmpeg pass, Instagram-ready)."""
import hashlib
import json
import math
import re
import subprocess
import traceback
import unicodedata
from dataclasses import dataclass
from difflib import SequenceMatcher
from pathlib import Path

from PIL import ImageFont

from .common import log

W, H, FPS, RATE = 1080, 1920, 30, 48000
VERSION = '9.1'
FONT_PATH = '/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf'
SAFE_WIDTH = 740
SPF = RATE // FPS   # audio samples per video frame


def ffmpeg(*args):
    subprocess.run(['ffmpeg', '-y', '-loglevel', 'error', *map(str, args)], check=True)


def media_duration(path):
    return float(subprocess.check_output(
        ['ffprobe', '-v', 'error', '-show_entries', 'format=duration', '-of', 'default=nw=1:nk=1', str(path)], text=True))


def stamp(t):
    cs = max(0, round(t * 100))
    h, cs = divmod(cs, 360000)
    m, cs = divmod(cs, 6000)
    s, cs = divmod(cs, 100)
    return f'{h}:{m:02d}:{s:02d}.{cs:02d}'


def ass_text(t):
    return t.replace('\\', '').replace('{', '(').replace('}', ')').strip()


def norm(t):
    t = unicodedata.normalize('NFKD', t).casefold()
    return ''.join(c for c in t if c.isalnum())


@dataclass
class Word:
    word: str
    start: float
    end: float
    timing: str = 'interpolated'


def align_words(script, recognized, duration):
    """Whisper only supplies timing. Every displayed word comes from the approved script."""
    tokens = script.split()
    if not tokens or duration <= 0:
        raise ValueError('Empty scene or audio')
    rec = []
    last = 0.0
    for w in recognized:
        if not norm(w.word):
            continue
        a, b = float(w.start), float(w.end)
        if not (math.isfinite(a) and math.isfinite(b)):
            continue
        a = max(last, min(duration, max(0, a)))
        b = max(a, min(duration, b))
        if b - a < 0.005:
            continue
        rec.append(Word(w.word, a, b))
        last = b
    sm = SequenceMatcher(None, [norm(t) or '\x00' for t in tokens], [norm(w.word) for w in rec], autojunk=False)
    anchors = {}
    for block in sm.get_matching_blocks():
        for k in range(block.size):
            a, b = block.a + k, block.b + k
            anchors[a] = Word(tokens[a], rec[b].start, rec[b].end, 'whisper_exact')
    for op, a, b, c, d in sm.get_opcodes():
        if op == 'replace' and b - a == d - c:
            for i, j in zip(range(a, b), range(c, d)):
                anchors[i] = Word(tokens[i], rec[j].start, rec[j].end, 'whisper_substitution')

    def distribute(a, b, lo, hi, kind):
        weights = [max(1, min(12, len(norm(t)))) for t in tokens[a:b]]
        total = sum(weights)
        t = lo
        for j, weight in enumerate(weights, a):
            stop = hi if j == b - 1 else t + (hi - lo) * weight / total
            anchors[j] = Word(tokens[j], t, stop, kind)
            t = stop

    def estimated_scene():
        anchors.clear()
        lo = rec[0].start if rec else 0.0
        hi = rec[-1].end if rec else duration
        if hi - lo < len(tokens) * 0.045:
            lo, hi = 0.0, duration
        distribute(0, len(tokens), lo, hi, 'scene_estimate')

    if not anchors:
        estimated_scene()
    else:
        known = sorted(anchors)
        prev = -1
        lo = 0.0
        for nxt in known + [len(tokens)]:
            hi = anchors[nxt].start if nxt < len(tokens) else duration
            count = nxt - prev - 1
            if count:
                if hi - lo < count * 0.045:
                    estimated_scene()
                    break
                distribute(prev + 1, nxt, lo, hi, 'interpolated')
            if nxt < len(tokens):
                prev = nxt
                lo = anchors[nxt].end
    words = [anchors[i] for i in range(len(tokens))]
    if any(w.end - w.start < 0.035 for w in words) or any(a.end > b.start + 1e-6 for a, b in zip(words, words[1:])):
        estimated_scene()
        words = [anchors[i] for i in range(len(tokens))]
    return words


HEADER = '''[Script Info]
ScriptType: v4.00+
PlayResX: 1080
PlayResY: 1920
WrapStyle: 2
ScaledBorderAndShadow: yes
[V4+ Styles]
Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding
Style: Caption,DejaVu Sans,64,&H00FFFFFF,&H0000DFFF,&H00000000,&H80000000,-1,0,0,0,100,100,0,0,1,5,2,2,120,180,510,1
Style: Brand,DejaVu Sans,38,&H00C6F5AA,&H00FFFFFF,&H00000000,&H80000000,-1,0,0,0,100,100,0,0,1,3,1,8,80,80,155,1
Style: Title,DejaVu Sans,86,&H00FFFFFF,&H00FFFFFF,&H00000000,&HA0000000,-1,0,0,0,100,100,0,0,1,6,3,5,60,60,0,1
Style: Kicker,DejaVu Sans,54,&H0000DFFF,&H00FFFFFF,&H00000000,&HA0000000,-1,0,0,0,100,100,2,0,1,4,2,5,60,60,0,1
[Events]
Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text
'''


def text_width(text, size):
    try:
        return ImageFont.truetype(FONT_PATH, size).getlength(text)
    except OSError:
        return len(text) * size * 0.62   # font file missing (local tests): rough estimate


def layout(tokens):
    size = 64
    while size >= 12:
        def width(items):
            return text_width(' '.join(tokens[j] for j in items), size)
        indices = list(range(len(tokens)))
        if width(indices) <= SAFE_WIDTH:
            return size, [indices]
        candidates = [(indices[:n], indices[n:]) for n in range(1, len(indices))]
        valid = [pair for pair in candidates if all(width(line) <= SAFE_WIDTH for line in pair)]
        if valid:
            return size, list(min(valid, key=lambda pair: abs(width(pair[0]) - width(pair[1]))))
        size -= 2
    return 12, [list(range(len(tokens)))]


def wrap_title(title, max_width=900):
    """Wrap the episode title into at most three centred lines."""
    words = ass_text(title).upper().split()
    for size in range(86, 40, -4):
        lines, current = [], []
        for word in words:
            if current and text_width(' '.join(current + [word]), size) > max_width:
                lines.append(' '.join(current))
                current = []
            current.append(word)
        lines.append(' '.join(current))
        if len(lines) <= 3 and all(text_width(line, size) <= max_width for line in lines):
            return size, lines
    return 44, [' '.join(words)]


def caption_lines(scene_words, end, part, title):
    lines = [f'Dialogue: 0,0:00:00.00,{stamp(end)},Brand,,0,0,0,,ROAD TO DOOMSDAY · {part:03d}']
    # Title card for the first seconds: gives every reel a readable cover in the profile grid.
    card_end = min(3.2, end)
    size, rows = wrap_title(title)
    lines.append(f'Dialogue: 2,0:00:00.00,{stamp(card_end)},Kicker,,0,0,0,,{{\\an5\\pos(540,560)\\fad(0,350)}}PART {part}')
    lines.append(f'Dialogue: 2,0:00:00.00,{stamp(card_end)},Title,,0,0,0,,{{\\an5\\pos(540,{690 + 50 * (len(rows) - 1)})\\fs{size}\\fad(0,350)}}' + '\\N'.join(rows))
    groups = []
    for words in scene_words:
        group = []
        for w in words:
            if group and (len(group) >= 4 or w.start - group[-1].end > 0.45 or len(' '.join(x.word for x in group + [w])) > 25):
                groups.append(group)
                group = []
            group.append(w)
            if len(group) >= 3 and re.search(r'[.!?]$', w.word):
                groups.append(group)
                group = []
        if group:
            groups.append(group)
    for i, g in enumerate(groups):
        tokens = [ass_text(v.word).upper() for v in g]
        size, rows = layout(tokens)
        stop = min(end, g[-1].end + 0.08, groups[i + 1][0].start if i + 1 < len(groups) else end)
        for j, w in enumerate(g):
            start = max(0, w.start)
            finish = min(stop, g[j + 1].start if j + 1 < len(g) else stop)
            if finish - start < 0.02:
                finish = min(end, start + 0.05)

            def word(a):
                return (r'{\c&H0000DFFF&}' + tokens[a] + r'{\c&H00FFFFFF&}') if a == j else tokens[a]
            text = r'{\an2\pos(510,1410)\fs' + str(size) + '}' + r'\N'.join(' '.join(word(a) for a in row) for row in rows)
            lines.append(f'Dialogue: 1,{stamp(start)},{stamp(finish)},Caption,,0,0,0,,{text}')
    return lines


def loudness(path):
    cmd = ['ffmpeg', '-hide_banner', '-nostats', '-i', str(path), '-vn', '-af', 'loudnorm=I=-14:TP=-1.5:LRA=7:print_format=json', '-f', 'null', '-']
    r = subprocess.run(cmd, capture_output=True, text=True, check=True)
    blocks = re.findall(r'\{[^{}]*"input_i"[^{}]*\}', r.stderr, re.S)
    if not blocks:
        return None
    d = json.loads(blocks[-1])
    if not all(math.isfinite(float(d[k])) for k in ('input_i', 'input_tp', 'input_lra', 'input_thresh', 'target_offset')):
        return None
    return d


def tempo_filter(factor):
    parts = []
    while factor > 2:
        parts.append(2.0)
        factor /= 2
    while factor < 0.5:
        parts.append(0.5)
        factor /= 0.5
    parts.append(factor)
    return ','.join(f'atempo={v:.6f}' for v in parts)


def render(part, title, script, scenes, workdir, out_video, cfg):
    """scenes: [{'narration','image'}]. Writes the mp4 and returns a report dict."""
    import numpy as np
    import soundfile as sf
    from faster_whisper import WhisperModel
    from kokoro_onnx import Kokoro

    workdir.mkdir(parents=True, exist_ok=True)
    if ' '.join(s['narration'] for s in scenes).split() != script.split():
        raise RuntimeError('Scene text does not match the approved script')

    kokoro = Kokoro('models/kokoro.onnx', 'models/voices.bin')
    voices, natural = [], []
    for i, s in enumerate(scenes):
        samples, rate = kokoro.create(s['narration'], voice=cfg['voice'], speed=float(cfg['voice_speed']), lang='en-us')
        if not len(samples) or not np.isfinite(samples).all():
            raise RuntimeError('Voice synthesis returned no audio')
        path = workdir / f'voice_{i}.wav'
        sf.write(path, samples, rate)
        voices.append(path)
        natural.append(len(samples) / rate)
    total_natural = sum(natural)
    log(f'Voice: {total_natural:.1f}s of narration at natural speed')

    lo, hi = float(cfg['min_seconds']), float(cfg['max_seconds'])
    factor = 1.0
    if total_natural > hi - 1.0:
        factor = total_natural / (hi - 1.5)            # gently faster so the reel stays under a minute
    elif total_natural < lo + 0.5:
        factor = max(0.88, total_natural / (lo + 1.0))  # gently slower, never a drawl
    for _ in range(4):
        pcm, frames, speech = [], [], []
        for i, voice in enumerate(voices):
            path = workdir / f'tempo_{i}.wav'
            ffmpeg('-i', voice, '-af', tempo_filter(factor), '-ar', RATE, '-ac', 1, '-c:a', 'pcm_f32le', path)
            a, sr = sf.read(path, dtype='float32')
            speech.append(len(a) / RATE)
            n = max(1, math.ceil(len(a) / SPF))
            frames.append(n)
            pcm.append(np.pad(a, (0, n * SPF - len(a))))
        total = sum(frames) / FPS
        if total <= hi:
            break
        factor *= total / (hi - 1.5)
    narration_wav = workdir / 'narration.wav'
    sf.write(narration_wav, np.concatenate(pcm), RATE, subtype='FLOAT')

    model = WhisperModel('base.en', device='cpu', compute_type='int8', cpu_threads=4)
    scene_words, alignment, offset = [], [], 0.0
    timing_error_shown = []
    for i, (s, n) in enumerate(zip(scenes, frames)):
        probe = workdir / f'asr_{i}.wav'
        ffmpeg('-i', workdir / f'tempo_{i}.wav', '-ar', 16000, '-ac', 1, probe)
        try:
            # Hand Whisper the samples directly (no dependency on its own audio decoder).
            samples16k, _ = sf.read(probe, dtype='float32')
            segments, _ = model.transcribe(samples16k, language='en', word_timestamps=True, beam_size=3, condition_on_previous_text=False)
            recognized = [w for seg in segments for w in (seg.words or []) if w.word.strip()]
        except Exception as exc:   # timing hint only - never fatal
            log(f'Scene {i + 1}: speech timing unavailable ({type(exc).__name__}: {str(exc)[:200]}); spreading words evenly')
            if not timing_error_shown:
                timing_error_shown.append(True)
                traceback.print_exc()
            recognized = []
        words = align_words(s['narration'], recognized, speech[i])
        shifted = [Word(w.word, w.start + offset, w.end + offset, w.timing) for w in words]
        scene_words.append(shifted)
        alignment.extend({'scene': i + 1, 'word': w.word, 'start': round(w.start, 3), 'end': round(w.end, 3), 'timing': w.timing} for w in shifted)
        offset += n / FPS

    out_video = Path(out_video)
    captions = out_video.with_name('captions.ass')
    captions.write_text(HEADER + '\n'.join(caption_lines(scene_words, total, part, title)) + '\n', encoding='utf-8')

    # One pass: slow zoom/pan on each still, joined, captions burned in, Instagram-ready encode.
    inputs, chains = [], []
    for i, (s, n) in enumerate(zip(scenes, frames)):
        inputs += ['-i', s['image']]
        p = f'on/{max(1, n - 1)}'
        moves = [(f'1.03+0.17*{p}', '(iw-iw/zoom)/2', '(ih-ih/zoom)/2'),
                 (f'1.20-0.16*{p}', '(iw-iw/zoom)/2', '(ih-ih/zoom)/2'),
                 ('1.16', f'(iw-iw/zoom)*{p}', '(ih-ih/zoom)/2'),
                 ('1.16', '(iw-iw/zoom)/2', f'(ih-ih/zoom)*(1-{p})')]
        z, x, y = moves[i % 4]
        chains.append(f"[{i}:v]scale=2160:3840,zoompan=z='{z}':x='{x}':y='{y}':d={n}:s={W}x{H}:fps={FPS},setsar=1[v{i}]")
    ass_path = str(captions).replace('\\', '/').replace(':', '\\:')
    joined = ''.join(f'[v{i}]' for i in range(len(scenes)))
    chains.append(f"{joined}concat=n={len(scenes)}:v=1:a=0,ass='{ass_path}',scale={W}:{H}:in_range=auto:out_range=tv,format=yuv420p[v]")
    measured = loudness(narration_wav)
    af = 'loudnorm=I=-14:TP=-1.5:LRA=7'
    if measured:
        af += (f':measured_I={measured["input_i"]}:measured_TP={measured["input_tp"]}:measured_LRA={measured["input_lra"]}'
               f':measured_thresh={measured["input_thresh"]}:offset={measured["target_offset"]}:linear=true')
    ffmpeg(*inputs, '-i', narration_wav, '-filter_complex', ';'.join(chains),
           '-map', '[v]', '-map', f'{len(scenes)}:a:0', '-af', af, '-t', f'{total:.3f}',
           '-c:v', 'libx264', '-preset', 'veryfast', '-profile:v', 'high', '-level:v', '4.0', '-crf', '23',
           '-maxrate', '6M', '-bufsize', '12M', '-r', FPS, '-g', FPS * 2, '-keyint_min', FPS, '-sc_threshold', '0',
           '-flags', '+cgop', '-pix_fmt', 'yuv420p', '-color_range', 'tv', '-colorspace', 'bt709',
           '-color_primaries', 'bt709', '-color_trc', 'bt709',
           '-c:a', 'aac', '-b:a', '128k', '-ar', RATE, '-ac', 2,
           '-movflags', '+faststart', '-map_metadata', '-1', out_video)

    probe = json.loads(subprocess.check_output(['ffprobe', '-v', 'error', '-show_streams', '-show_format', '-of', 'json', str(out_video)]))
    video = next(s for s in probe['streams'] if s['codec_type'] == 'video')
    final = float(probe['format']['duration'])
    if (video['width'], video['height']) != (W, H) or not any(s['codec_type'] == 'audio' for s in probe['streams']):
        raise RuntimeError('Rendered file has the wrong shape or no audio')
    if not 5 < final <= 90:
        raise RuntimeError(f'Rendered duration {final:.1f}s is not usable')
    report = {
        'renderer_version': VERSION, 'part': part, 'duration_seconds': round(final, 3), 'tempo_factor': round(factor, 4),
        'natural_voice_seconds': round(total_natural, 2), 'scenes': len(scenes), 'words': len(alignment),
        'exact_timing_anchors': sum(w['timing'] == 'whisper_exact' for w in alignment),
        'bytes': out_video.stat().st_size, 'video_sha256': hashlib.sha256(out_video.read_bytes()).hexdigest(),
        'within_target': lo <= final <= 60,
    }
    out_video.with_name('caption_alignment.json').write_text(json.dumps(alignment, ensure_ascii=False), encoding='utf-8')
    log('Rendered', out_video.name, f'{final:.1f}s', f'{report["bytes"] / 1e6:.1f} MB', f'tempo x{factor:.3f}')
    return report
