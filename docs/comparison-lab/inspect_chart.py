"""Evaluate the two moving shots against their generated 120 Hz reference."""
import argparse
import hashlib
import json
from pathlib import Path
import subprocess

import numpy as np
from PIL import Image, ImageDraw, ImageFont

from chart import CHIPS, CUTS, HEIGHT, WIDTH, frame


def decode(path, hdr):
    # All structural measurements are made on the input grid, after HLG-to-SDR
    # display conversion. The released master remains the original 8K stream.
    vf = f"scale={WIDTH}:{HEIGHT}:flags=area"
    if hdr:
        vf += (",zscale=t=linear:npl=100,format=gbrpf32le,zscale=p=bt709,"
               "tonemap=tonemap=mobius:desat=0,zscale=t=bt709:m=bt709:r=tv")
    data = subprocess.check_output(["ffmpeg", "-v", "error", "-i", str(path), "-map", "0:v:0",
                                    "-an", "-vf", vf, "-pix_fmt", "rgb24", "-fps_mode", "passthrough",
                                    "-f", "rawvideo", "-"])
    return np.frombuffer(data, dtype=np.uint8).reshape(-1, HEIGHT, WIDTH, 3)


def normalized_luma(rgb):
    y = rgb @ np.array((0.2126, 0.7152, 0.0722), dtype=np.float32)
    levels = [np.median(y[197:203, 21+29*i:35+29*i]) for i in range(len(CHIPS))]
    if any(b <= a for a, b in zip(levels, levels[1:])):
        raise ValueError(f"Calibration chips could not be resolved: {levels}")
    return np.interp(y, levels, CHIPS).astype(np.float32)


def edges(gray):
    dy, dx = np.gradient(gray)
    return np.hypot(dx, dy) > 25


def near(mask):
    h, w = mask.shape
    padded = np.pad(mask, 1)
    return np.logical_or.reduce([padded[y:y+h, x:x+w] for y in range(3) for x in range(3)])


ROI = np.s_[8:178, 12:372]


def edge_match(actual, ideal):
    predicted, target = edges(normalized_luma(actual))[ROI], edges(normalized_luma(ideal))[ROI]
    missed = target & ~near(predicted)
    extra = predicted & ~near(target)
    precision = 1 - extra.sum() / max(1, predicted.sum())
    recall = 1 - missed.sum() / max(1, target.sum())
    return float(2 * precision * recall / max(1e-9, precision + recall)), missed | extra


def crop_origin(disagreement):
    # Select the patch with the largest count of misplaced or missing edges.
    h, w = disagreement.shape
    points = [(int(disagreement[y:y+64, x:x+112].sum()), x, y)
              for y in range(0, h-63, 4) for x in range(0, w-111, 4)]
    _, x, y = max(points, key=lambda v: v[0])
    return x + 12, y + 8


def font(size):
    for name in ("segoeui.ttf", "DejaVuSans.ttf"):
        try:
            return ImageFont.truetype(name, size)
        except OSError:
            pass
    return ImageFont.load_default()


def board(rows, dest):
    canvas = Image.new("RGB", (1072, 552), "#152126")
    draw = ImageDraw.Draw(canvas)
    for i, title in enumerate(("Source · 24 fps hold", "Export · 8K120", "Reference · 120 Hz")):
        draw.text((20 + i*350, 12), title, font=font(20), fill="#e5eddf")
    for row, (label, images, tick, origin) in enumerate(rows):
        x, y = origin
        top = 53 + row*247
        draw.text((20, top), f"{label}   /   output frame {tick}   /   {tick/120:.3f} s",
                  font=font(16), fill="#b5ccc4")
        for col, pixels in enumerate(images):
            patch = Image.fromarray(pixels[y:y+64, x:x+112])
            patch = patch.resize((336, 192), Image.Resampling.NEAREST)
            canvas.paste(patch, (20 + col*350, top+30))
    canvas.save(dest, optimize=True)


