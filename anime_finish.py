"""Measure the final 8K HLG asset for the desktop GPU profile.

Every frame contributes a 1080p point sample. The frame with the highest
sampled peak in each detected shot is also measured at full 8K resolution.
The composer, shot detector, L1 aggregation and bitstream checks are shared
with the full-resolution workflow.
"""
from functools import lru_cache
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import tempfile
import time
import uuid

import numpy as np

import dolby_analysis as da

METHOD = "p84-nvdec-point1080-shot-native-peak-v1"
GRID = (1920, 1080)
NATIVE = (7680, 4320)


class MeterUnavailable(da.AnalysisError):
    """The GPU measurement path is unavailable; the reference analyzer can run."""


@lru_cache(maxsize=4)
def _filter_file_option(ffmpeg):
    # FFmpeg 9 removed -filter_script; older builds lack the new file syntax.
    help_text = subprocess.check_output([ffmpeg, "-hide_banner", "-h", "full"],
                                        stderr=subprocess.STDOUT, creationflags=da._FLAGS, timeout=15)
    return "-filter_script:v" if b"-filter_script " in help_text or b"-filter_script[" in help_text else "-/filter:v"


def _selected_frames(indices):
    # A balanced expression also supports long programs with thousands of cuts.
    if len(indices) == 1:
        return f"eq(n,{indices[0]})"
    middle = len(indices) // 2
    return (f"if(lt(n,{indices[middle]}),{_selected_frames(indices[:middle])},"
            f"{_selected_frames(indices[middle:])})")


