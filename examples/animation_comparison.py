"""Make the silent Big Buck Bunny README comparison using FFmpeg and Pillow >= 10.1.

python examples/animation_comparison.py original.mp4 master.mp4 comparison.gif
Use --start-frame and --frames to select the same excerpt on both sides.
"""
import argparse
from contextlib import ExitStack
from fractions import Fraction
import json
from pathlib import Path
import subprocess
import tempfile

from PIL import Image, ImageDraw, ImageFont


WIDTH, HEIGHT = 432, 243
HEADER, FOOTER, GUTTER = 44, 32, 4


def stream_info(path):
    return json.loads(subprocess.check_output([
        "ffprobe", "-v", "error", "-select_streams", "v:0", "-show_streams", "-of", "json", str(path)
    ]))["streams"][0]


def layout(source, master):
    w = 2 * WIDTH + GUTTER
    im = Image.new("RGB", (w, HEADER + HEIGHT + FOOTER), "#172127")
    draw = ImageDraw.Draw(im)
    title = ImageFont.load_default(size=19)
    detail = ImageFont.load_default(size=15)
    for x, name, stream, accent in ((0, "Original", source, "#f0f3ef"),
                                    (WIDTH + GUTTER, "8K120 master", master, "#a1e8cc")):
        draw.text((x + 12, 12), name, font=title, fill=accent)
        label = f"{stream['width']} x {stream['height']}   ·   {stream['avg_frame_rate'].split('/')[0]} fps"
        draw.text((x + WIDTH - 12, 22), label, anchor="rm", font=detail, fill="#dae4e3")
    y = HEADER + HEIGHT + FOOTER // 2
    draw.text((12, y), "Big Buck Bunny (2008)  ·  Blender Foundation  ·  CC BY 3.0",
              anchor="lm", font=detail, fill="#d1dcdc")
    draw.text((w - 12, y), "1/5 speed   ·   SDR preview", anchor="rm", font=detail, fill="#a1e8cc")
    return im


def decode(path, start, count, *, hdr):
    # swscale accepts the original release's odd height (359). Keep 16-bit YUV
    # until zscale converts to display-referred, full-range sRGB for the browser.
    filters = [f"trim=start_frame={start}:end_frame={start + count}",
               f"scale={WIDTH}:{HEIGHT}:flags=lanczos,format=yuv444p16le"]
    if hdr:
        # View the HLG base layer on a 100-nit SDR reference. A 1000-nit HLG
        # reference display has a peak of 10 at this normalization.
        filters += ["zscale=rin=limited:pin=bt2020:min=bt2020nc:tin=arib-std-b67:t=linear:npl=100",
                    "format=gbrpf32le", "zscale=p=bt709", "tonemap=mobius:param=0.3:peak=10",
                    "zscale=t=iec61966-2-1:r=full:dither=error_diffusion", "format=gbrp"]
    else:
        filters += ["zscale=rin=limited:pin=smpte170m:min=smpte170m:tin=bt709:"
                    "p=bt709:t=iec61966-2-1:r=full:dither=error_diffusion", "format=gbrp"]
    return subprocess.Popen([
        "ffmpeg", "-nostdin", "-v", "error", "-threads", "2", "-i", str(path), "-map", "0:v:0",
        "-vf", ",".join(filters), "-filter_threads", "1", "-fps_mode", "passthrough",
        "-f", "rawvideo", "-c:v", "rawvideo", "-threads", "1", "-pix_fmt", "rgb24", "pipe:1"
    ], stdout=subprocess.PIPE)


def frame(pipe):
    size = WIDTH * HEIGHT * 3
    data = pipe.read(size)
    if len(data) != size:
        raise ValueError("The requested excerpt extends beyond a decoded video stream.")
    return Image.frombytes("RGB", (WIDTH, HEIGHT), data)


def make(source, master, output, start, count):
    a, b = stream_info(source), stream_info(master)
    expected = ("color_primaries", "color_space", "color_transfer", "color_range")
    if (tuple(a.get(k) for k in expected) != ("smpte170m", "smpte170m", "bt709", "tv")
            or tuple(b.get(k) for k in expected) != ("bt2020", "bt2020nc", "arib-std-b67", "tv")
            or Fraction(a["avg_frame_rate"]) != 24 or Fraction(b["avg_frame_rate"]) != 120
            or (b["width"], b["height"]) != (7680, 4320)):
        raise ValueError("Expected the original 24 fps SMPTE 170M excerpt and its 8K120 HLG master.")
    if start < 0 or count <= 0 or output.exists() or output.suffix.lower() not in (".gif", ".webp"):
        raise ValueError("Choose a positive frame count and a new .gif or .webp output path.")
    canvas = layout(a, b)
    with tempfile.TemporaryDirectory(dir=output.parent) as scratch, ExitStack() as stack:
        pending = Path(scratch) / output.name
        left = stack.enter_context(decode(source, start, count, hdr=False))
        right = stack.enter_context(decode(master, start * 5, count * 5, hdr=True))
        # The held original advances once per five output ticks; the master
        # advances on every tick. Both panels are clocked at 24 Hz for display.
        options = (["-filter_complex_threads", "1", "-filter_complex",
                    "split[a][b];[a]palettegen=stats_mode=diff[p];[b][p]paletteuse=dither=bayer:bayer_scale=4", "-loop", "0"]
                   if output.suffix.lower() == ".gif" else
                   ["-c:v", "libwebp_anim", "-q:v", "75", "-compression_level", "4", "-loop", "0"])
        encoder = stack.enter_context(subprocess.Popen([
            "ffmpeg", "-nostdin", "-v", "error", "-f", "rawvideo", "-pix_fmt", "rgb24",
            "-s", f"{canvas.width}x{canvas.height}", "-r", "24", "-i", "pipe:0", *options, str(pending)
        ], stdin=subprocess.PIPE))
        try:
            for _ in range(count):
                canvas.paste(frame(left.stdout), (0, HEADER))
                for _ in range(5):
                    canvas.paste(frame(right.stdout), (WIDTH + GUTTER, HEADER))
                    encoder.stdin.write(canvas.tobytes())
            encoder.stdin.close()
            if any(p.wait() for p in (left, right, encoder)):
                raise RuntimeError("FFmpeg failed while building the preview.")
            pending.rename(output)
        finally:
            for p in (left, right, encoder):
                if p.poll() is None:
                    p.kill()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    for arg in ("source", "master", "output"):
        parser.add_argument(arg, type=Path)
    parser.add_argument("--start-frame", type=int, default=0)
    parser.add_argument("--frames", type=int, default=60)
    args = parser.parse_args()
    make(args.source, args.master, args.output, args.start_frame, args.frames)
