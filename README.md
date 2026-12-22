# score-video

[![Tests](https://github.com/pjorquera/score-video/actions/workflows/tests.yml/badge.svg?branch=main)](https://github.com/pjorquera/score-video/actions/workflows/tests.yml?query=branch%3Amain)

Turn a music score into a video. The camera moves over the page and zooms in on the instruments you choose, the notes light up as they sound, in a colour for each family, and the rest of the score is dimmed.

You export five files from your notation program, or write them yourself, and `score-video` does the rest on your own computer: it finds the bars and staves in the PDF, follows the tempo of the MIDI and renders the video with your audio.

It runs on macOS, Windows and Linux.

![The camera goes from the whole page to the celesta, and then to the woodwinds, as their notes light up](docs/example.gif)

This is an excerpt of *Merry Morgue Waltz*. [Watch the complete video, with sound, on YouTube](https://youtu.be/go7VhIoYIj4).

## Requirements

- [Python](https://www.python.org/downloads/) 3.11 or later
- [FFmpeg](https://ffmpeg.org/download.html), with `ffmpeg` and `ffprobe` in the `PATH`

| System | Install FFmpeg with |
|---|---|
| macOS | `brew install ffmpeg` |
| Windows | `winget install Gyan.FFmpeg` |
| Debian, Ubuntu | `sudo apt install ffmpeg` |

Then install `score-video` with [uv](https://docs.astral.sh/uv/) or [pipx](https://pipx.pypa.io/):

```sh
uv tool install git+https://github.com/pjorquera/score-video
```

```sh
pipx install git+https://github.com/pjorquera/score-video
```

## The files of a piece

Put these five files in one folder. The names do not matter, only the extensions:

| File | What it is for |
|---|---|
| `.flac` | The final audio. `.wav` and `.aiff` also work |
| `.pdf` | The full score, as it will be seen |
| `.mid` | The tempo, including gradual changes |
| `.musicxml` | The notes and instruments. `.mxl` also works |
| `.csv` | The camera plan: where to look, and when |

Export the first four from the same version of the same score. If you change something in the score, export them all again.

### The PDF

- **Landscape.** Video is wide. A landscape page, ideally 16:9, fills the screen; a portrait page leaves empty paper at both sides whenever the whole page is shown. Portrait works, with a warning.
- **Vector graphics.** Export it from the notation program. The tool reads the staff lines, barlines and noteheads as shapes, and needs them to stay sharp in close-ups. A scan, a photo or a PDF made of images does not work.
- **The full score**, not a part, with no multi-bar rests and no crop marks.

It has been tested with PDFs from Dorico and MuseScore Studio. Other programs may work if their music font follows the [SMuFL](https://www.smufl.org/) standard.

### The camera plan

A CSV file with one row per shot. Each shot lasts until the next one:

```csv
bar,view
1,page
4,Fl
8,Fl..Bsn
12.5,VlnI..DB
16,system
24,page
```

**`bar`** is the bar number where the shot starts. `12.5` is halfway through bar 12, and `12@2` is the second time bar 12 is played.

**`view`** is what the camera frames:

| View | Frames |
|---|---|
| `page` | The whole page |
| `system` | All the staves of the current system |
| `Fl` | One instrument |
| `Fl..Bsn` | Every staff from the flute down to the bassoon |

`score-video check` prints the names you can use. They come from the abbreviations in the score. If there are several horns, `Hn` is all of them and `Hn1` is the staff of the first.

The camera follows the music along the staff, moves in slowly and starts each move a little early so that it arrives on time. None of that needs rows.

A close-up shows at least three bars, so that the camera does not rush. To change that in a shot, add an optional `min_bars` column: more bars make it wider and calmer. Any other column is ignored, so you can keep notes in one.

Some advice for a good plan:

- Follow what a listener would follow: the melody, an entry, an answer. The busiest staff is often the accompaniment.
- Change with the phrase. Shots shorter than about four seconds feel nervous.
- Stay on `page` for the first five seconds so that the title can be read.
- Use `system` for tuttis and climaxes, and avoid short visits to distant staves.

## How to use it

**1. Check the files.** This compares them with each other and lists the staves. If there is no camera plan, it writes a draft, `camera.csv`, based on which instruments play the most notes.

```sh
score-video check my-piece
```

Everything else it creates goes to a `score-video` folder inside `my-piece`. Open the `layout-page-*.png` images there: the bar numbers in red and the staff names on the right must match the score.

**2. Edit the camera plan** and look at a preview. It takes a fraction of the time of the final video, and comes with contact sheets: images with a picture every two seconds, labelled with bar and time.

```sh
score-video preview my-piece
```

**3. Render the video.**

```sh
score-video render my-piece
```

By default it is 1080p at 60 frames per second, H.264 with AAC audio in an MP4 file, which plays almost anywhere. This makes a 4K video at 30 frames per second in HEVC:

```sh
score-video render my-piece --resolution 4k --fps 30 --codec hevc
```

Rendering uses most of the processor and can take several minutes per minute of music; 4K takes about four times as long as 1080p. Try a passage first with `--from` and `--to`:

```sh
score-video render my-piece --from 16 --to 24
```

### Options of `render`

| Option | Values | Default |
|---|---|---|
| `--resolution` | `720p`, `1080p`, `1440p`, `4k` or any size, such as `1080x1920` for a vertical video | `1080p` |
| `--fps` | Any rate, such as `24`, `25`, `29.97`, `30`, `50` or `60` | `60` |
| `--container` | `mp4`, `mov`, `mkv`, `webm` | `mp4`, or the usual one for the codec |
| `--codec` | `h264`, `hevc`, `av1`, `vp9`, `prores` | `h264`, or `vp9` in `webm` |
| `--crf` | Quality: a lower number is better and larger | High quality for each codec |
| `--output` | File to write. Its extension can also choose the container | In the `score-video` folder |
| `--from`, `--to` | First and last bar | The whole piece |
| `--no-audio` | Leaves the audio out | |
| `--overwrite` | Replaces an existing video | |
| `--jobs` | Processes to use. Fewer need less memory | All processors but two |

These are the possible combinations:

| Codec | Containers | Good for |
|---|---|---|
| `h264` | `mp4`, `mov`, `mkv` | Playing anywhere |
| `hevc` | `mp4`, `mov`, `mkv` | Smaller files, 4K |
| `av1` | `mp4`, `mkv`, `webm` | The smallest files |
| `vp9` | `webm`, `mkv`, `mp4` | The web |
| `prores` | `mov`, `mkv` | Editing. The files are very large |

The audio is AAC in `mp4` and `mov`, Opus in `webm`, lossless FLAC in `mkv` and uncompressed in ProRes `mov`.

If a folder has several files of one kind, choose with `--audio`, `--pdf`, `--midi`, `--musicxml` or `--camera`, in any command.

### Corrections and style

Most pieces need no settings. When one does, put a `score-video.toml` file next to the score, with only the lines you need:

```toml
# Order in which the bars are played, if the score has repeats
bar_order = "1-8, 1-7, 9-40"

# Seconds from the start of the audio to the start of the MIDI. It is measured if you leave it out
audio_offset = 0.35

[style]
paper = [248, 243, 232]   # colours are red, green, blue
ink = [28, 26, 30]
dim = 0.30                # how visible the other staves are, from 0 to 1
glow = 0.17               # strength of the colour behind the notes
fade_in = 0.8             # seconds
fade_out = 2.0
hold = 0.0                # seconds to keep the score on screen after the audio

[style.colors]
wood = [31, 122, 104]     # also brass, percussion, keys, strings and voice
```

## If something goes wrong

- **The PDF and the MusicXML have a different number of bars.** They were exported at different moments, or the PDF is a part or has multi-bar rests.
- **The MIDI lasts longer than the bars.** The score has repeats: set `bar_order`.
- **A staff has the wrong name in the layout images.** Copy the list in `score-video/staves.toml` to your `score-video.toml`, above `[style]`, and correct it.
- **The audio may not follow the MIDI.** Export both again with the same tempo settings. In very soft or sustained music this can be a false alarm, so listen to the preview.

Cue staves and ossias are not supported.

## Development

```sh
uv sync
uv run pytest
```

## License

[MIT](LICENSE) © 2026 Pedro Jorquera

The libraries it installs have their own licenses. In particular, [PyMuPDF](https://pymupdf.readthedocs.io/) is available under the AGPL or a commercial license, which matters if you distribute a product that includes it.
