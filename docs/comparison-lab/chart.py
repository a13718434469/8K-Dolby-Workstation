"""Draw the CC0 motion chart at either input or reference timestamps."""
import argparse
from pathlib import Path
import subprocess

import numpy as np


WIDTH, HEIGHT = 384, 216
CUTS = (18, 34, 39, 44)
CHIPS = (24, 64, 112, 160, 208, 240)
Y, X = np.mgrid[:HEIGHT * 2, :WIDTH * 2] / 2.0 + 0.25


def frame(tick):
    """Render the ideal scene at tick/120 seconds, with four samples per pixel."""
    t = tick / 5
    shot = sum(t >= boundary for boundary in CUTS)
    rgb = np.empty((*X.shape, 3), dtype=np.uint8)
    if shot == 0:
        rgb[:] = (27, 49, 54)
        u = X - 3.6 * t
        radius = np.sqrt(((u - 148) * 0.86) ** 2 + ((Y - 95) * 1.12) ** 2)
        rgb[(radius < 117) & (np.mod(radius, 6) < 1.5)] = (216, 229, 204)
        rgb[(radius < 117) & (np.mod(radius, 24) < 2.8)] = (228, 164, 90)
        teeth = (np.mod(u + 0.12 * Y, 5.5) < 1.25)
        rgb[teeth & (u > 213) & (u < 292) & (Y > 48) & (Y < 149)] = (130, 197, 185)
    elif shot == 1:
        rgb[:] = (224, 184, 136)
        x = 38 + (t - 18) * 19.0
        r2 = ((X - x) / 47) ** 2 + ((Y - 92) / 59) ** 2
        rgb[r2 < 1] = (246, 234, 201)
        rgb[r2 < 0.40] = (164, 68, 48)
        rgb[(np.mod(X + 4, 57) < 9) & (Y > 15) & (Y < 174)] = (37, 66, 66)
    else:
        light = shot == 3
        bg, ink = ((226, 213, 174), (43, 80, 76)) if light else ((34, 63, 66), (235, 205, 148))
        rgb[:] = bg
        stripes = np.mod(X + (0.65 if light else -0.65) * Y + 4 * t, 89) < 15
        rgb[stripes] = ink
        offset = 69 if shot == 2 else 252 if shot == 3 else 159
        rgb[(X - offset) ** 2 + (Y - 90) ** 2 < 38 ** 2] = (194, 104, 70)
    rgb[Y >= 184] = (41, 46, 45)
    for i, value in enumerate(CHIPS):
        rgb[(X >= 16 + 29*i) & (X < 40 + 29*i) & (Y >= 194) & (Y < 206)] = value
    rgb[(X >= 334) & (X < 367) & (Y >= 194) & (Y < 206)] = 224 if shot % 2 else 36
    return np.rint(rgb.reshape(HEIGHT, 2, WIDTH, 2, 3).mean(axis=(1, 3))).astype(np.uint8)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path)
    parser.add_argument("--ffmpeg", default="ffmpeg")
    args = parser.parse_args()
    cmd = [args.ffmpeg, "-v", "error", "-n", "-f", "rawvideo", "-pix_fmt", "rgb24",
           "-s", f"{WIDTH}x{HEIGHT}", "-r", "24", "-i", "-", "-f", "lavfi", "-i",
           "anullsrc=r=48000:cl=stereo", "-map", "0:v", "-map", "1:a", "-t", "2", "-vf",
           "scale=out_color_matrix=bt709,format=yuv420p", "-color_primaries", "bt709",
           "-colorspace", "bt709", "-color_trc", "bt709", "-c:v", "libx264", "-crf", "12",
           "-preset", "medium", "-threads", "2", "-c:a", "aac", "-b:a", "96k",
           "-movflags", "+faststart", str(args.output)]
    proc = subprocess.Popen(cmd, stdin=subprocess.PIPE)
    try:
        for tick in range(0, 240, 5):
            proc.stdin.write(frame(tick).tobytes())
    finally:
        proc.stdin.close()
    if proc.wait():
        raise SystemExit("FFmpeg failed to encode the chart")


if __name__ == "__main__":
    main()
