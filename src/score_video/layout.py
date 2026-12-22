"""Find systems, bars, staves and noteheads in the PDF, and which players are on each staff."""
from __future__ import annotations

import itertools
from pathlib import Path
import re

import numpy as np
import pymupdf

from .errors import ScoreVideoError

MUSIC_FONT = re.compile(r'Bravura|Petaluma|Leland|Sebastian|Golden|November|Ekmelos|Leipzig|Finale', re.I)
# Advance widths, in staff spaces, of filled/half, whole and x noteheads (regular and Dorico's larger set).
HEAD_WIDTHS = (1.18, 1.316, 1.688, 1.834, 1.158)


def is_head(code: int, width: float) -> bool:
    """Noteheads have standard (SMuFL) codes; the width decides for alternative glyphs and PDFs without codes."""
    if 0xE000 <= code < 0xF400:
        return 0xE0A0 <= code <= 0xE1CF
    return any(abs(width-k) < .012 for k in HEAD_WIDTHS)


def open_pdf(path: Path):
    """Open a PDF with every page upright, so that drawings and pixels share coordinates."""
    doc = pymupdf.open(path)
    for page in doc:
        if page.rotation:
            page.remove_rotation()
    return doc


def page_lines(page) -> tuple[list, list]:
    """Horizontal (y, x0, x1) and vertical (x, y0, y1) lines, however they were drawn."""
    hor, ver = set(), set()
    for d in page.get_drawings():
        for it in d['items']:
            if it[0] == 'l':
                a, b = it[1], it[2]
                x0, x1, y0, y1 = min(a.x, b.x), max(a.x, b.x), min(a.y, b.y), max(a.y, b.y)
            elif it[0] == 're':
                x0, y0, x1, y1 = it[1]
            else:
                continue
            w, h = x1-x0, y1-y0
            if h < 1 and w > 5:
                hor.add((round((y0+y1)/2, 2), round(x0, 1), round(x1, 1)))
            elif w < 3 and h > 2:
                ver.add((round((x0+x1)/2, 1), round(y0, 2), round(y1, 2)))
    lines: list[tuple] = []                                    # some programs draw the staff lines bar by bar
    for y, x0, x1 in sorted(hor):
        if lines and lines[-1][0] == y and x0 <= lines[-1][2]+.3:
            lines[-1] = (y, lines[-1][1], max(x1, lines[-1][2]))
        else:
            lines.append((y, x0, x1))
    return lines, sorted(ver)


def find_systems(page) -> list[dict]:
    hor, ver = page_lines(page)
    keys: dict[tuple, list[float]] = {}
    for y, x0, x1 in hor:
        if x1-x0 > .2*page.rect.width:
            k = next((k for k in keys if abs(k[0]-x0) < .4 and abs(k[1]-x1) < .4), (x0, x1))
            keys.setdefault(k, []).append(y)
    systems = []
    for (x0, x1), ys in keys.items():
        ys = [y for i, y in enumerate(ys) if i == 0 or y-ys[i-1] > .3]
        staves, loose, i = [], [], 0
        while i < len(ys):
            five = ys[i:i+5]
            gaps = np.diff(five)
            if len(five) == 5 and gaps.max()-gaps.min() < .12*gaps.mean() and gaps.mean() < 12:
                staves.append((five[0], five[-1]))
                i += 5
            else:
                loose.append((ys[i], ys[i]))
                i += 1
        if not staves:
            continue
        space = float(np.median([(b-a)/4 for a, b in staves]))
        rows = sorted(staves+loose)
        joins = [(a, b) for x, a, b in ver if abs(x-x0) < 1.2*space]
        current: list = []
        for s in rows:
            if current and any(a <= current[-1][1]+.5 and b >= s[0]-.5 for a, b in joins):
                current.append(s)
            else:
                if current:
                    systems.append(dict(x0=x0, x1=x1, staves=current, space=space))
                current = [s]
        systems.append(dict(x0=x0, x1=x1, staves=current, space=space))
    systems = [s for s in systems if any(b > a for a, b in s['staves'])]     # drop stray single lines
    systems.sort(key=lambda s: s['staves'][0][0])
    for s in systems:
        sp, single = s['space'], len(s['staves']) == 1
        xs: list[float] = []
        for x in sorted({v[0] for v in ver if s['x0']+2*sp < v[0] < s['x1']+2*sp}):
            near = [(a, b) for vx, a, b in ver if abs(vx-x) < .3]
            ok = all(any(a <= t+.35 and b >= u-.35 and (not single or (a > t-.5 and b < u+.5)) for a, b in near)
                     for t, u in s['staves'])
            if ok and (not xs or x-xs[-1] > 1.7*sp):
                xs.append(x)
        s['bars'] = xs
        st = s['staves']
        s['lim'] = [st[0][0]-10*sp]+[(a[1]+b[0])/2 for a, b in zip(st, st[1:])]+[st[-1][1]+9*sp]
    for a, b in zip(systems, systems[1:]):
        if a['lim'][-1] > b['lim'][0]:
            a['lim'][-1] = b['lim'][0] = (a['staves'][-1][1]+b['staves'][0][0])/2
    return systems


