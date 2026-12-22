from fractions import Fraction
import json
import os
from pathlib import Path
import shutil
import signal
import subprocess
import sys
from types import SimpleNamespace
import wave

import mido
import numpy as np
import pymupdf
import pytest

from score_video import camera, formats, layout, project as project_files, timing
from score_video.errors import ScoreVideoError

DATA = Path(__file__).parent/'data'
sv = SimpleNamespace(**{k: v for m in (camera, layout, project_files, timing) for k, v in vars(m).items() if not k.startswith('__')})

needs_ffmpeg = pytest.mark.skipif(not shutil.which('ffmpeg'), reason='ffmpeg not installed')


def make_project(folder, *, pdf_bars=(4, 4), repeat=False, silence=0.0):
    """Flute, two condensed horns and piano: two systems on one page, 4/4 at 120."""
    names = [('Flute', 1, 'wind.flutes.flute'), ('Horn (F) 1', 1, 'brass.french-horn'), ('Horn (F) 2', 1, 'brass.french-horn'),
             ('Piano', 2, 'keyboard.piano')]
    head = ''.join(f'<score-part id="P{i}"><part-name>{n}</part-name><score-instrument id="I{i}"><instrument-name>{n}</instrument-name>'
                   f'<instrument-sound>{s}</instrument-sound></score-instrument></score-part>' for i, (n, _, s) in enumerate(names, 1))
    body = ''
    for i, (_, staves, _) in enumerate(names, 1):
        body += f'<part id="P{i}">'
        for m in range(1, 9):
            body += f'<measure number="{m}">'
            if m == 1:
                body += f'<attributes><divisions>2</divisions><time><beats>4</beats><beat-type>4</beat-type></time><staves>{staves}</staves></attributes>'
            for st in range(1, staves+1):
                if st == 2:
                    body += '<backup><duration>8</duration></backup>'
                body += ''.join(f'<note><pitch><step>C</step><octave>5</octave></pitch><duration>2</duration><staff>{st}</staff></note>' for _ in range(4))
            body += '</measure>'
        body += '</part>'
    (folder/'piece.musicxml').write_text(f'<score-partwise><part-list>{head}</part-list>{body}</score-partwise>')

    doc = pymupdf.open()
    page = doc.new_page(width=842, height=595)
    for k, bars in enumerate(pdf_bars):
        tops, x0, x1 = [100+k*230+i*45 for i in range(4)], 80, 800
        for top in tops:
            for j in range(5):
                page.draw_line((x0, top+j*1.8), (x1, top+j*1.8), width=.2)
        for b in range(bars+1):
            x = x0+(x1-x0)*b/bars
            page.draw_line((x, tops[0]), (x, tops[-1]+7.2), width=.3)
        page.draw_line((200, tops[0]-3), (200, tops[0]+5), width=.2)      # a stem is not a barline
    doc.save(folder/'piece.pdf')

    midi = mido.MidiFile(ticks_per_beat=480)
    track = mido.MidiTrack([mido.MetaMessage('set_tempo', tempo=500000)])
    played = 12 if repeat else 8
    for _ in range(played*4):
        track += [mido.Message('note_on', note=72, velocity=80, time=0), mido.Message('note_off', note=72, time=480)]
    midi.tracks.append(track)
    midi.save(folder/'piece.mid')

    rate, rng = 48000, np.random.default_rng(1)
    y = np.zeros(int((silence+played*2+1)*rate))
    for n in range(played*4):                                              # one click per beat, irregular loudness
        i = int((silence+n*.5)*rate)
        y[i:i+4000] += rng.uniform(.3, .9)*np.sin(np.arange(4000)*.1)*np.exp(-np.arange(4000)/900)
    with wave.open(str(folder/'piece.wav'), 'wb') as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(rate)
        w.writeframes((y*30000).astype('<i2').tobytes())


@pytest.fixture
def project(tmp_path):
    make_project(tmp_path)
    return tmp_path


def opened(folder, **cfg):
    pr = sv.load(folder, {**sv.load_config(folder), **cfg})
    sv.timeline(pr)
    return pr


def test_layout_has_two_systems_and_condensed_horns(project):
    systems, _ = sv.read_pdf(project/'piece.pdf')
    assert [len(s['staves']) for s in systems] == [4, 4]
    assert [len(s['bars']) for s in systems] == [4, 4]
    pr = opened(project)
    assert [n['name'] for n in pr['systems'][0]['names']] == ['Flute', 'Horn1.2', 'Piano', 'Piano']
    assert [n['family'] for n in pr['systems'][0]['names']] == ['wood', 'brass', 'keys', 'keys']
    assert [r[0]['sys'] for r in pr['runs']] == [0, 1]


def test_views(project):
    s = opened(project)['systems'][0]
    assert sv.find_view(s, 'Horn') == sv.find_view(s, 'Horn2') == (1, 1)
    assert sv.find_view(s, 'Flute..Piano') == (0, 3)
    assert sv.find_view(s, 'Piano') == (2, 3)
    assert sv.find_view(s, 'Tuba') is None


