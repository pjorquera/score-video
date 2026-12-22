"""Tempo map, order of the bars and synchronisation with the audio."""
from __future__ import annotations

from pathlib import Path
import subprocess

import mido
import numpy as np

from .errors import ScoreVideoError


def read_tempo(path: Path) -> dict:
    m = mido.MidiFile(path)
    tempos, onsets, end = {0: 500000}, [], 0
    for track in m.tracks:
        a = 0
        for msg in track:
            a += msg.time
            if msg.type == 'set_tempo':
                tempos[a] = msg.tempo
            elif msg.type == 'note_on' and msg.velocity:
                onsets.append(a/m.ticks_per_beat)
            if msg.type in ('note_on', 'note_off'):
                end = max(end, a)
    tq, ts, u, prev = [], [], 500000, 0
    for a in sorted(tempos):
        ts.append((ts[-1] if ts else 0.0)+(a-prev)/m.ticks_per_beat*u/1e6)
        tq.append(a/m.ticks_per_beat)
        prev, u = a, tempos[a]
    tq.append(tq[-1]+1e5)
    ts.append(ts[-1]+1e5*u/1e6)
    return dict(q=np.array(tq), s=np.array(ts), onsets=np.interp(sorted(onsets), tq, ts), end=end/m.ticks_per_beat)


def play_order(score: dict, midi_end: float, text: str | None) -> list[int]:
    """Measure indexes in the order they sound. Repeats need an explicit bar_order."""
    labels = score['labels']
    if text:
        order: list[int] = []
        for chunk in str(text).split(','):
            a, _, b = chunk.strip().partition('-')
            try:
                i, j = labels.index(a.strip()), labels.index((b or a).strip())
            except ValueError:
                raise ScoreVideoError(f'bar_order: unknown bar in "{chunk.strip()}"') from None
            order += range(i, j+1)
    else:
        order = list(range(len(labels)))
    total = sum(score['lengths'][i] for i in order)
    if midi_end > total+.26:
        raise ScoreVideoError(f'the MIDI lasts {midi_end:g} quarter notes but the bars add up to {total:g}. '
                              'If the score has repeats, set bar_order in score-video.toml, e.g. "1-8, 1-7, 9-40".')
    return order


def audio_duration(path: Path) -> float:
    return float(subprocess.check_output(['ffprobe', '-v', 'error', '-show_entries', 'format=duration', '-of', 'csv=p=0', str(path)]))


def measure_offset(path: Path, onsets: np.ndarray) -> dict:
    """Delay of the audio relative to the MIDI, from the spectral flux at the written onsets."""
    raw = subprocess.check_output(['ffmpeg', '-v', 'error', '-i', str(path), '-ac', '1', '-ar', '48000', '-f', 'f32le', '-'])
    y, hop, win = np.frombuffer(raw, np.float32), 480, np.hanning(2048)
    spec = np.array([np.abs(np.fft.rfft(y[k:k+2048]*win))[:400] for k in range(0, len(y)-2048, hop)], np.float32)
    flux = np.maximum(np.diff(np.log1p(20*spec), axis=0), 0).sum(1)
    flux -= np.convolve(flux, np.ones(50)/50, 'same')

    def best(sel, lags):
        scores = []
        for lag in lags:
            k = np.round(sel*100).astype(int)-2+lag            # the analysis window anticipates by 20 ms
            k = k[(k >= 0) & (k < len(flux))]
            scores.append(flux[k].mean() if len(k) else -1)
        j = int(np.argmax(scores))
        return lags[j]/100, float(scores[j]/(flux.std()+1e-9))
    offset, strength = best(onsets, range(-100, 500))
    around, drift = round(offset*100), []
    for chunk in np.array_split(onsets, 8):
        if len(chunk) >= 20:
            drift.append(best(chunk, range(around-25, around+26))[0]-offset)
    return dict(offset=0.0 if abs(offset) < .04 else round(offset, 2), measured=offset, strength=strength,
                drift=max(map(abs, drift), default=0.0))


def timeline(pr: dict) -> None:
    """Add played bars (measure, start, pass) and runs: stretches that stay on one system."""
    lengths, q, seen, bars = pr['score']['lengths'], 0.0, {}, []
    owner = [i for i, s in enumerate(pr['systems']) for _ in s['bars']]
    pr['sec'] = lambda x: np.interp(x, pr['tempo']['q'], pr['tempo']['s'])+pr['offset']
    for m in pr['order']:
        seen[m] = seen.get(m, 0)+1
        bars.append(dict(m=m, q=q, n=lengths[m], t=float(pr['sec'](q)), rep=seen[m], sys=owner[m]))
        q += lengths[m]
    pr['bars'], pr['end_q'] = bars, q
    runs: list[list] = []
    for b in bars:
        if runs and runs[-1][-1]['sys'] == b['sys'] and runs[-1][-1]['m']+1 == b['m']:
            runs[-1].append(b)
        else:
            runs.append([b])
    pr['runs'] = runs


def bar_time(pr: dict, text: str) -> list[float]:
    """Times of bar '12', '12.5' (halfway) or '12@2' (second time through)."""
    label, _, rep = str(text).strip().replace(',', '.').partition('@')      # spreadsheets may write 80,5
    labels, frac = pr['score']['labels'], 0.0
    if label not in labels:
        whole, _, dec = label.partition('.')
        if whole not in labels or not dec.isdigit():
            raise ScoreVideoError(f'unknown bar "{text}"')
        label, frac = whole, float('0.'+dec)
    hits = [b for b in pr['bars'] if labels[b['m']] == label and (not rep or b['rep'] == int(rep))]
    if not hits:
        raise ScoreVideoError(f'bar "{text}" is never played')
    return [float(pr['sec'](b['q']+frac*b['n'])) for b in hits]