def read_pdf(path: Path, head_glyphs=None) -> tuple[list[dict], list[tuple]]:
    systems, sizes = [], []
    for pn, page in enumerate(open_pdf(path)):
        sizes.append((page.rect.width, page.rect.height))
        found = find_systems(page)
        spans = page.get_texttrace()
        music = [s for s in spans if 'Text' not in s['font'] and
                 (MUSIC_FONT.search(s['font']) or any(0xE000 <= ch[0] <= 0xF8FF for ch in s['chars']))]
        for s in found:
            size = 4*s['space']
            heads, left = [], s['x0']
            for sp in spans:
                for ch in sp['chars']:
                    x, y = ch[2]
                    if s['lim'][0] < y < s['lim'][-1] and 0 < x < left:
                        left = x
            for sp in music:
                if sp['size'] < .85*size:
                    continue                                   # grace notes and cues
                for ch in sp['chars']:
                    w = (ch[3][2]-ch[3][0])/sp['size']*4
                    if ch[1] in head_glyphs if head_glyphs else is_head(ch[0], w):
                        heads.append((ch[2][0]+w*s['space']/2, ch[2][1]))
            s.update(page=pn, heads=sorted(heads), label_x=left)
        systems += found
    return systems, sizes


def head_columns(system: dict, staff: int, bar: int) -> list[float]:
    left = system['bars'][bar-1] if bar else system['x0']+6*system['space']
    lo, hi = system['lim'][staff], system['lim'][staff+1]
    out: list[float] = []
    for x, y in system['heads']:
        if left < x < system['bars'][bar] and lo < y < hi and (not out or x-out[-1] > 1.8*system['space']):
            out.append(x)
    return out


def set_partitions(items: list, k: int):
    if k == 1:
        yield [items]
    elif k == len(items):
        yield [[i] for i in items]
    elif 1 < k < len(items):
        if len(items) > 5:                                     # large sections: contiguous splits only
            for cuts in itertools.combinations(range(1, len(items)), k-1):
                yield [items[a:b] for a, b in zip((0, *cuts), (*cuts, len(items)))]
            return
        for code in itertools.product(range(k), repeat=len(items)):
            if code[0] == 0 and len(set(code)) == k and [c for i, c in enumerate(code) if c not in code[:i]] == list(range(k)):
                yield [[it for it, c in zip(items, code) if c == j] for j in range(k)]


def assign_staves(score: dict, system: dict, bonus: dict) -> tuple[float, list]:
    """Align instrument groups with staves by comparing written onsets with noteheads."""
    bars = range(len(system['bars']))
    n = len(system['staves'])
    cols = [[len(head_columns(system, s, b)) for b in bars] for s in range(n)]
    notes, first = score['notes'], system['first']
    silent = lambda ps: not any(notes.get((*q, first+b)) for q in ps for b in bars)
    memo: dict = {}

    def fit(staff, ps):
        key = (staff, tuple(ps))
        if key not in memo:
            v = 0.0
            for b in bars:
                on, hd = len({o for q in ps for o, _ in notes.get((*q, first+b), [])}), cols[staff][b]
                v += .25 if on == hd == 0 else 1+.05*min(on, 10) if on == hd else -1.5 if not on or not hd else -.2*min(abs(on-hd), 3)
            memo[key] = v
        return memo[key]

    best: dict = {0: (0.0, [])}
    for gi, g in enumerate(score['groups']):
        members = [(p, s+1) for p in g['parts'] for s in range(score['parts'][p]['staves'])]
        options: list = [[]] if silent(members) else []
        if g['multi']:
            for k in range(1, len(members)+1):
                for keep in itertools.combinations(members, k):
                    if silent([q for q in members if q not in keep]):
                        options.append([[q] for q in keep])
        else:
            for k in range(1, len(members)+1):
                options += list(set_partitions(members, k))
        nxt: dict = {}
        for s, (v, chosen) in best.items():
            for opt in options:
                e = s+len(opt)
                if e > n:
                    continue
                # when the notes do not decide: show every instrument, share players evenly
                prior = -1.0 if not opt else -.4*(max(map(len, opt))-min(map(len, opt)))
                w = v+sum(fit(s+j, ps) for j, ps in enumerate(opt))+prior+bonus.get((gi, repr(opt)), 0)
                if e not in nxt or w > nxt[e][0]:
                    nxt[e] = (w, chosen+[(gi, opt)])
        best = nxt
    if n not in best:
        raise ScoreVideoError(f"page {system['page']+1}: {n} staves cannot be matched to the MusicXML instruments. "
                              'Check that the PDF is the full score of the same flow as the MusicXML.')
    return best[n]


def encode_staff(ps) -> str:
    return '+'.join(f'P{p+1}.{s}' for p, s in ps)


def decode_staff(text: str) -> list:
    return [(int(p)-1, int(s)) for p, s in re.findall(r'P(\d+)\.(\d+)', text)]


def name_staves(score: dict, system: dict) -> None:
    out = []
    for ps in system['players']:
        g = next(g for g in score['groups'] if ps[0][0] in g['parts'])
        numbers = [score['parts'][p]['player'] for p, _ in ps] if len(g['parts']) > 1 else []
        out.append(dict(id=g['id'], numbers=numbers, family=g['family'],
                        name=g['id']+'.'.join(map(str, numbers))))
    system['names'] = out


def find_view(system: dict, view: str) -> tuple[int, int] | None:
    """First and last staff of 'Hn', 'Hn1' or 'Ob..Bsn'; None if not shown in this system."""
    def match(token):
        token = token.strip().lower()
        hits = [i for i, n in enumerate(system['names']) if token in (n['id'].lower(), n['name'].lower())]
        return hits or [i for i, n in enumerate(system['names'])
                        if any(token == f"{n['id']}{k}".lower() for k in n['numbers'])]
    ends = view.split('..')
    a, b = match(ends[0]), match(ends[-1])
    return (min(a+b), max(a+b)) if a and b else None

