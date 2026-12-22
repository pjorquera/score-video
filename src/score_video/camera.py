"""The camera plan and the movement derived from it."""
from __future__ import annotations

import csv
import io
import itertools
from pathlib import Path

import numpy as np

from .errors import ScoreVideoError
from .layout import find_view, head_columns
from .timing import bar_time

REF_SPACE = 1.79            # staff space (pt) for which the optical constants below were tuned
MIN_BARS = 3.0              # narrowest close-up, in average bars; narrower ones make the camera race
END_ZOOM = 0.16             # how much wider the picture gets over a held ending
ANTICIPATION = 0.35         # seconds: the camera leaves early so that it arrives with the bar


def draft_camera(pr: dict) -> list[dict]:
    """First proposal: follow the busiest instruments, change rarely, open up for tuttis."""
    score, bars, groups = pr['score'], pr['bars'], pr['score']['groups']
    act = np.zeros((len(groups), len(bars)))
    for j, b in enumerate(bars):
        for gi, g in enumerate(groups):
            on = {(p, o) for p in g['parts'] for s in range(1, score['parts'][p]['staves']+1)
                  for o, _ in score['notes'].get((p, s, b['m']), [])}
            act[gi, j] = min(len(on)/max(1, len({p for p, _ in on})), 8)/8 if on else 0
    live = act > 0
    entry = np.array([[live[g, j] and not live[g, max(0, j-2):j].any() for j in range(len(bars))] for g in range(len(groups))])
    gain = act+.7*entry
    states = [(g, g) for g in range(len(groups))]
    for _, grp in itertools.groupby(range(len(groups)), key=lambda g: groups[g]['family']):
        idx = list(grp)
        states += [(a, b) for a in idx for b in idx if 0 < b-a <= 4]
    states.append((-1, -1))
    value = np.zeros((len(states), len(bars)))
    for s, (a, b) in enumerate(states):
        if a < 0:
            value[s] = np.where(live.mean(0) >= .72, 1.6, -.5)
        else:
            value[s] = gain[a:b+1].sum(0)/(b-a+1)**.65-.6*(~live[a:b+1]).mean(0)
    cost, back = value[:, 0], np.zeros((len(states), len(bars)), int)
    for j in range(1, len(bars)):
        switch = .6 if bars[j]['sys'] != bars[j-1]['sys'] else 1.1
        k = int(np.argmax(cost))
        back[:, j] = np.where(cost >= cost[k]-switch, np.arange(len(states)), k)
        cost = np.maximum(cost, cost[k]-switch)+value[:, j]
    path = [int(np.argmax(cost))]
    for j in range(len(bars)-1, 0, -1):
        path.append(int(back[path[-1], j]))
    path.reverse()
    start = next((j for j, b in enumerate(bars) if b['t'] >= 5.5), 0)  # hold the title page
    label = lambda b: score['labels'][b['m']]+(f"@{b['rep']}" if b['rep'] > 1 else '')
    rows, prev = [dict(bar=label(bars[0]), view='page')], None
    for j in range(start, len(bars)):
        if path[j] != prev:
            a, b = states[path[j]]
            view = 'system' if a < 0 else groups[a]['id'] if a == b else f"{groups[a]['id']}..{groups[b]['id']}"
            if j or start:
                rows.append(dict(bar=label(bars[j]), view=view))
            prev = path[j]
    if len(bars) > 8 and label(bars[-1]) != rows[-1]['bar']:
        rows.append(dict(bar=label(bars[-1]), view='page'))
    return rows


def write_camera(path: Path, rows: list[dict]) -> None:
    with open(path, 'w', newline='', encoding='utf-8') as fh:
        out = csv.DictWriter(fh, ['bar', 'view'], lineterminator='\n')
        out.writeheader()
        out.writerows(rows)