def test_bar_count_mismatch_is_reported(tmp_path):
    make_project(tmp_path, pdf_bars=(4, 3))
    with pytest.raises(ScoreVideoError, match='7 bars and the MusicXML has 8'):
        opened(tmp_path)


def test_repeats_need_bar_order(tmp_path):
    make_project(tmp_path, repeat=True)
    with pytest.raises(ScoreVideoError, match='bar_order'):
        opened(tmp_path)
    pr = opened(tmp_path, bar_order='1-4, 1-8')
    assert len(pr['bars']) == 12
    assert sv.bar_time(pr, '2') == [2.0, 10.0]
    assert sv.bar_time(pr, '2@2') == [10.0]
    assert sv.bar_time(pr, '6.5') == [19.0]
    assert [r[0]['sys'] for r in pr['runs']] == [0, 0, 1]


def test_gradual_tempo_and_unknown_bar(project):
    midi = mido.MidiFile(project/'piece.mid')
    midi.tracks.append(mido.MidiTrack([mido.MetaMessage('set_tempo', tempo=1000000, time=480*8)]))
    midi.save(project/'piece.mid')
    pr = opened(project)
    assert sv.bar_time(pr, '3') == [4.0]
    assert sv.bar_time(pr, '4') == [8.0]
    with pytest.raises(ScoreVideoError, match='unknown bar'):
        sv.bar_time(pr, '99')


def test_camera_errors_name_the_line(project):
    camera = project/'camera.csv'
    camera.write_text('bar,view\n1,page\n3,Tuba\n')
    with pytest.raises(ScoreVideoError, match='line 3: unknown view "Tuba"'):
        sv.read_camera(camera, opened(project))


def test_horn_partitions_include_both_conventions():
    found = list(sv.set_partitions([1, 2, 3, 4], 2))
    assert [[1, 3], [2, 4]] in found and [[1, 2], [3, 4]] in found


@needs_ffmpeg
def test_silence_before_the_music_is_measured(tmp_path):
    make_project(tmp_path, silence=.7)
    sync = sv.measure_offset(tmp_path/'piece.wav', sv.read_tempo(tmp_path/'piece.mid')['onsets'])
    assert abs(sync['offset']-.7) <= .03


def test_hold_extends_the_ending_and_zooms_out(project):
    plain = opened(project)
    assert plain['length'] == plain['duration']
    cfg = sv.load_config(project)
    held = opened(project, style={**cfg['style'], 'hold': 2.0})
    assert abs(held['length']-(held['duration']+2+cfg['style']['fade_out'])) < 1e-6
    _, runs = sv.build_runs(held, [(0.0, 'page', 0.0)], 12)
    w = runs[-1]['w'][-4*12:]
    assert (w[1:] >= w[:-1]-1e-6).all() and w[-1] > w[0]


def run(*args):
    return subprocess.run([sys.executable, '-m', 'score_video', *map(str, args)], capture_output=True, text=True, encoding='utf-8', errors='replace')


def probe(path):
    out = subprocess.check_output(['ffprobe', '-v', 'error', '-show_streams', '-show_format', '-of', 'json', str(path)])
    found = json.loads(out)
    return {s['codec_type']: s for s in found['streams']}, float(found['format']['duration'])


@pytest.mark.parametrize('text', [
    'bar,view\n1,page\n3,Horn\n6.5,system\n',
    'bar,view,min_bars,note\n1,page,0,Title\n3,Horn,,"Solo, soft"\n6.5,system,0,\n\n',
    '\ufeffBar;View\r\n1;Page\r\n3;Horn\r\n6,5;SYSTEM\r\n;\r\n'])
def test_camera_plan_variants(project, text):
    path = project/'camera.csv'
    path.write_bytes(text.encode())
    shots = sv.read_camera(path, opened(project))
    assert [(t, v) for t, v, _ in shots] == [(0, 'page'), (4, 'Horn'), (11, 'system')]
    assert shots[1][2] == sv.MIN_BARS


def test_camera_needs_its_header(project):
    (project/'camera.csv').write_text('1,page\n')
    with pytest.raises(ScoreVideoError, match='bar,view'):
        sv.read_camera(project/'camera.csv', opened(project))


def test_shape_of_the_picture(project):
    pr, shots = opened(project), [(0.0, 'Flute..Piano', 0.0)]
    wide, tall = (sv.build_runs(pr, shots, 12, aspect)[1][0]['w'] for aspect in (16/9, 9/16))
    assert (wide >= tall).all() and wide.mean() > tall.mean()


def test_unknown_setting_is_reported(project):
    (project/'score-video.toml').write_text('bar_ordr = "1-8"\n')
    with pytest.raises(ScoreVideoError, match='unknown setting "bar_ordr"'):
        sv.load_config(project)