def _measure(ffmpeg, base, dimensions, meter, location, expected, folder, cancel, progress, indices=None):
    width, height = dimensions
    filters = []
    if indices is not None:
        filters.append("select='" + _selected_frames(indices) + "'")
    if dimensions != NATIVE:
        filters.append(f"scale_cuda=w={width}:h={height}:interp_algo=nearest")
    # Keep CUDA surfaces until the selected, possibly scaled picture is ready.
    filters.extend(("hwdownload", "format=p010le"))
    graph = folder / "measure.filter"
    graph.write_text(",".join(filters), encoding="ascii")
    cmd = [ffmpeg, "-nostdin", "-v", "error", "-xerror", "-hwaccel", "cuda", "-hwaccel_output_format", "cuda",
           "-extra_hw_frames", "8", "-i", str(base), "-map", "0:v:0", "-an", "-sn", "-dn",
           _filter_file_option(ffmpeg), str(graph), "-fps_mode", "passthrough", "-threads", "1", "-c:v", "rawvideo",
           "-pix_fmt", "p010le", "-f", "rawvideo", "-"]
    detector = da.ShotDetector() if indices is None else None
    measurements = []
    pixels = width * height
    with (folder / "decode.log").open("wb") as errors:
        process = subprocess.Popen(cmd, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=errors,
                                   creationflags=da._FLAGS, bufsize=0)
        reader = da._RawReader(process.stdout)
        try:
            while True:
                raw = reader.frame(pixels * 3, cancel)
                if raw is None:
                    break
                if len(measurements) >= expected:
                    raise da.AnalysisError("The final HEVC carried unexpected extra frames")
                plane = np.frombuffer(raw, "<u2") >> 6
                y = plane[:pixels].reshape(height, width)
                uv = plane[pixels:].reshape(height // 2, width // 2, 2)
                cb, cr = uv[:, :, 0], uv[:, :, 1]
                if detector is not None:
                    detector.push(detector.sketch(y, cb, cr))
                try:
                    measurements.append(meter.stats(y, cb, cr, location))
                except Exception as exc:
                    raise MeterUnavailable("OpenCL 画面测量失败") from exc
                if progress:
                    progress(len(measurements) / expected)
            if process.wait() != 0:
                raise MeterUnavailable("NVDEC 无法读取高精度画面")
        finally:
            reader.stop.set()
            da._stop(process)
            process.stdout.close()
            reader.thread.join(timeout=2)
    if len(measurements) != expected:
        raise da.AnalysisError(f"Expected {expected} frames, measured {len(measurements)}")
    return measurements, (detector.finish() if detector is not None else [])


def _highlight_indices(rows, starts):
    selected = []
    for start, end in zip(starts, starts[1:] + [len(rows)]):
        # Break a peak tie with frame mean, then by distance to shot center.
        selected.append(max(range(start, end), key=lambda i: (
            rows[i]["max_pq"], rows[i]["avg_pq"], -abs(2*i-start-end+1))))
    return selected


def analyze_video(ffmpeg, video, workdir, expected_frames, *, dovi_tool, ffprobe, cancel_check=None, progress=None):
    """Same result contract as dolby_analysis.analyze_video, with explicit sample coverage."""
    if os.environ.get("DOLBY_FORCE_CPU_ANALYSIS") == "1":
        raise MeterUnavailable("当前部署已指定 CPU 参考分析")
    stream = json.loads(da._command([ffprobe, "-v", "error", "-select_streams", "v:0", "-show_streams",
                                     "-of", "json", video], cancel_check))["streams"][0]
    keys = ("codec_name", "pix_fmt", "color_transfer", "color_primaries", "color_space", "color_range",
            "width", "height", "has_b_frames")
    expected = ("hevc", "yuv420p10le", "arib-std-b67", "bt2020", "bt2020nc", "tv", *NATIVE, 0)
    if tuple(stream.get(k) for k in keys) != expected or int(stream.get("nb_frames") or 0) != expected_frames:
        raise da.AnalysisError("8K GPU 分析要求时间线完整、无 B 帧的 10-bit HLG 基础层")
    location = stream.get("chroma_location", "left")
    if location not in ("left", "topleft"):
        raise MeterUnavailable("GPU 流程不支持此色度采样位置")
    folder = Path(workdir).resolve() / ("analysis-" + uuid.uuid4().hex)
    folder.mkdir(parents=True)
    complete = False
    try:
        template = folder / "template.json"
        template_rpu = folder / "template.bin"
        da._atomic_json(template, {"cm_version": "V40", "length": 1})
        da._command([dovi_tool, "generate", "-j", template, "-p", "8.4", "-o", template_rpu], cancel_check)
        composer = da.Profile84Composer(da._json(da._command([dovi_tool, "info", "-i", template_rpu, "-f", "0"], cancel_check)))
        try:
            from dolby_opencl import verified_meter
            meter = verified_meter(composer, da.measure_frame)
        except Exception as exc:
            raise MeterUnavailable("本机未通过 OpenCL 数值校验") from exc
        def subprogress(start, span):
            return (lambda value: progress(start + span * value)) if progress else None
        rows, starts = _measure(ffmpeg, video, GRID, meter, location, expected_frames, folder,
                                cancel_check, subprogress(0, 78))
        selected = _highlight_indices(rows, starts)
        full, _ = _measure(ffmpeg, video, NATIVE, meter, location, len(selected), folder,
                           cancel_check, subprogress(78, 20), selected)
        for index, measurement in zip(selected, full):
            rows[index] = measurement
        raw = folder / "raw.jsonl"
        with raw.open("w", encoding="utf-8", newline="\n") as out:
            for i, row in enumerate(rows):
                da._cancel(cancel_check)
                out.write(json.dumps({"frame": i, "measured_pq": row}) + "\n")
        config = folder / "generator.json"
        stats = folder / "measurements.jsonl"
        temporal = da.write_shot_config(raw, starts, expected_frames, config, stats, cancel_check)
        raw.unlink()
        rpu = folder / "measured-rpu.bin"
        da._command([dovi_tool, "generate", "-j", config, "-p", "8.4", "-o", rpu], cancel_check)
        report = {"schema_version": 2, "method": METHOD, "frames": expected_frames, "width": 7680, "height": 4320,
                  "analysis_kind": "all_frames_point_sampled_plus_full_resolution_highlight_frame_in_every_shot",
                  "sampled_grid": list(GRID), "full_8k_highlight_frames": selected,
                  "all_frames_measured": True, "full_resolution": expected_frames == len(selected),
                  "dolby_algorithm_equivalent": False, "platform_verified": False,
                  "source_sha256": da._sha256(Path(video), cancel_check), "composer_sha256": composer.fingerprint,
                  "arithmetic": "float64 OpenCL", "chroma_location": location, "rpu": str(rpu),
                  "measurements": str(stats), **temporal}
        verification = da.verify_rpu(dovi_tool, rpu, report, cancel_check)
        report.update(verification, written_l1_verified=True)
        report_path = folder / "analysis-report.json"
        da._atomic_json(report_path, report)
        complete = True
        if progress:
            progress(100)
        return {"config_path": config, "rpu_path": rpu, "report_path": report_path, "report": report}
    finally:
        if not complete:
            shutil.rmtree(folder, ignore_errors=True)


def picture_hash(ffmpeg, path, run):
    result = run([ffmpeg, "-nostdin", "-v", "error", "-i", path, "-map", "0:v:0", "-c:v", "copy",
                  "-bsf:v", "hevc_mp4toannexb,filter_units=pass_types=0-31", "-f", "hash", "-hash", "sha256", "-"])
    match = re.search(r"SHA256=([0-9a-f]{64})", result, re.I)
    if not match:
        raise da.AnalysisError("无法检验成片的编码画面")
    return match[1]


def complete_aac_applicable(job, video_duration):
    stream = job.audio_stream
    if (job.cfg.get("audio") or Path(job.audio_source).resolve() != Path(job.cfg["video"]).resolve()
            or job.audio_offset != 0 or stream.get("codec_name") != "aac"
            or "mp4" not in job.info.get("format", {}).get("format_name", "").split(",")
            or float(job.info["stream"].get("start_time") or 0) != 0):
        return False
    try:
        return (stream["time_base"] == f"1/{int(stream['sample_rate'])}"
                and 0 < float(stream["duration"]) <= video_duration + .25)
    except (ValueError, KeyError, TypeError):
        return False


def audio_packet_digest(ffprobe, path, ordinal, cancel_check):
    """Hash the ordered packet payload, integer timestamps, durations and edit-list trims."""
    cmd = [ffprobe, "-v", "error", "-select_streams", f"a:{ordinal}", "-show_packets", "-show_entries",
           "packet=pts,dts,duration,size,data_hash:packet_side_data=side_data_type,skip_samples,discard_padding",
           "-show_data_hash", "sha256", "-of", "compact=p=1:nk=0", str(path)]
    with tempfile.TemporaryFile() as rows:
        process = subprocess.Popen(cmd, stdout=rows, stdin=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                   creationflags=da._FLAGS)
        try:
            while process.poll() is None:
                da._cancel(cancel_check)
                time.sleep(.05)
            if process.returncode:
                raise da.AnalysisError("无法读取音频包和时间轴")
            rows.seek(0)
            digest, count = hashlib.sha256(), 0
            for line in rows:
                da._cancel(cancel_check)
                count += line.startswith(b"packet|")
                digest.update(line)
            if not count:
                raise da.AnalysisError("无法验证空音轨")
            return {"packets": count, "packet_timeline_sha256": digest.hexdigest()}
        finally:
            da._stop(process)
