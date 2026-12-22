"""Resolutions, frame rates, containers and codecs of the final video."""
from __future__ import annotations

import argparse
from dataclasses import dataclass, field
from fractions import Fraction
import re
import subprocess

from .errors import ScoreVideoError

RESOLUTIONS = {'720p': (1280, 720), '1080p': (1920, 1080), '1440p': (2560, 1440), '4k': (3840, 2160)}
NTSC = {'23.976': Fraction(24000, 1001), '23.98': Fraction(24000, 1001), '29.97': Fraction(30000, 1001),
        '59.94': Fraction(60000, 1001)}


@dataclass(frozen=True)
class Codec:
    encoder: str
    crf: int | None                                            # None: the codec has no constant-quality mode
    options: tuple[str, ...]
    containers: tuple[str, ...]                                # the first one is the default
    pixels: str = 'yuv420p'


CODECS = {
    'h264': Codec('libx264', 15, ('-preset', 'medium'), ('mp4', 'mov', 'mkv')),
    'hevc': Codec('libx265', 18, ('-preset', 'medium', '-x265-params', 'log-level=error'), ('mp4', 'mov', 'mkv')),
    'av1': Codec('libsvtav1', 24, ('-preset', '6'), ('mp4', 'mkv', 'webm')),
    'vp9': Codec('libvpx-vp9', 20, ('-b:v', '0', '-row-mt', '1', '-cpu-used', '2'), ('webm', 'mkv', 'mp4')),
    'prores': Codec('prores_ks', None, ('-profile:v', '2', '-vendor', 'apl0'), ('mov', 'mkv'), 'yuv422p10le'),
}
DEFAULT_CODEC = {'mp4': 'h264', 'mov': 'h264', 'mkv': 'h264', 'webm': 'vp9'}
CONTAINERS = tuple(DEFAULT_CODEC)
AUDIO = {'mp4': ('aac', '-b:a', '320k'), 'mov': ('aac', '-b:a', '320k'), 'mkv': ('flac',), 'webm': ('libopus', '-b:a', '256k')}


@dataclass(frozen=True)
class Format:
    container: str = 'mp4'
    codec: str = 'h264'
    crf: int | None = field(default=None)

    @property
    def audio(self) -> tuple[str, ...]:
        return ('pcm_s24le',) if (self.container, self.codec) == ('mov', 'prores') else AUDIO[self.container]

    def video_args(self) -> list[str]:
        c = CODECS[self.codec]
        args = ['-vf', f'scale=out_color_matrix=bt709:out_range=tv,format={c.pixels}', '-c:v', c.encoder, *c.options]
        if c.crf is not None:
            args += ['-crf', str(c.crf if self.crf is None else self.crf)]
        args += ['-colorspace', 'bt709', '-color_primaries', 'bt709', '-color_trc', 'bt709']
        if self.container in ('mp4', 'mov'):
            args += ['-movflags', '+faststart']
            if self.codec == 'hevc':
                args += ['-tag:v', 'hvc1']                     # QuickTime does not open the default hev1 tag
        return args

    def check_encoders(self, audio: bool) -> None:
        listed = subprocess.run(['ffmpeg', '-hide_banner', '-encoders'], capture_output=True, text=True).stdout
        names = {line.split()[1] for line in listed.splitlines() if len(line.split()) > 1}
        for name in [CODECS[self.codec].encoder]+([self.audio[0]] if audio else []):
            if name not in names:
                raise ScoreVideoError(f'this ffmpeg was built without the {name} encoder. Choose another --codec or '
                                      'install a complete ffmpeg build.')


def choose_format(container: str | None, codec: str | None, crf: int | None = None) -> Format:
    """Fill in whatever the user left out and refuse combinations that players cannot open."""
    if container is None:
        container = CODECS[codec].containers[0] if codec else 'mp4'
    codec = codec or DEFAULT_CODEC[container]
    if container not in CODECS[codec].containers:
        raise ScoreVideoError(f'{codec} does not go in {container}; use {", ".join(CODECS[codec].containers)}')
    if crf is not None and CODECS[codec].crf is None:
        raise ScoreVideoError(f'--crf has no effect with {codec}')
    if crf is not None and not 0 <= crf <= (51 if codec in ('h264', 'hevc') else 63):
        raise ScoreVideoError(f'--crf {crf} is out of range for {codec}')
    return Format(container, codec, crf)


def parse_resolution(text: str) -> tuple[int, int]:
    key = {'2160p': '4k', 'uhd': '4k'}.get(text.lower(), text.lower())
    if key in RESOLUTIONS:
        return RESOLUTIONS[key]
    m = re.fullmatch(r'(\d+)x(\d+)', key)
    if not m:
        raise argparse.ArgumentTypeError(f'"{text}" is not {", ".join(RESOLUTIONS)} or WIDTHxHEIGHT')
    w, h = int(m[1]), int(m[2])
    if w % 2 or h % 2 or not (240 <= w <= 8192 and 240 <= h <= 8192):
        raise argparse.ArgumentTypeError(f'"{text}": width and height must be even numbers from 240 to 8192')
    return w, h


def parse_fps(text: str) -> Fraction:
    try:
        fps = NTSC.get(text) or Fraction(text)
    except (ValueError, ZeroDivisionError):
        raise argparse.ArgumentTypeError(f'"{text}" is not a frame rate') from None
    if not 1 <= fps <= 240:
        raise argparse.ArgumentTypeError('the frame rate must be between 1 and 240')
    return fps