def test_format_choices():
    assert formats.choose_format(None, None) == formats.Format('mp4', 'h264')
    assert formats.choose_format('webm', None).codec == 'vp9'
    assert formats.choose_format(None, 'prores').container == 'mov'
    with pytest.raises(ScoreVideoError, match='h264 does not go in webm'):
        formats.choose_format('webm', 'h264')
    with pytest.raises(ScoreVideoError, match='no effect'):
        formats.choose_format(None, 'prores', 20)
    assert formats.parse_resolution('4K') == (3840, 2160)
    assert formats.parse_resolution('1080x1920') == (1080, 1920)
    assert formats.parse_fps('29.97') == Fraction(30000, 1001)
    for bad in ('1081x1921', '10x10', 'big'):
        with pytest.raises(formats.argparse.ArgumentTypeError):
            formats.parse_resolution(bad)


def test_musescore_pdf():
    """MuseScore draws the staff lines bar by bar, a page background and one barline per staff."""
    systems, _ = sv.read_pdf(DATA/'musescore/piece.pdf')
    assert [len(s['bars']) for s in systems] == [8, 8]
    assert [len(s['staves']) for s in systems] == [7, 7]
    assert [len(sv.head_columns(systems[0], 0, b)) for b in range(8)] == [8, 2, 8, 2, 0, 0, 0, 0]   # rests are not notes


@needs_ffmpeg
def test_check_and_preview_end_to_end(tmp_path):
    folder = tmp_path/'Canción nº 1'                            # accents and spaces
    folder.mkdir()
    make_project(folder)
    done = run('preview', folder)
    assert done.returncode == 1 and 'no camera plan' in done.stderr
    done = run('check', folder)
    assert done.returncode == 0, done.stderr
    work = folder/'score-video'
    assert (folder/'camera.csv').read_text().startswith('bar,view\n1,page\n')
    assert (work/'layout-page-01.png').exists()
    (folder/'camera.csv').write_text('bar,view\n1,page\n3,Horn\n6,system\n')
    assert run('check', folder).returncode == 0
    assert 'Horn' in (folder/'camera.csv').read_text()          # an existing plan is never replaced
    (folder/'score-video.toml').write_text((work/'staves.toml').read_text())
    done = run('preview', folder, '--from', '4', '--to', '5', '--jobs', '2')
    assert done.returncode == 0, done.stderr
    assert abs(probe(work/'preview.mp4')[1]-4) < .2
    assert (work/'preview-sheet-01.png').exists()
    assert not list(work.glob('.partial-*'))


@needs_ffmpeg
@pytest.mark.parametrize('codec, container', [(c, k) for c, v in formats.CODECS.items() for k in v.containers])
def test_every_codec_and_container(project, codec, container):
    try:
        formats.Format(container, codec).check_encoders(True)
    except ScoreVideoError as exc:
        pytest.skip(str(exc))
    (project/'camera.csv').write_text('bar,view\n1,page\n3,Horn\n')
    out = project/f'video.{container}'
    done = run('render', project, '--from', '3', '--to', '3', '--jobs', '1', '--resolution', '426x240', '--fps', '29.97',
               '--codec', codec, '--output', out)
    assert done.returncode == 0, done.stderr
    streams, duration = probe(out)
    assert streams['video']['codec_name'] == codec
    assert (streams['video']['width'], streams['video']['height']) == (426, 240)
    assert abs(Fraction(streams['video']['avg_frame_rate'])-Fraction(30000, 1001)) < .05
    assert 'audio' in streams and abs(duration-2) < .15
    if (codec, container) == ('h264', 'mp4'):
        assert 'exists' in run('render', project, '--output', out).stderr


@needs_ffmpeg
def test_a_failure_of_ffmpeg_ends_the_render(project):
    (project/'camera.csv').write_text('bar,view\n1,page\n')
    done = subprocess.run([sys.executable, '-c', """
if __name__ == '__main__':
    from score_video import cli, formats
    formats.Format.video_args = lambda self: ['-c:v', 'no-such-encoder']
    raise SystemExit(cli.main())
""", 'render', str(project), '--resolution', '426x240', '--jobs', '2'], capture_output=True, text=True, timeout=60)
    assert done.returncode == 1 and 'ffmpeg' in done.stderr
    assert not list((project/'score-video').glob('*.mp4'))


@needs_ffmpeg
@pytest.mark.skipif(sys.platform == 'win32', reason='needs POSIX signals')
def test_ctrl_c_leaves_nothing_behind(project):
    (project/'camera.csv').write_text('bar,view\n1,page\n')
    job = subprocess.Popen([sys.executable, '-u', '-m', 'score_video', 'render', str(project), '--jobs', '2'],
                           stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, start_new_session=True,
                           preexec_fn=lambda: signal.signal(signal.SIGINT, signal.SIG_DFL))    # background jobs ignore it
    try:
        while '%' not in job.stdout.readline():                 # wait for the first frames
            assert job.poll() is None
        os.killpg(job.pid, signal.SIGINT)
        _, errors = job.communicate(timeout=20)
        assert job.returncode == 130, errors
    finally:
        if job.poll() is None:
            os.killpg(job.pid, signal.SIGKILL)
    assert not [f for f in (project/'score-video').iterdir()]
