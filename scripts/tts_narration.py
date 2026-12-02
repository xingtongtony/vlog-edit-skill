"""Narration spoken by a clone of the user's own voice, written as the narration.json that edl_builder.use_narration()
reads (the same format narration_cut.py writes for the user's own recordings).

usage: ~/.venvs/tts/bin/python tts_narration.py <edl.json> <out dir> --ref <wav> --ref-text "<what the wav says>"
           [--takes 2] [--only 2,5] [--engine qwen3|voxcpm2] [--say "<paragraph start>=<spoken form>" ...]
           [--reuse <earlier out dir>]   paragraphs whose text is unchanged keep that cut's chosen take (new numbering ok)
           [--from-takes]                 no generation: re-pick, pace and time the takes on disk

The user asked for it (Hong Kong, 2026-11-14: "用模拟我的嗓音去帮我把 script 部分的配音配了"); before that the rule was
"no AI voice in a final cut". What makes a clone sound like the person and not like a machine:
  * the reference is the user's own narration voice: a paragraph they recorded for Bali (recordings/v7, a quiet room,
    a phone ~20 cm away, stumbles already cut) - not street talk to the action cam, whose wind and traffic the model
    copies along with the voice;
  * Qwen3-TTS-12Hz-1.7B-Base (Apache-2.0) cloning in context: the reference audio and its exact words go in before the
    new paragraph, so pace, pitch range and the user's habits carry over. Measured on one line against the user's
    Bali paragraphs (Hong Kong, 2026-11-14) with Qwen3's own speaker encoder - two real paragraphs of the user score
    0.989-0.995 against each other: Qwen3 0.985-0.987, every word right, ~6 s of compute per second of speech;
    VoxCPM2 (openbmb, 48 kHz) 0.981-0.985, one syllable in twenty misheard, 25-100 s per second. VoxCPM2 stays
    available (--engine voxcpm2);
  * every paragraph is generated whole (sentence by sentence resets the melody at each join), several times, and the
    best take is kept: the CTC model writes down what each take says and it is matched to the script by sound (a
    take that drops, repeats or invents a word loses), the speaker encoder compares it with the reference, long
    silences and a pace off the user's (3.6-4.4 syllables / s in their Bali paragraphs) count against it;
  * the user's rhythm: in their Bali paragraphs the pauses inside a paragraph have a median of 0.30-0.52 s and they
    say 4.6-6.3 syllables / s between pauses (3.6-4.9 overall); the clone said 6.4 / s with 0.28 s pauses (5.2
    overall) on one take and 4.4 / s on the next - fluent, but often hurried, which is half of what makes a voice
    sound synthetic. pace() brings each take only as far as the user's rhythm: pauses stretched until their median is
    ~0.45 s (x1.7 at most, none past 0.75 s), then the take slowed (ffmpeg atempo, pitch kept, 8 % at most) to
    4.4 syllables / s overall;
  * numbers go to the model as they are read (2024 -> 二零二四), the subtitles keep the digits;
  * every take is levelled like the user's recordings (narration_cut.SPEECH_RMS) and timed character by character
    with narration_align.realize(), so subtitles start on their first spoken character.
Takes and scores: <out>/takes/pNN_kK.wav and <out>/takes.json. Listen to the winners before rendering a cut.
"""
import argparse, difflib, json, os, re, sys, time
import numpy as np
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import narration_align as na

SR = 48000
SPEECH_RMS = 10 ** (-20 / 20)                       # as narration_cut.py
CLEAN = re.compile(r'[\s，。！？；：、,.!?;:"“”‘’…—]')   # as edl_builder._rec_lines
MODELS = {'qwen3': os.path.expanduser('~/.cache/vlog-models/Qwen3-TTS-1.7B-Base'),   # scripts/fetch_model.sh
          'voxcpm2': os.path.expanduser('~/.cache/vlog-models/VoxCPM2-bf16')}

def paragraphs(edl):
    """The narration paragraphs of an EDL in the order use_narration() numbers them."""
    seen = {}
    for v in json.load(open(edl))['vo']:
        if 'para_text' in v: seen.setdefault(v['para'], v['para_text'])
    return [seen[k] for k in sorted(seen)]

def spoken(text, say):
    for a, b in say:
        if text.startswith(a): return b
    return na.numerals(text).replace('“', '').replace('”', '')

