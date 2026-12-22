"""Command line: check, preview and render."""
from __future__ import annotations

import argparse
from fractions import Fraction
from pathlib import Path
import shutil
import subprocess
import sys

import cv2
import numpy as np
import pymupdf

from . import __version__
from .camera import build_runs, draft_camera, read_camera, write_camera
from .errors import ScoreVideoError
from .formats import CODECS, CONTAINERS, Format, choose_format, parse_fps, parse_resolution
from .layout import encode_staff, open_pdf
from .project import COLORS, CONFIG, KINDS, OUTPUT, load, load_config
from .render import render
from .timing import bar_time, measure_offset, timeline


def open_piece(args) -> tuple[dict, dict]:
    folder = args.folder.resolve()
    if not folder.is_dir():
        raise ScoreVideoError(f'not a folder: {args.folder}')
    pr = load(folder, load_config(folder), {k: getattr(args, k) for k in KINDS})
    sync = measure_offset(pr['files']['audio'], pr['tempo']['onsets'])
    if 'audio_offset' not in pr['cfg']:
        pr['offset'] = sync['offset']
    timeline(pr)
    pr['folder'], pr['work'] = folder, folder/OUTPUT
    if any(w <= h for w, h in (pr['sizes'][s['page']] for s in pr['systems'])):
        print('WARNING: the PDF has portrait pages. A landscape layout fills the screen much better.')
    if sync['strength'] < 1 or sync['drift'] > .08:
        print('WARNING: the audio may not follow the MIDI tempo map; check the synchronisation in the preview.')
    end = float(pr['sec'](pr['end_q']))
    if pr['duration'] < end-1:
        print(f"WARNING: the audio lasts {pr['duration']:.1f} s but the score ends at {end:.1f} s.")
    return pr, sync


def shots_of(pr: dict) -> list[tuple]:
    if not pr['files']['camera']:
        raise ScoreVideoError(f"no camera plan (.csv) in {pr['folder']}. Run \"score-video check\" to get a draft.")
    return read_camera(pr['files']['camera'], pr)


def bar_range(pr: dict, system: dict) -> str:
    labels = pr['score']['labels']
    return f"page {system['page']+1}, bars {labels[system['first']]}-{labels[system['first']+len(system['bars'])-1]}"


def draw_layout(pr: dict) -> None:
    """Page images with the detected staves and bars, to check them by eye."""
    doc, colors = open_pdf(pr['files']['pdf']), pr['cfg']['style']['colors']
    for old in pr['work'].glob('layout-page-*.png'):
        old.unlink()
    for p in sorted({s['page'] for s in pr['systems']}):
        page = doc[p]
        for s in (s for s in pr['systems'] if s['page'] == p):
            fs = 3.2*s['space']
            for j, x in enumerate(s['bars']):
                left = s['bars'][j-1] if j else s['x0']
                page.draw_line((x, s['staves'][0][0]), (x, s['staves'][-1][1]), color=(1, .2, .2), width=.5)
                page.insert_text(((left+x)/2-fs/2, s['staves'][0][0]-fs*.4), pr['score']['labels'][s['first']+j],
                                 fontsize=fs, color=(.85, 0, 0))
            for (a, b), n in zip(s['staves'], s['names']):
                c = [v/255 for v in colors.get(n['family'], COLORS['percussion'])]
                page.draw_rect(pymupdf.Rect(s['x0'], a, s['x1'], b if b > a else a+1), color=None, fill=c, fill_opacity=.15)
                page.insert_text((s['x1']+2, (a+b)/2+2), n['name'], fontsize=fs, color=c)
        page.get_pixmap(dpi=170).save(str(pr['work']/f'layout-page-{p+1:02d}.png'))


def write_staves(pr: dict) -> None:
    lines = ['# Detected players of each staff, from top to bottom: P3.1 is part 3 of the MusicXML, staff 1.',
             f'# If a name is wrong, copy this list to {CONFIG}, next to the score, and correct it there.', 'staves = [']
    for s in pr['systems']:
        lines += [f"  # {bar_range(pr, s)}: {' '.join(n['name'] for n in s['names'])}",
                  '  ['+', '.join(f'"{encode_staff(p)}"' for p in s['players'])+'],']
    (pr['work']/'staves.toml').write_text('\n'.join(lines+[']', '']), encoding='utf-8')


