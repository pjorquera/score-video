"""Read the notes, bars and instruments of a MusicXML score."""
from __future__ import annotations

from pathlib import Path
import re
import xml.etree.ElementTree as ET
import zipfile

from .errors import ScoreVideoError


def family_of(sound: str, name: str) -> str:
    s = (sound or '').lower()
    for prefix, fam in (('wind', 'wood'), ('brass', 'brass'), ('strings', 'strings'), ('keyboard', 'keys'),
                        ('pluck', 'keys'), ('voice', 'voice'), ('pitched-percussion', 'percussion'),
                        ('drum', 'percussion'), ('metal', 'percussion'), ('wood', 'percussion'),
                        ('effect', 'percussion'), ('rattle', 'percussion')):
        if s.startswith(prefix):
            return fam
    n = name.lower()
    for pattern, fam in ((r'violin|viola|cello|double bass|contrabass$|strings', 'strings'),
                         (r'flute|picc|oboe|english horn|cor anglais|clarinet|bassoon|sax', 'wood'),
                         (r'horn|trumpet|trombone|tuba|cornet|euphonium', 'brass'),
                         (r'piano|harp|celesta|organ|guitar|synth', 'keys'),
                         (r'soprano|alto|tenor|baritone|bass voice|choir|voice', 'voice')):
        if re.search(pattern, n):
            return fam
    return 'percussion'


def read_musicxml(path: Path) -> dict:
    if path.suffix.lower() == '.mxl':
        with zipfile.ZipFile(path) as z:
            inner = next(n for n in z.namelist() if n.endswith(('.xml', '.musicxml')) and not n.startswith('META-INF'))
            root = ET.fromstring(z.read(inner))
    else:
        root = ET.parse(path).getroot()
    if root.tag != 'score-partwise':
        raise ScoreVideoError(f'{path.name}: expected a partwise MusicXML score')
    parts, notes, lengths, labels = [], {}, [], []
    info = list(root.iter('score-part'))
    for pi, (p, sp) in enumerate(zip(root.findall('part'), info)):
        name = (sp.findtext('part-name') or f'Part {pi+1}').strip()
        abbr = (sp.findtext('part-abbreviation') or name).strip()
        m = re.match(r'^(.*?)\s*(\d+)$', name)
        div, beats, staves = 1, 4.0, 1
        for mi, meas in enumerate(p.findall('measure')):
            t = last = reach = 0.0
            for e in meas:
                if e.tag == 'attributes':
                    div = int(e.findtext('divisions') or div)
                    staves = max(staves, int(e.findtext('staves') or 1))
                    if e.find('time/beats') is not None:
                        top = sum(int(x) for x in e.findtext('time/beats').split('+'))
                        beats = top*4/int(e.findtext('time/beat-type'))
                elif e.tag == 'backup':
                    t -= int(e.findtext('duration'))/div
                elif e.tag == 'forward':
                    t += int(e.findtext('duration'))/div
                elif e.tag == 'note' and e.find('grace') is None:
                    d = int(e.findtext('duration'))/div
                    if e.find('chord') is None:
                        last = t
                        t += d
                    if e.find('rest') is None:
                        notes.setdefault((pi, int(e.findtext('staff') or 1), mi), []).append((round(last, 3), d))
                reach = max(reach, t)
            if pi == 0:
                labels.append(meas.get('number'))
                lengths.append(0.0)
            lengths[mi] = max(lengths[mi], reach or beats)
        parts.append(dict(name=name, base=(m.group(1) if m else name), player=int(m.group(2)) if m else 0, abbr=abbr,
                          staves=staves, family=family_of(next((e.text for e in sp.iter('instrument-sound')), ''), name)))
    # Players of one instrument that may share staves (Horn 1, Horn 2...) form a group.
    groups: list[dict] = []
    for i, p in enumerate(parts):
        g = groups[-1] if groups else None
        if g and p['player'] and g['base'] == p['base'] and p['staves'] == 1 and not g['multi']:
            g['parts'].append(i)
        else:
            groups.append(dict(base=p['base'], parts=[i], multi=p['staves'] > 1, family=p['family']))
    used: set[str] = set()
    for g in groups:
        a = re.sub(r'\([^)]*\)', '', parts[g['parts'][0]]['abbr'])
        if parts[g['parts'][0]]['player']:
            a = re.sub(r'\s*\d+\s*$', '', a)
        base = ident = re.sub(r'[^0-9A-Za-zÀ-ÿ]', '', a) or 'Part'
        n = 2
        while ident.lower() in used:
            ident = f'{base}_{n}'
            n += 1
        used.add(ident.lower())
        g['id'] = ident
    return dict(parts=parts, groups=groups, notes=notes, lengths=lengths, labels=labels)