def load16(y, sr):
    import scipy.signal as ss
    from math import gcd
    g = gcd(sr, 16000); return ss.resample_poly(y, 16000 // g, sr // g).astype(np.float32)

def score(ctc, y, sr, text):
    """How well a take says `text`: (similarity of what was heard to the script by sound, longest pause, pace)."""
    x = load16(y, sr); H = ctc.heard(x)
    want = [na.key(c) for c in re.sub(r'[A-Za-z]+', '', CLEAN.sub('', na.numerals(text)))]
    got = [na.key(c) for c, _, _ in H]
    sim = difflib.SequenceMatcher(None, want, got, autojunk=False).ratio()
    env = na.energy(x); thr = max(np.percentile(env, 10) + 12, -50); loud = env > thr
    idx = np.where(loud)[0]; gaps = np.diff(idx) * na.HOP if len(idx) > 1 else np.array([0.0])
    speech = (idx[-1] - idx[0]) * na.HOP if len(idx) > 1 else 0.0
    pace = len(want) / speech if speech else 0.0
    return sim, float(gaps.max()), pace, ''.join(c for c, _, _ in H)

def resample(y, a, b):
    if a == b: return y.astype(np.float32)
    import scipy.signal as ss
    from math import gcd
    g = gcd(a, b); return ss.resample_poly(y, b // g, a // g).astype(np.float32)

class Voice:
    """The speaker encoder of Qwen3-TTS (an ECAPA-style network): cosine similarity of a take to the reference."""
    def __init__(self, model):
        self.m = model
    def emb(self, y, sr):
        import mlx.core as mx
        e = np.array(self.m.extract_speaker_embedding(mx.array(resample(y, sr, 24000)), 24000)).reshape(-1)
        return e / np.linalg.norm(e)

PAUSE_MEDIAN, PAUSE_STRETCH, PAUSE_MAX, PACE, SLOWEST = 0.45, 1.7, 0.75, 4.4, 0.92

def _env(y, sr):
    hop = int(sr * 0.02); n = len(y) // hop
    return 20 * np.log10(np.sqrt(np.mean(y[:n * hop].reshape(n, hop) ** 2, axis=1)) + 1e-9), hop

def pace(y, sr, text):
    """The user's rhythm (see the docstring), only as far as this take needs it: pauses stretched until their median is
    PAUSE_MEDIAN (x PAUSE_STRETCH at most, none stretched past PAUSE_MAX), then the take slowed to PACE overall."""
    import subprocess, tempfile
    env, hop = _env(y, sr)
    thr = max(np.percentile(env, 10) + 12, -50); loud = env > thr; idx = np.where(loud)[0]
    runs = []
    if len(idx) > 1:
        f = idx[0]
        while f < idx[-1]:
            if loud[f]: f += 1; continue
            g = f
            while g < idx[-1] and not loud[g]: g += 1
            if (g - f) * 0.02 >= 0.12: runs.append((f, g))
            f = g
    med = float(np.median([(g - f) * 0.02 for f, g in runs])) if runs else PAUSE_MEDIAN
    stretch = min(PAUSE_STRETCH, max(1.0, PAUSE_MEDIAN / med))
    out, pos = [], 0
    for f, g in runs:
        run = (g - f) * 0.02; extra = min(max(run, PAUSE_MAX), run * stretch) - run
        if extra > 0.02:
            mid = (f + g) // 2 * hop; out.append(y[pos:mid]); pos = mid
            room = y[f * hop + hop: max(f * hop + 2 * hop, g * hop - hop)]          # the pause's own floor, looped
            k = int(extra * sr); out.append(np.resize(room, k) if len(room) else np.zeros(k, np.float32))
    out.append(y[pos:]); y = np.concatenate(out).astype(np.float32)
    env, hop = _env(y, sr); on = np.where(env > thr)[0]
    span = (on[-1] - on[0]) * 0.02 if len(on) > 1 else len(y) / sr
    n = len(CLEAN.sub('', re.sub(r'[A-Za-z]+', '中中', na.numerals(text))))          # a Latin word ~ two syllables
    tempo = max(SLOWEST, min(1.0, PACE / (n / span))) if span else 1.0
    if tempo > 0.995: return y
    with tempfile.TemporaryDirectory() as t:
        import soundfile as sf
        sf.write(f'{t}/a.wav', y, sr, subtype='FLOAT')
        subprocess.run(['/opt/homebrew/bin/ffmpeg', '-v', 'error', '-y', '-i', f'{t}/a.wav', '-af', f'atempo={tempo:.3f}',
                        '-c:a', 'pcm_f32le', f'{t}/b.wav'], check=True)
        y, _ = sf.read(f'{t}/b.wav', dtype='float32')
    return y

def trim_level(y, sr):
    """Cut leading / trailing silence to 0.12 s, level the speech like the user's recordings, peak at most -2 dBFS."""
    env = 20 * np.log10(np.sqrt(np.convolve(y ** 2, np.ones(int(sr * 0.02)) / int(sr * 0.02), 'same')) + 1e-9)
    thr = max(np.percentile(env, 10) + 12, -50); on = np.where(env > thr)[0]
    if len(on): y = y[max(0, on[0] - int(0.12 * sr)): on[-1] + int(0.12 * sr)]
    sp = y[np.abs(y) > 0.01]; g = SPEECH_RMS / (np.sqrt(np.mean(sp ** 2)) + 1e-9) if len(sp) else 1.0
    y = y * g; pk = np.max(np.abs(y)); y = y * min(1.0, 10 ** (-2 / 20) / pk) if pk > 0 else y
    fade = int(0.01 * sr); y[:fade] *= np.linspace(0, 1, fade); y[-fade:] *= np.linspace(1, 0, fade)
    return y.astype(np.float32)

def timing(ctc, y, sr, text):
    """chars ([start, end] of every subtitle character, as narration_cut.py) and pieces (one per clause)."""
    dur = len(y) / sr; x = load16(y, sr)
    r = na.realize(ctc, x, text) or {'chars': []}
    known = {}
    for i, t in r['chars']: known.setdefault(i, t)
    idx = [i for i, ch in enumerate(text) if not CLEAN.match(ch)]
    ts = [known.get(i) for i in idx]
    if ts and ts[0] is None: ts[0] = 0.1
    anchors = [m for m, v in enumerate(ts) if v is not None] + [len(ts)]
    for m0, m1 in zip(anchors, anchors[1:]):           # digits after the first, Latin letters, missed characters
        hi = ts[m1] if m1 < len(ts) else dur - 0.1
        for m in range(m0 + 1, m1): ts[m] = ts[m0] + (hi - ts[m0]) * (m - m0) / (m1 - m0)
    for m in range(1, len(ts)): ts[m] = max(ts[m], ts[m - 1])
    chars = [[round(ts[m], 3), round(ts[m + 1] if m + 1 < len(ts) else dur - 0.1, 3)] for m in range(len(ts))]
    pieces, k = [], 0
    for clause in re.findall(r'[^，。！？；：]+[，。！？；：]?', text):
        n = len(CLEAN.sub('', clause))
        if n and k < len(chars): pieces.append([clause, chars[k][0], chars[min(k + n, len(chars)) - 1][1]])
        k += n
    return chars, pieces, r.get('heard', '')

def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('edl'); ap.add_argument('out')
    ap.add_argument('--ref', required=True); ap.add_argument('--ref-text', required=True)
    ap.add_argument('--takes', type=int, default=2); ap.add_argument('--only', default='')
    ap.add_argument('--engine', default='qwen3', choices=list(MODELS)); ap.add_argument('--say', action='append', default=[])
    ap.add_argument('--timesteps', type=int, default=16); ap.add_argument('--cfg', type=float, default=2.0)
    ap.add_argument('--from-takes', action='store_true', help='no generation: re-pick, pace and time the takes on disk')
    ap.add_argument('--reuse', default='', help='an earlier out dir: paragraphs with the same text keep its takes')
    a = ap.parse_args()
    import mlx.core as mx
    import soundfile as sf
    from mlx_audio.tts.utils import load
    say = [s.split('=', 1) for s in a.say]
    paras = paragraphs(a.edl); only = {int(x) for x in a.only.split(',') if x}
    os.makedirs(os.path.join(a.out, 'takes'), exist_ok=True)
    ctc = na.CTC(); nj = os.path.join(a.out, 'narration.json'); tj = os.path.join(a.out, 'takes.json')
    if a.from_takes:
        result, log = json.load(open(nj)), json.load(open(tj))
        for n, text in enumerate(paras, 1):
            if (only and n not in only) or str(n) not in log: continue
            best = max(log[str(n)], key=lambda t: t['q']); y, sr = sf.read(best['wav'], dtype='float32')
            y = trim_level(pace(resample(y, sr, SR), SR, text), SR)
            wav = os.path.join(a.out, f'p{n:02d}.wav'); sf.write(wav, y, SR, subtype='PCM_16')
            chars, pieces, heard = timing(ctc, y, SR, text)
            result[str(n)].update({'dur': round(len(y) / SR, 3), 'pieces': pieces, 'chars': chars, 'heard': heard, 'wav': os.path.abspath(wav)})
            result[str(n)]['tts']['take'] = best['k']; print(f'p{n:02d} paced: {len(y) / SR:.1f}s', flush=True)
        json.dump(result, open(nj, 'w'), ensure_ascii=False, indent=1); return
    model = load(MODELS[a.engine])
    voice = Voice(model if a.engine == 'qwen3' else load(MODELS['qwen3']))
    ref0, rsr = sf.read(a.ref, dtype='float32')
    if ref0.ndim > 1: ref0 = ref0.mean(axis=1)
    ref = resample(ref0, rsr, model.sample_rate); ref_emb = voice.emb(ref0, rsr)
    def gen(line):
        if a.engine == 'qwen3':
            return model.generate(line, ref_audio=mx.array(ref), ref_text=a.ref_text, lang_code='chinese')
        return model.generate(line, ref_audio=mx.array(ref), prompt_audio=mx.array(ref), prompt_text=a.ref_text,
                              inference_timesteps=a.timesteps, cfg_value=a.cfg)
    result = json.load(open(nj)) if os.path.exists(nj) else {}
    log = json.load(open(tj)) if os.path.exists(tj) else {}
    old = {}                                    # --reuse: text -> (narration entry, takes) of an earlier cut
    if a.reuse:
        rn, rt = (json.load(open(os.path.join(a.reuse, f))) for f in ('narration.json', 'takes.json'))
        old = {v['text']: (v, rt[k]) for k, v in rn.items() if k in rt}
    for n, text in enumerate(paras, 1):
        if only and n not in only: continue
        if text in old:
            result[str(n)], log[str(n)] = dict(old[text][0]), old[text][1]
            json.dump(result, open(nj, 'w'), ensure_ascii=False, indent=1); json.dump(log, open(tj, 'w'), ensure_ascii=False, indent=1)
            print(f'p{n:02d} reused  {text[:30]}', flush=True); continue
        line = spoken(text, say); takes = []
        if a.from_takes:
            takes = log[str(n)]
        for k in range(0 if a.from_takes else a.takes):
            mx.random.seed(1000 * n + k); t0 = time.time()
            y = np.concatenate([np.array(r.audio, dtype=np.float32) for r in gen(line)]); sr = model.sample_rate
            sim, gap, rate, heard = score(ctc, y, sr, text); spk = float(ref_emb @ voice.emb(y, sr))
            # the words first; then the voice (0.98-0.99, so a hundredth matters); a pause longer than 0.9 s or a pace
            # off the user's 3.4-5 / s costs
            q = sim + 3 * (spk - 0.98) - max(0.0, gap - 0.9) * 0.1 - max(0.0, 3.4 - rate, rate - 5.0) * 0.05
            p = os.path.join(a.out, 'takes', f'p{n:02d}_k{k}.wav'); sf.write(p, y, sr)
            takes.append({'k': k, 'wav': p, 'sim': round(sim, 3), 'voice': round(spk, 4), 'gap': round(gap, 2), 'pace': round(rate, 2), 'q': round(q, 3),
                          'dur': round(len(y) / sr, 2), 'heard': heard})
            print(f'p{n:02d} take {k}: words {sim:.3f} voice {spk:.4f} longest pause {gap:.2f}s pace {rate:.2f}/s ({time.time() - t0:.0f}s)', flush=True)
        best = max(takes, key=lambda t: t['q'])
        y, sr = sf.read(best['wav'], dtype='float32')
        y = trim_level(pace(resample(y, sr, SR), SR, text), SR)
        wav = os.path.join(a.out, f'p{n:02d}.wav'); sf.write(wav, y, SR, subtype='PCM_16')
        chars, pieces, heard = timing(ctc, y, SR, text)
        result[str(n)] = {'wav': os.path.abspath(wav), 'dur': round(len(y) / SR, 3), 'text': text, 'pieces': pieces,
                          'chars': chars, 'heard': heard, 'tts': {'engine': a.engine, 'take': best['k'], 'words': best['sim'], 'voice': best['voice'], 'spoken': line}}
        log[str(n)] = takes
        json.dump(result, open(nj, 'w'), ensure_ascii=False, indent=1); json.dump(log, open(tj, 'w'), ensure_ascii=False, indent=1)
        print(f'p{n:02d} -> take {best["k"]} ({len(y) / SR:.1f}s)  {text[:30]}', flush=True)
    print(f'{len(result)} paragraphs, {sum(r["dur"] for r in result.values()) / 60:.1f} min', flush=True)

if __name__ == '__main__':
    main()