def cmd_check(args) -> None:
    pr, sync = open_piece(args)
    pr['work'].mkdir(exist_ok=True)
    draw_layout(pr)
    write_staves(pr)
    drafted = not pr['files']['camera']
    if drafted:
        pr['files']['camera'] = pr['folder']/'camera.csv'
        write_camera(pr['files']['camera'], draft_camera(pr))
    shots = shots_of(pr)
    build_runs(pr, shots, 12)
    print(f"{len(pr['sizes'])} pages, {len(pr['systems'])} systems, {len(pr['score']['labels'])} bars ({len(pr['bars'])} played)")
    print('Staves you can use as a view:')
    for s in pr['systems']:
        print(f"  {bar_range(pr, s)}: {' '.join(dict.fromkeys(n['name'] for n in s['names']))}")
    print(f"Audio: {pr['duration']:.1f} s, starting {pr['offset']:+.2f} s from the MIDI (largest drift {sync['drift']:.2f} s)")
    print(f"Noteheads located in {pr['exact']} of {len(pr['bars'])} bars")
    if pr['exact'] < .7*len(pr['bars']):
        print('WARNING: few noteheads recognised; the highlight will move evenly inside the other bars.')
    if drafted:
        print(f"Wrote a draft camera plan, {pr['files']['camera'].name}, by counting notes. Edit it to follow the music.")
    else:
        print(f"Camera plan: {pr['files']['camera'].name}, {len(shots)} shots")
    print(f"Open {pr['work']/'layout-page-*.png'} to check the bar numbers and staff names")


def selected(pr: dict, args) -> tuple[float, float]:
    start = bar_time(pr, args.first)[0] if args.first else 0.0
    if args.first and start <= pr['bars'][0]['t']+1e-6:
        start = 0.0                                            # include any silence before bar 1
    end = pr['length']
    if args.last:
        t = bar_time(pr, args.last)[-1 if '@' not in args.last else 0]
        later = [b['t'] for b in pr['bars'] if b['t'] > t+1e-6]
        end = later[0] if later else end
    return start, end


