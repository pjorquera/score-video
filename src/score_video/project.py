"""Collect the files of a piece and match them with each other."""
from __future__ import annotations

from pathlib import Path
import tomllib
import xml.etree.ElementTree as ET

from .errors import ScoreVideoError
from .layout import assign_staves, decode_staff, name_staves, read_pdf
from .musicxml import read_musicxml
from .timing import audio_duration, play_order, read_tempo


CONFIG = 'score-video.toml'
OUTPUT = 'score-video'      # folder, inside the piece's, for everything that is generated
KINDS = {'audio': ('.flac', '.wav', '.aif', '.aiff'), 'pdf': ('.pdf',), 'midi': ('.mid', '.midi'),
         'musicxml': ('.musicxml', '.mxl', '.xml'), 'camera': ('.csv',)}
COLORS = {'wood': [31, 122, 104], 'brass': [190, 98, 28], 'percussion': [112, 72, 160],
          'keys': [36, 98, 176], 'strings': [176, 40, 66], 'voice': [150, 110, 20]}
STYLE = {'paper': [248, 243, 232], 'ink': [28, 26, 30], 'dim': 0.30, 'glow': 0.17, 'vignette': 0.13,
         'fade_in': 0.8, 'fade_out': 2.0, 'hold': 0.0, 'colors': COLORS}
SETTINGS = {'bar_order', 'audio_offset', 'staves', 'notehead_glyphs', 'style'}


def load_config(folder: Path) -> dict:
    """Optional corrections and colours; most pieces do not need the file."""
    path, cfg = folder/CONFIG, {}
    if path.exists():
        try:
            cfg = tomllib.loads(path.read_text(encoding='utf-8-sig'))
        except (tomllib.TOMLDecodeError, UnicodeDecodeError) as exc:
            raise ScoreVideoError(f'{CONFIG}: {exc}') from None
    given = cfg.get('style') or {}
    for found, known, where in ((cfg, SETTINGS, ''), (given, STYLE, 'style.'), (given.get('colors') or {}, COLORS, 'style.colors.')):
        for key in found:
            if key not in known:
                raise ScoreVideoError(f'{CONFIG}: unknown setting "{where}{key}"; use {", ".join(sorted(known))}')
    return {**cfg, 'style': {**STYLE, **given, 'colors': {**COLORS, **(given.get('colors') or {})}}}


def find_inputs(folder: Path, given: dict | None = None) -> dict[str, Path | None]:
    """The five files of the piece. Only the camera plan may be missing: it can be drafted."""
    given, out = given or {}, {}
    for kind, suffixes in KINDS.items():
        if given.get(kind):
            out[kind] = folder/given[kind]                     # an absolute path replaces the folder
            if not out[kind].is_file():
                raise ScoreVideoError(f'--{kind}: {out[kind]} does not exist')
            continue
        hits: list[Path] = []
        for suffix in suffixes:
            hits = [f for f in sorted(folder.iterdir()) if f.suffix.lower() == suffix and not f.name.startswith('.')]
            if hits:
                break
        if len(hits) > 1:
            raise ScoreVideoError(f'several {kind} files: {", ".join(h.name for h in hits)}. Choose one with --{kind}.')
        if not hits and kind != 'camera':
            raise ScoreVideoError(f'no {kind} file ({", ".join(suffixes)}) in {folder}')
        out[kind] = hits[0] if hits else None
    return out


def load(folder: Path, cfg: dict, given: dict | None = None) -> dict:
    files = find_inputs(folder, given)
    try:
        score = read_musicxml(files['musicxml'])
    except (ET.ParseError, StopIteration) as exc:
        raise ScoreVideoError(f"{files['musicxml'].name} is not a valid MusicXML file: {exc}") from None
    systems, sizes = read_pdf(files['pdf'], cfg.get('notehead_glyphs'))
    if not systems:
        raise ScoreVideoError('no staves found in the PDF. It must be exported from the notation program as vector graphics; '
                              'scans and images of a score do not work.')
    total = sum(len(s['bars']) for s in systems)
    if total != len(score['lengths']):
        detail = '; '.join(f"page {s['page']+1}: {len(s['bars'])}" for s in systems)
        raise ScoreVideoError(f"the PDF shows {total} bars and the MusicXML has {len(score['lengths'])} ({detail}). Use the full "
                              'score of one flow, exported from the same project state, without multi-bar rests.')
    first = 0
    for s in systems:
        s['first'] = first
        first += len(s['bars'])
    fixed = cfg.get('staves')
    if fixed:
        if len(fixed) != len(systems) or any(len(a) != len(s['staves']) for a, s in zip(fixed, systems)):
            raise ScoreVideoError(f'{CONFIG}: "staves" does not fit the layout of the PDF. Remove it and run check again.')
        for s, f in zip(systems, fixed):
            s['players'] = [decode_staff(t) for t in f]
    else:
        bonus: dict = {}
        for _ in range(2):                                     # second pass: ambiguous systems follow the clear ones
            result = [assign_staves(score, s, bonus) for s in systems]
            bonus = {}
            for v, chosen in result:
                for gi, opt in chosen:
                    if len(opt) > 1:
                        bonus[gi, repr(opt)] = bonus.get((gi, repr(opt)), 0)+.3
        for s, (_, chosen) in zip(systems, result):
            s['players'] = [ps for _, opt in chosen for ps in opt]
    for s in systems:
        name_staves(score, s)
    try:
        tempo = read_tempo(files['midi'])
    except (OSError, EOFError, ValueError) as exc:
        raise ScoreVideoError(f"{files['midi'].name} is not a valid MIDI file: {exc}") from None
    order = play_order(score, tempo['end'], cfg.get('bar_order'))
    duration, style = audio_duration(files['audio']), cfg['style']
    hold = max(0.0, float(style.get('hold') or 0))             # seconds on screen after the audio, before the fade
    length = duration+hold+style['fade_out'] if hold else duration
    return dict(files=files, score=score, systems=systems, sizes=sizes, tempo=tempo, order=order, cfg=cfg,
                duration=duration, hold=hold, length=length, offset=float(cfg.get('audio_offset') or 0))