def read_camera(path: Path, pr: dict) -> list[tuple]:
    """Shots as (time, view, min_bars). Any column other than bar, view and min_bars is a comment."""
    raw = path.read_bytes()
    try:
        text = raw.decode('utf-8-sig')
    except UnicodeDecodeError:
        text = raw.decode('cp1252', 'replace')                 # Excel on Windows
    header = text.partition('\n')[0]
    delimiter = max(',;\t', key=header.count)                  # Excel writes ; where the decimal sign is a comma
    reader = csv.DictReader(io.StringIO(text, newline=''), delimiter=delimiter)
    reader.fieldnames = [(name or '').strip().lower() for name in reader.fieldnames or []]
    if not {'bar', 'view'} <= set(reader.fieldnames):
        raise ScoreVideoError(f'{path.name}: the first line must be the header "bar,view"')
    shots = []
    for r in reader:
        bar, view, narrow = ((r.get(k) or '').strip() for k in ('bar', 'view', 'min_bars'))
        if not bar and not view:
            continue
        try:
            if not bar or not view:
                raise ScoreVideoError('both bar and view are needed')
            times, view = bar_time(pr, bar), view.lower() if view.lower() in ('page', 'system') else view
            if view not in ('page', 'system') and not any(find_view(s, view) for s in pr['systems']):
                known = list(dict.fromkeys(x['name'] for s in pr['systems'] for x in s['names']))
                raise ScoreVideoError(f'unknown view "{view}". Use page, system or these staves: {", ".join(known)}')
            try:
                width = float(narrow.replace(',', '.')) if narrow else MIN_BARS
            except ValueError:
                raise ScoreVideoError(f'min_bars "{narrow}" is not a number') from None
            shots += [(t, view, width) for t in times]
        except ScoreVideoError as exc:
            raise ScoreVideoError(f'{path.name}, line {reader.line_num}: {exc}') from None
    if not shots:
        raise ScoreVideoError(f'{path.name} has no shots')
    return sorted(shots)


def smooth(z: np.ndarray, seconds: float, fps: float) -> np.ndarray:
    sigma = seconds*fps
    r = max(1, int(4*sigma+.5))
    k = np.exp(-.5*(np.arange(-r, r+1)/max(sigma, 1e-6))**2)
    k /= k.sum()
    z = np.asarray(z, float)
    pad = np.pad(z, [(0, 0)]*(z.ndim-1)+[(r, r)], mode='edge')
    f = lambda v: np.convolve(v, k, 'valid')
    return f(pad) if z.ndim == 1 else np.apply_along_axis(f, -1, pad)