def contact_sheets(pr: dict, video: Path, size: tuple[int, int], fps: int, start: float, every: float) -> int:
    """Pictures of the video every few seconds, labelled with bar and time."""
    w, h = size
    tw, th = (480, round(480*h/w)) if w >= h else (round(480*w/h), 480)
    tiles, n = [], 0
    with subprocess.Popen(['ffmpeg', '-v', 'error', '-i', str(video), '-f', 'rawvideo', '-pix_fmt', 'bgr24', '-'],
                          stdout=subprocess.PIPE) as reader:
        while len(raw := reader.stdout.read(w*h*3)) == w*h*3:
            if n % max(1, round(every*fps)) == 0:
                t = start+n/fps
                b = [b for b in pr['bars'] if b['t'] <= t+1e-6] or pr['bars'][:1]
                im = cv2.resize(np.frombuffer(raw, np.uint8).reshape(h, w, 3), (tw, th), interpolation=cv2.INTER_AREA)
                im = cv2.copyMakeBorder(im, 20, 2, 1, 1, cv2.BORDER_CONSTANT, value=(40, 40, 40))
                cv2.putText(im, f"bar {pr['score']['labels'][b[-1]['m']]}   {int(t//60)}:{t%60:04.1f}", (6, 15),
                            cv2.FONT_HERSHEY_SIMPLEX, .45, (255, 255, 255), 1, cv2.LINE_AA)
                tiles.append(im)
            n += 1
    for old in video.parent.glob('preview-sheet-*.png'):
        old.unlink()
    per, cols = 30, 5
    for i in range(0, len(tiles), per):
        group = tiles[i:i+per]
        group += [np.zeros_like(tiles[0])]*(-len(group) % cols)
        sheet = np.vstack([np.hstack(group[r:r+cols]) for r in range(0, len(group), cols)])
        # cv2.imwrite cannot open paths with accents on Windows
        (video.parent/f'preview-sheet-{i//per+1:02d}.png').write_bytes(cv2.imencode('.png', sheet)[1].tobytes())
    return -(-len(tiles)//per)


def cmd_preview(args) -> None:
    pr, _ = open_piece(args)
    shots = shots_of(pr)
    start, end = selected(pr, args)
    w, h = args.resolution
    k = 360/min(w, h)
    size, fps, out = (2*round(w*k/2), 2*round(h*k/2)), 12, pr['work']/'preview.mp4'
    render(pr, shots, out, size=size, fps=Fraction(fps), start=start, end=end, fmt=Format(crf=20), jobs=args.jobs)
    sheets = contact_sheets(pr, out, size, fps, start, args.every)
    print(f'Wrote {out} and {sheets} contact sheets (preview-sheet-*.png)')


def output_format(args) -> tuple[Path | None, Format]:
    """The name of the output file, if given, may decide the container."""
    out, container = args.output, args.container
    if out and out.suffix:
        named = out.suffix[1:].lower()
        if named not in CONTAINERS:
            raise ScoreVideoError(f'--output: the extension must be one of {", ".join(CONTAINERS)}')
        if container and container != named:
            raise ScoreVideoError(f'--output is .{named} but --container is {container}')
        container = named
    fmt = choose_format(container, args.codec, args.crf)
    return out and out.with_name(f'{out.stem if out.suffix else out.name}.{fmt.container}'), fmt


def cmd_render(args) -> None:
    out, fmt = output_format(args)
    pr, _ = open_piece(args)
    shots = shots_of(pr)
    start, end = selected(pr, args)
    w, h = args.resolution
    part = f"-bars-{args.first or 'start'}-{args.last or 'end'}" if args.first or args.last else ''
    out = out.resolve() if out else pr['work']/f"{pr['files']['pdf'].stem}-{w}x{h}{part}.{fmt.container}"
    if out.exists() and not args.overwrite:
        raise ScoreVideoError(f'{out} exists (use --overwrite to replace it)')
    render(pr, shots, out, size=(w, h), fps=args.fps, start=start, end=end, fmt=fmt, audio=not args.no_audio, jobs=args.jobs)
    print(f'Wrote {out} ({out.stat().st_size/1e6:.0f} MB)')
    if part:
        print(f'It starts {start:.3f} s into the complete video')


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog='score-video', description='Turn a score into a video with a camera that follows the music.')
    parser.add_argument('--version', action='version', version=f'%(prog)s {__version__}')
    sub = parser.add_subparsers(dest='command', required=True)
    for name, run, text in (('check', cmd_check, 'check the files, list the staves and draft a camera plan if there is none'),
                            ('preview', cmd_preview, 'make a quick low-resolution video and contact sheets'),
                            ('render', cmd_render, 'make the final video')):
        c = sub.add_parser(name, help=text, description=text[0].upper()+text[1:]+'.')
        c.set_defaults(run=run)
        c.add_argument('folder', type=Path, help='folder with the audio, PDF, MIDI, MusicXML and camera plan')
        for kind in KINDS:
            c.add_argument(f'--{kind}', metavar='FILE', help=f'{kind} file to use when the folder has several')
        if name == 'check':
            continue
        c.add_argument('--from', dest='first', metavar='BAR', help='first bar')
        c.add_argument('--to', dest='last', metavar='BAR', help='last bar, included')
        c.add_argument('--jobs', type=int, metavar='N', help='processes to use (default: all processors but two)')
        c.add_argument('--resolution', type=parse_resolution, default='1080p', metavar='SIZE',
                       help='720p, 1080p, 1440p, 4k or WIDTHxHEIGHT (default: 1080p)'+('; the preview only copies its shape' if name == 'preview' else ''))
        if name == 'preview':
            c.add_argument('--every', type=float, default=2.0, metavar='SECONDS', help='time between pictures in the contact sheets (default: 2)')
            continue
        c.add_argument('--fps', type=parse_fps, default='60', help='frames per second, such as 24, 25, 29.97, 30 or 60 (default: 60)')
        c.add_argument('--container', choices=CONTAINERS, help='default: mp4, or the usual one for the codec')
        c.add_argument('--codec', choices=tuple(CODECS), help='default: h264, or vp9 in webm')
        c.add_argument('--crf', type=int, help='quality: lower is better and larger (default: high quality for each codec)')
        c.add_argument('--output', type=Path, metavar='FILE', help=f'video to write (default: in the {OUTPUT} folder of the piece)')
        c.add_argument('--no-audio', action='store_true', help='leave the audio out')
        c.add_argument('--overwrite', action='store_true', help='replace an existing video')
    return parser


def main(argv: list[str] | None = None) -> int:
    for stream in (sys.stdout, sys.stderr):                    # old Windows consoles cannot print every character
        if hasattr(stream, 'reconfigure'):
            stream.reconfigure(errors='replace')
    args = build_parser().parse_args(argv)
    try:
        if getattr(args, 'jobs', None) is not None and args.jobs < 1:
            raise ScoreVideoError('--jobs must be at least 1')
        for tool in ('ffmpeg', 'ffprobe'):
            if not shutil.which(tool):
                raise ScoreVideoError(f'{tool} was not found. Install FFmpeg and make sure it is in the PATH.')
        args.run(args)
    except ScoreVideoError as exc:
        print(f'ERROR: {exc}', file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        print('Cancelled', file=sys.stderr)
        return 130
    return 0
