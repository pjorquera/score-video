"""Draw the frames in parallel and send them to ffmpeg."""
from __future__ import annotations

from collections import deque
from concurrent.futures import ProcessPoolExecutor
from concurrent.futures.process import BrokenProcessPool
import os
from fractions import Fraction
import multiprocessing as mp
from pathlib import Path
import shutil
import signal
import subprocess
import tempfile
import time

import cv2
import numpy as np
import pymupdf

from .camera import build_runs
from .errors import ScoreVideoError
from .formats import Format
from .layout import open_pdf


def worker_init(runs, cuts, fps, width, height, rasters, duration, dpp, style):
    global R
    signal.signal(signal.SIGINT, signal.SIG_IGN)              # Ctrl-C is handled by the main process
    cv2.setNumThreads(1)
    yy, xx = np.mgrid[-1:1:height*1j, -1:1:width*1j]
    vignette = (1-style['vignette']*np.clip((xx**2+yy**2)/2, 0, 1)**1.3).astype(np.float32)[..., None]
    R = dict(runs=runs, cuts=cuts, fps=fps, H=height, W=width, dur=duration, dpp=dpp, style=style, vig=vignette,
             mips={p: [np.load(f, mmap_mode='r') for f in fs] for p, fs in rasters.items()},
             paper=np.array(style['paper'], np.float32), ink=np.array(style['ink'], np.float32))


def draw(k: int, n: int) -> np.ndarray:
    e, st, W, H = R['runs'][k], R['style'], R['W'], R['H']
    i = min(max(n-e['i0'], 0), len(e['x'])-1)
    w = float(e['w'][i])
    h, u, mips = w*H/W, e['u'], R['mips'][e['page']]
    x0, y0, s, level = e['x'][i]-w/2, e['y'][i]-h/2, W*2/w, 0     # 2x supersampling keeps staff lines steady
    while level < len(mips)-1 and R['dpp']/2**(level+1) >= s:
        level += 1
    d = R['dpp']/2**level
    M = np.array([[d/s, 0, x0*d], [0, d/s, y0*d]], np.float32)
    a = cv2.warpAffine(mips[level], M, (W*2, H*2), flags=cv2.INTER_LINEAR | cv2.WARP_INVERSE_MAP, borderValue=0)
    a = cv2.resize(a, (W, H), interpolation=cv2.INTER_AREA).astype(np.float32)/255
    yy, xx, L = y0+(np.arange(H)+.5)*h/H, x0+(np.arange(W)+.5)*w/W, e['lim']
    step = lambda z: 1/(1+np.exp(-np.clip(z/(1.1*u), -40, 40)))
    B = np.stack([step(yy-L[j])-step(yy-L[j+1]) for j in range(len(L)-1)], 1)      # row x staff
    cover = B.sum(1)
    focus = np.minimum(B@e['focus'][:, i]+(1-cover)*e['rest'][i], 1)
    act = B@(e['act'][:, i]*(.35+.65*e['focus'][:, i]))
    color = ((B@e['color']+1e-3*R['ink'])/(cover+1e-3)[:, None]).astype(np.float32)[:, None, :]
    dx = (xx-e['xp'][i])/u
    tail = np.where(dx > 1.5, np.exp(-((dx-1.5)/2.2)**2), np.exp(-(np.minimum(dx-1.5, 0)/24)**2))
    halo = np.exp(-(dx/np.where(dx > 0, 7, 20))**2)
    g = (act[:, None]*tail[None]).astype(np.float32)[..., None]
    hl = (st['glow']*act[:, None]*halo[None]).astype(np.float32)[..., None]
    a = (a*(st['dim']+(1-st['dim'])*focus[:, None]))[..., None].astype(np.float32)
    return (R['paper']*(1-hl)+color*hl)*R['vig']*(1-a)+(R['ink']*(1-g)+color*g)*a


def frame(n: int) -> bytes:
    t, cuts, st = n/R['fps'], R['cuts'], R['style']
    k = min(max(int(np.searchsorted(cuts, t+1e-6, 'right')-1), 0), len(R['runs'])-1)
    im = None
    for c in (k, k+1):                                         # crossfade between systems
        if 0 < c < len(R['runs']):
            v = (t-(cuts[c]-.40))/.55
            if 0 < v < 1:
                v = v*v*(3-2*v)
                im = draw(c-1, n)*(1-v)+draw(c, n)*v
                break
    if im is None:
        im = draw(k, n)
    fade = min(1, t/max(st['fade_in'], 1e-6))*min(1, max(0, (R['dur']-t)/max(st['fade_out'], 1e-6)))
    dither = np.random.default_rng(n).random((R['H'], R['W'], 1), np.float32)
    return np.clip(im*fade+dither, 0, 255).astype(np.uint8).tobytes()