def build_runs(pr: dict, shots: list[tuple], fps: float, aspect: float = 16/9) -> tuple[list[float], list[dict]]:
    score, sec, colors = pr['score'], pr['sec'], pr['cfg']['style']['colors']
    T = np.arange(int(pr['length']*fps))/fps
    q = np.interp(T-pr['offset'], pr['tempo']['s'], pr['tempo']['q'])
    cuts = [0.0]+[r[0]['t'] for r in pr['runs'][1:]]+[pr['length']+1]
    starts, out = np.array([s[0] for s in shots]), []
    closing = max(starts[-1], float(sec(pr['end_q']))-2) if pr['hold'] else np.inf     # the final zoom out starts here
    exact = 0
    for k, run in enumerate(pr['runs']):
        g = pr['systems'][run[0]['sys']]
        sp, (pw, ph) = g['space'], pr['sizes'][g['page']]
        u, S = sp/REF_SPACE, len(g['staves'])
        # beat -> x, from the noteheads themselves
        Q, X = [], []
        for b in run:
            j = b['m']-g['first']
            left, anchors = g['bars'][j-1] if j else None, {}
            for i, ps in enumerate(g['players']):
                on = sorted({o for pq in ps for o, _ in score['notes'].get((*pq, b['m']), [])})
                xs = head_columns(g, i, j)
                if on and len(on) == len(xs):
                    for o, x in zip(on, xs):
                        anchors.setdefault(o, []).append(x)
            exact += bool(anchors)
            pts = [(o, float(np.median(v))) for o, v in sorted(anchors.items())]
            if not pts or pts[0][0] > 0:
                pts.insert(0, (0.0, left+2.8*sp if left else g['x0']+9*sp))
            prev = -1.0
            for o, x in pts:
                if x > prev:
                    Q.append(b['q']+o)
                    X.append(x)
                    prev = x
        Q.append(run[-1]['q']+run[-1]['n']-1e-4)
        X.append(g['bars'][run[-1]['m']-g['first']])
        sel = (T >= cuts[k]-1) & (T < cuts[k+1]+1)
        t, xp = T[sel], np.interp(q[sel], Q, X)
        act = np.zeros((S, len(t)), np.float32)
        for i, ps in enumerate(g['players']):
            for b in run:
                for pq in ps:
                    for o, d in score['notes'].get((*pq, b['m']), []):
                        a, z = float(sec(b['q']+o)), float(sec(b['q']+o+d))
                        act[i, (t >= a-.03) & (t < max(z, a+.22))] = 1
        lo, hi = np.searchsorted(starts, cuts[k]-1e-3), np.searchsorted(starts, cuts[k+1]-1e-3)-1
        if lo >= len(starts) or starts[lo] > cuts[k]+.01:
            lo -= 1                                            # the previous shot continues on this system
        lo = max(lo, 0)
        idx = np.clip(np.searchsorted(starts, t+ANTICIPATION, 'right')-1, lo, max(lo, hi))
        bar_w = (g['bars'][-1]-g['x0']-8*sp)/len(g['bars'])
        C, focus, rest = np.zeros((3, len(t))), np.zeros((S, len(t)), np.float32), np.zeros(len(t), np.float32)
        for s in np.unique(idx):
            f = idx == s
            t0, view, min_bars = shots[s]
            span = (0, S-1) if view in ('page', 'system') else find_view(g, view)
            if span is None:
                print(f"  note: {view} is not shown on page {g['page']+1}; using the whole system there")
                view, span = 'system', (0, S-1)
            whole = view in ('page', 'system')
            if view == 'page':
                y0, y1 = 0, ph
            else:
                pad = (3 if whole else 5)*u
                y0, y1 = g['lim'][span[0]]-pad, g['lim'][span[1]+1]+pad
            w = max((y1-y0)*aspect, min_bars*bar_w, 45*sp)
            if whole:
                w = max(w, pw)
            ww = w*1.06*(1-np.clip((np.minimum(t[f], closing)-t0)*.010, 0, .06))    # slow push-in
            m = 10*u
            cx = np.where(ww >= pw*.9, pw/2, np.clip(xp[f]+.10*ww, m+ww/2, np.maximum(pw-m-ww/2, m+ww/2)))
            if not whole:                                      # start of a system: show the instrument names
                cx = np.where(xp[f] < g['bars'][0]-6.5*sp, np.minimum(cx, g['label_x']-2.5*sp+ww/2), cx)
            C[0, f], C[1, f], C[2, f] = cx, (y0+y1)/2, np.log(ww)
            focus[span[0]:span[1]+1, f] = 1
            rest[f] = view == 'page'
        cy, w = smooth(C[1], .42, fps), np.exp(smooth(C[2], .5, fps))
        if pr['hold']:
            z = np.clip((t-closing)/(pr['length']-closing), 0, 1)
            w = w*(1+END_ZOOM*z*z*(3-2*z))
        speed = np.abs(np.gradient(cy))*fps/(w/aspect) if len(cy) > 1 else np.zeros_like(cy)
        # long vertical moves pull back in mid-flight
        w = np.minimum(w*(1+smooth(np.clip(speed-.5, 0, None), .22, fps)*.75), np.maximum(w, 1.07*pw))
        outside = (rest if any(s is not g and s['page'] == g['page'] for s in pr['systems']) else focus.mean(0))
        out.append(dict(i0=int(np.argmax(sel)), page=g['page'], x=smooth(C[0], .6, fps), y=cy, w=w, u=u,
                        xp=smooth(xp, .05, fps), act=smooth(act, .07, fps).astype(np.float32),
                        focus=smooth(focus, .45, fps).astype(np.float32), rest=smooth(outside, .45, fps), lim=np.array(g['lim']),
                        color=np.array([colors.get(n['family'], colors['percussion']) for n in g['names']], np.float32)))
    pr['exact'] = exact
    return cuts, out