def cut_strip(source, master, dest):
    canvas = Image.new("RGB", (1120, 300), "#152126")
    draw = ImageDraw.Draw(canvas)
    for column, cut in enumerate(CUTS[1:]):
        x = 109 + 336 * column
        draw.text((x, 10), f"{cut/24:.3f} s", font=font(18), fill="#e5eddf")
        for row, (frames, idx) in enumerate(((source, cut), (master, cut*5))):
            y = 47 + 128 * row
            for n, image in enumerate(frames[idx-1:idx+1]):
                patch = Image.fromarray(image).resize((152, 86), Image.Resampling.LANCZOS)
                canvas.paste(patch, (x + 155*n, y))
                draw.text((x + 155*n, y+88), f"#{idx-1+n}", font=font(14), fill="#b5ccc4")
    for row, title in enumerate(("Source", "Export")):
        draw.text((12, 75+128*row), title, font=font(18), fill="#e5eddf")
    canvas.save(dest, optimize=True)


def comparison_clips(source, master, folder):
    folder.mkdir(parents=True, exist_ok=True)
    for name, first, stop in (("pan", 0, 90), ("occlusion", 90, 170), ("cuts", 170, 240)):
        dest = folder / f"motion-lab-{name}-comparison.mp4"
        cmd = ["ffmpeg", "-y", "-v", "error", "-f", "rawvideo", "-pix_fmt", "rgb24",
               "-s", "788x282", "-r", "30", "-i", "-", "-an", "-c:v", "libx264",
               "-pix_fmt", "yuv420p", "-crf", "15", "-threads", "2", "-movflags", "+faststart", str(dest)]
        canvas = Image.new("RGB", (788, 282), "#152126")
        draw = ImageDraw.Draw(canvas)
        label = font(16)
        draw.text((7, 3), "Source   /   24 fps", font=label, fill="#e5eddf")
        draw.text((398, 3), "Export   /   8K120 downsample", font=label, fill="#e5eddf")
        proc = subprocess.Popen(cmd, stdin=subprocess.PIPE)
        try:
            for i in range(first, stop):
                canvas.paste(Image.fromarray(source[i//5]), (6, 32))
                canvas.paste(Image.fromarray(master[i]), (398, 32))
                draw.rectangle((3, 251, 785, 276), fill="#152126")
                draw.text((7, 252), f"1/4 speed    |    frame {i//5}", font=label, fill="#c4d2c9")
                draw.text((398, 252), f"frame {i}    |    t = {i/120:.3f} s", font=label, fill="#c4d2c9")
                proc.stdin.write(canvas.tobytes())
        finally:
            proc.stdin.close()
        if proc.wait():
            raise SystemExit(f"FFmpeg failed to write {dest}")


def probe(path):
    data = subprocess.check_output(["ffprobe", "-v", "error", "-show_streams", "-of", "json", str(path)])
    streams = json.loads(data)["streams"]
    v = next(s for s in streams if s["codec_type"] == "video")
    audio = next(s for s in streams if s["codec_type"] == "audio")
    dovi = next((s for s in v.get("side_data_list", []) if "dv_profile" in s), {})
    return dict(width=v["width"], height=v["height"], fps=v["avg_frame_rate"],
                frames=int(v["nb_frames"]), audio=audio["codec_name"], dv_profile=dovi.get("dv_profile"),
                compatibility=dovi.get("dv_bl_signal_compatibility_id"), level=dovi.get("dv_level"))


def audio_hash(path):
    data = subprocess.check_output(["ffmpeg", "-v", "error", "-i", str(path), "-map", "0:a:0",
                                    "-c:a", "copy", "-f", "adts", "-"])
    return hashlib.sha256(data).hexdigest()


def packet_times(path):
    raw = subprocess.check_output(["ffprobe", "-v", "error", "-select_streams", "v", "-show_packets",
                                   "-show_entries", "packet=pts_time", "-of", "json", str(path)])
    return sorted(float(p["pts_time"]) for p in json.loads(raw)["packets"])


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path)
    parser.add_argument("master", type=Path)
    parser.add_argument("folder", type=Path)
    parser.add_argument("--clips", type=Path, help="also write three quarter-speed, side-by-side MP4 previews")
    args = parser.parse_args()
    source, master = decode(args.source, False), decode(args.master, True)
    if (len(source), len(master)) != (48, 240):
        raise ValueError(f"Unexpected decoded frame counts: {len(source)}, {len(master)}")
    clips = {}
    for path, label in ((args.source, "source"), (args.master, "export")):
        clips[label] = dict(probe(path), sha256=hashlib.sha256(path.read_bytes()).hexdigest(),
                            audio_adts_sha256=audio_hash(path))
    if clips["source"]["audio_adts_sha256"] != clips["export"]["audio_adts_sha256"]:
        raise ValueError("AAC payload differs")
    src_pts, out_pts = packet_times(args.source), packet_times(args.master)
    new_marker = [float(np.median(normalized_luma(rgb)[197:203, 340:362])) for rgb in master]
    src_marker = [float(np.median(normalized_luma(rgb)[197:203, 340:362])) for rgb in source]
    def flips(marker):
        return [i for i in range(1, len(marker)) if (marker[i] > 130) != (marker[i-1] > 130)]
    if flips(src_marker) != list(CUTS):
        raise ValueError("Input marker does not match the specified shot timeline")
    results = {"files": clips, "cut_source_frames": flips(src_marker), "cut_output_frames": flips(new_marker),
               "source_cut_pts_seconds": [src_pts[i] for i in flips(src_marker)],
               "output_cut_pts_seconds": [out_pts[i] for i in flips(new_marker)],
               "mixed_marker_frames": [i for i,v in enumerate(new_marker) if 83 < v < 177], "motion": {}}
    sidecar = Path(str(args.master) + ".quality.json")
    if sidecar.exists():
        exported = json.loads(sidecar.read_text(encoding="utf-8"))["export"]
        sr = exported["video_super_resolution"]
        results["pipeline"] = {"decode_verified": exported["decode_verified"],
            "cut_protection": exported["cut_protection"], "cadence": exported["picture_plan"]["method"],
            "inference": {k: sr[k] for k in ("applied", "model", "model_output_size", "output_size",
                                            "inferred_frames", "reused_frames", "weights_sha256")}}
    rows, interior_rows = [], []
    for shot, title, start, end in (("fine_lines", "Pan across fine lines", 0, 90),
                                    ("occlusion", "Fast occlusion", 90, 170)):
        scored = []
        for tick in range(start, end):
            if tick % 5 == 0:
                continue
            ideal = frame(tick)
            value, _ = edge_match(master[tick], ideal)
            held, _ = edge_match(source[tick//5], ideal)
            scored.append((tick, value, held))
        tick, worst, _ = min(scored, key=lambda p: p[1])
        ideal = frame(tick)
        _, disagreement = edge_match(master[tick], ideal)
        origin = crop_origin(disagreement)
        rows.append((title, (source[tick//5], master[tick], ideal), tick, origin))
        results["motion"][shot] = {
            "intermediate_frames_scored": len(scored),
            "mean_tolerant_edge_f1": round(float(np.mean([v[1] for v in scored])), 4),
            "mean_source_hold_f1": round(float(np.mean([v[2] for v in scored])), 4),
            "worst_frame": tick, "worst_f1": round(worst, 4), "crop_xywh": [*origin, 112, 64],
        }
        interior = [sample for sample in scored if start + 5 <= sample[0] < end - 5]
        tick, worst, _ = min(interior, key=lambda p: p[1])
        ideal = frame(tick)
        _, disagreement = edge_match(master[tick], ideal)
        origin = crop_origin(disagreement)
        interior_rows.append((title, (source[tick//5], master[tick], ideal), tick, origin))
        results["motion"][shot].update(interior_worst_frame=tick, interior_worst_f1=round(worst, 4),
                                      interior_crop_xywh=[*origin, 112, 64])
    board(rows, args.folder / "worst-frames.png")
    board(interior_rows, args.folder / "interior-frames.png")
    cut_strip(source, master, args.folder / "cut-strip.png")
    if args.clips:
        comparison_clips(source, master, args.clips)
    (args.folder / "verification.json").write_text(json.dumps(results, indent=2) + "\n", encoding="utf-8")


if __name__ == "__main__":
    main()