def rasterize(pdf: Path, pages: set[int], dpp: float, folder: str) -> dict[int, list[str]]:
    doc, out = open_pdf(pdf), {}
    for p in sorted(pages):
        px = doc[p].get_pixmap(matrix=pymupdf.Matrix(dpp, dpp), colorspace=pymupdf.csGRAY)
        im = np.ascontiguousarray(255-np.frombuffer(px.samples, np.uint8).reshape(px.h, px.stride)[:, :px.w])
        out[p] = []
        for level in range(5):
            f = os.path.join(folder, f'{p}_{level}.npy')
            np.save(f, im)
            out[p].append(f)
            im = cv2.resize(im, (im.shape[1]//2, im.shape[0]//2), interpolation=cv2.INTER_AREA)
    return out


def render(pr: dict, shots: list[tuple], output: Path, *, size: tuple[int, int], fps: Fraction, start: float, end: float,
           fmt: Format, audio: bool = True, jobs: int | None = None) -> None:
    width, height = size
    fmt.check_encoders(audio)
    rate = float(fps)
    cuts, runs = build_runs(pr, shots, rate, width/height)
    n0, n1 = round(start*rate), min(round(end*rate), int(pr['length']*rate))
    if n1 <= n0:
        raise ScoreVideoError('the selected range is empty')
    pages = {r['page'] for r, a, b in zip(runs, cuts, cuts[1:]) if b > start-1 and a < end+1}
    jobs = jobs or max(1, (os.cpu_count() or 4)-2)
    jobs = min(jobs, 60) if os.name == 'nt' else jobs          # Windows cannot wait for more processes
    side = max(max(pr['sizes'][p]) for p in pages)
    dpp = min(14*max(1, width/1920, height/1080), 32000/side)  # 32767 px is OpenCV's limit
    area = sum(pr['sizes'][p][0]*pr['sizes'][p][1] for p in pages)*1.34
    room = .5*shutil.disk_usage(tempfile.gettempdir()).free
    if area*dpp**2 > room:
        dpp = (room/area)**.5
        print(f'  note: little free disk space; close-ups will be softer ({dpp:.0f} px/pt)')
    seconds = f'{(n1-n0)/rate:.6f}'
    output.parent.mkdir(parents=True, exist_ok=True)
    partial = output.with_name(f'.partial-{output.stem}.{fmt.container}')
    cmd = ['ffmpeg', '-y', '-v', 'error', '-f', 'rawvideo', '-pix_fmt', 'rgb24', '-s', f'{width}x{height}', '-r', str(fps), '-i', '-']
    if audio:
        cmd += ['-ss', f'{n0/rate:.6f}', '-t', seconds, '-i', str(pr['files']['audio']), '-map', '0:v', '-map', '1:a',
                '-af', f'apad=whole_dur={seconds}', '-c:a', *fmt.audio]
    cmd += [*fmt.video_args(), str(partial)]
    print(f'Rendering {n1-n0} frames ({(n1-n0)/rate:.1f} s) at {width}x{height}, {rate:g} fps, '
          f'{fmt.codec} in {fmt.container}, {jobs} processes', flush=True)
    enc = pool = None
    pending: deque = deque()                                   # bounds the frames held in memory
    # Windows cannot delete files that a worker still maps, so the pool ends before the folder does.
    with tempfile.TemporaryDirectory(prefix='score-video-', ignore_cleanup_errors=True) as tmp:
        try:
            rasters = rasterize(pr['files']['pdf'], pages, dpp, tmp)
            # Ctrl-C must reach only this process, which then stops ffmpeg
            apart = {'creationflags': subprocess.CREATE_NEW_PROCESS_GROUP} if os.name == 'nt' else {'start_new_session': True}
            enc = subprocess.Popen(cmd, stdin=subprocess.PIPE, env={**os.environ, 'SVT_LOG': '1'}, **apart)
            began = time.time()
            args = (runs, cuts, rate, width, height, rasters, pr['length'], dpp, pr['cfg']['style'])
            pool = ProcessPoolExecutor(jobs, mp.get_context('spawn'), worker_init, args)
            try:
                for n in range(n0, n1):
                    pending.append(pool.submit(frame, n))
                    while pending and (len(pending) >= jobs*3 or n+1 == n1):
                        enc.stdin.write(pending.popleft().result())
                        j = n+1-n0-len(pending)
                        if j % max(1, (n1-n0)//20) == 0:
                            left = (time.time()-began)/j*(n1-n0-j)
                            print(f'  {100*j//(n1-n0)}%  about {f"{left/60:.0f} min" if left > 90 else f"{left:.0f} s"} left', flush=True)
                enc.stdin.close()
            except BrokenProcessPool:
                raise ScoreVideoError('a drawing process stopped, perhaps for lack of memory; try a lower --jobs') from None
            except OSError:                                    # ffmpeg died and closed the pipe
                raise ScoreVideoError('ffmpeg stopped before the end; see its message above') from None
            if enc.wait():
                raise ScoreVideoError('ffmpeg failed; see its message above')
            os.replace(partial, output)
        finally:
            if pool:                                           # let the frames in progress finish, forget the rest
                pool.shutdown(cancel_futures=True)
            if enc and enc.poll() is None:
                enc.kill()
                enc.wait()
            partial.unlink(missing_ok=True)
