"""Offline two-pass Anime4K and HLG rendering for the measured 1080p24 profile."""
from __future__ import annotations

from contextlib import contextmanager
from fractions import Fraction
import hashlib
import math
import os
from pathlib import Path
import shutil
import tempfile
import threading

import numpy as np

from hdr_remaster import write_lut

ASSETS = Path(__file__).resolve().parent / "assets" / "anime-profile"
PROFILE = "anime4k-1080p24-hlg600-v1"
WEIGHTS = {
    "Anime4K_Upscale_CNN_x2_M.glsl": "716e02098a68f0d648761f2b96b4dd139e1cb09b174bb369fca3aa34328fff7e",
    "Anime4K_Upscale_CNN_x2_S.glsl": "4c53ec2e287908f7ee7bcb266b0170421626d663576468b7d7dafc62962649a4",
}
SIZE = 65


class ProfileUnavailable(RuntimeError):
    """An input or local GPU capability is unsuitable; use the normal export path."""


def eligible(info, plan=None, tools=None):
    """Identify matching input signals; hardware and presentation timestamps are tested at render time."""
    stream = info.get("stream", {})
    try:
        nominal = Fraction(stream.get("r_frame_rate", "0"))
        actual = Fraction(info.get("fps_fraction", "0"))
        count = int(info.get("total_frames", 0))
        duration = float(info.get("duration", 0))
    except (TypeError, ValueError, ZeroDivisionError, OverflowError):
        return False
    return (
        (info.get("width"), info.get("height")) == (1920, 1080)
        and info.get("rotation", 0) == 0 and stream.get("sample_aspect_ratio") in ("1:1", "1/1")
        and stream.get("field_order") in (None, "unknown", "progressive")
        and not info.get("dv_profile") and info.get("bit_depth") == 8
        and info.get("pix_fmt") in ("yuv420p", "nv12") and info.get("color_range") == "tv"
        and all(info.get(key) == "bt709" for key in ("color_space", "color_primaries", "color_transfer"))
        and nominal == 24 and abs(actual - 24) < Fraction(1, 100) and count >= 2
        and math.isfinite(duration) and abs(duration - count / 24) <= .004
        and (plan is None or (list(plan.get("output_size", [])) == [7680, 4320]
                              and plan.get("method") == "motion_interpolation"))
    )


def _check_timeline(job, ffprobe, scratch):
    """Check all presentation times against the 24 fps grid, allowing millisecond packet rounding and B pictures."""
    stream = job.info["stream"]
    count = int(job.info["total_frames"])
    try:
        tick = Fraction(stream["time_base"])
        origin = int(stream["start_pts"])
    except (KeyError, TypeError, ValueError, ZeroDivisionError) as exc:
        raise ProfileUnavailable("原片缺少可核对的时间基准") from exc
    if tick <= 0 or tick > Fraction(1, 250):
        raise ProfileUnavailable("原片时间戳精度不足以确认 24 帧节奏")
    path = scratch / "clock.csv"
    job._run([ffprobe, "-v", "error", "-select_streams", str(stream["index"]), "-show_packets",
              "-show_entries", "packet=pts", "-of", "csv=p=0", "-o", path, job.cfg["video"]], cwd=scratch)
    seen = bytearray(count)
    scale = float(tick * 24)
    tolerance = max(.0011, float(tick) * 1.1) * 24
    with path.open(encoding="utf-8-sig") as fp:
        for n, line in enumerate(fp):
            if n % 2048 == 0:
                job._boundary()
            line = line.partition(",")[0].strip()
            if not line:
                continue
            try:
                position = (int(line) - origin) * scale
            except ValueError as exc:
                raise ProfileUnavailable("原片包含缺失的帧时间戳") from exc
            index = round(position)
            if not 0 <= index < count or abs(index-position) > tolerance or seen[index]:
                raise ProfileUnavailable("原片采用可变帧时间，沿用原有处理流程")
            seen[index] = 1
    if 0 in seen:
        raise ProfileUnavailable("原片时间线有缺帧，沿用原有处理流程")
    return count * 2


def _models():
    parts = []
    for index, (name, digest) in enumerate(WEIGHTS.items(), 1):
        try:
            data = (ASSETS / name).read_bytes().replace(b"\r\n", b"\n")
        except OSError as exc:
            raise ProfileUnavailable("本地缺少 Anime4K 模型") from exc
        if hashlib.sha256(data).hexdigest() != digest:
            raise ProfileUnavailable("本地 Anime4K 模型未通过完整性校验")
        parts.append(data.replace(b"conv2d", f"stage{index}_conv2d".encode("ascii")))
    return parts


def _make_shader(job, ffmpeg, scratch, models):
    # Bake the same zimg colour transforms and tetrahedral 600-nit linear-light LUT
    # used by the CPU reference. A MAIN-stage 3D texture works on decoded RGB;
    # libplacebo's input conversion LUT would instead replace YUV decoding.
    hdr = write_lut(scratch / "linear.cube", 600, job._boundary)
    blue, green, red = np.indices((SIZE, SIZE, SIZE), dtype=np.float32) / (SIZE - 1)
    np.stack((green, blue, red)).astype("<f4", copy=False).tofile(scratch / "grid.gbr")
    transform = ("zscale=pin=bt709:tin=bt709:min=gbr:rin=full:p=bt709:t=linear:m=gbr:r=full:npl=100,"
                 "format=gbrpf32le,zscale=pin=bt709:tin=linear:min=gbr:rin=full:p=bt2020:t=linear:m=gbr:r=full,"
                 "lut3d=file=linear.cube:interp=tetrahedral,"
                 "zscale=pin=bt2020:tin=linear:min=gbr:rin=full:p=bt2020:t=arib-std-b67:m=gbr:r=full:npl=100,"
                 "format=gbrpf32le")
    job._run([ffmpeg, "-nostdin", "-v", "error", "-y", "-f", "rawvideo", "-pixel_format", "gbrpf32le",
              "-video_size", f"{SIZE*SIZE}x{SIZE}", "-i", "grid.gbr", "-vf", transform, "-frames:v", "1",
              "-f", "rawvideo", "signal.gbr"], cwd=scratch)
    samples = np.fromfile(scratch / "signal.gbr", dtype="<f4")
    if samples.size != SIZE**3 * 3 or not np.isfinite(samples).all():
        raise ProfileUnavailable("本机色彩转换未生成完整的 HLG 查找表")
    rgb = samples.reshape(3, -1)[[2, 0, 1]].T
    if np.max(np.abs(rgb[0])) > .003 or np.max(np.abs(rgb[-1] - .92155)) > .003:
        raise ProfileUnavailable("本机色彩转换未通过黑位和峰值校验")
    texels = np.full((SIZE**3, 4), 65535, dtype="<u2")
    texels[:, :3] = np.rint(np.clip(np.round(rgb.astype(np.float64), 8), 0, 1) * 65535).astype("<u2")
    grade = (b"//!TEXTURE WORKSTATION\n//!SIZE 65 65 65\n//!FORMAT rgba16\n"
             b"//!FILTER LINEAR\n//!BORDER CLAMP\n" + texels.tobytes().hex().encode("ascii") + b"""
//!DESC Workstation verified display-referred Rec.709 to BT.2020 HLG look
//!HOOK MAIN
//!BIND MAIN
//!BIND WORKSTATION
vec4 hook() {
    vec4 pixel = MAIN_tex(MAIN_pos);
    vec3 coord = (clamp(pixel.rgb,0.0,1.0)*64.0+0.5)/65.0;
    return vec4(texture(WORKSTATION,coord).rgb,pixel.a);
}
""")
    (scratch / "model-grade.glsl").write_bytes(b"\n".join([*models, grade]))
    return {**hdr, "gpu_grade_sha256": hashlib.sha256(grade).hexdigest()}


def _graph(count, interpolate=True):
    timing = ("setpts=PTS-STARTPTS,tpad=stop_mode=clone:stop=3,"
              "minterpolate=fps=48:mi_mode=mci:mc_mode=obmc:mb_size=16:me=epzs:search_param=12:scd=fdiff,"
              f"trim=end_frame={count},") if interpolate else ""
    return (timing + "setparams=color_primaries=bt709:color_trc=bt709:colorspace=bt709:range=limited,"
            "libplacebo=w=7680:h=4320:format=p010le:range=tv:color_primaries=bt709:color_trc=bt709:"
            "colorspace=bt2020nc:peak_detect=0:upscaler=ewa_lanczos:antiringing=0.3:custom_shader_path=model-grade.glsl,"
            "hwdownload,format=p010le,"
            "setparams=color_primaries=bt2020:color_trc=arib-std-b67:colorspace=bt2020nc:range=limited,setsar=1")


def _encode(ffmpeg, inputs, graph, frames, output, progress=False):
    return [ffmpeg, "-nostdin", "-hide_banner", "-v", "warning", "-y",
            "-init_hw_device", "vulkan=vk:0", "-filter_hw_device", "vk", *inputs,
            "-an", "-sn", "-dn", "-vf", graph, "-frames:v", str(frames), "-fps_mode", "passthrough",
            "-c:v", "hevc_nvenc", "-preset", "p4", "-tune", "hq", "-profile:v", "main10", "-bf", "0", "-g", "96",
            "-rc", "vbr", "-cq", "18", "-b:v", "0", "-maxrate", "165M", "-bufsize", "250M",
            "-color_range", "tv", "-colorspace", "bt2020nc", "-color_primaries", "bt2020", "-color_trc", "arib-std-b67",
            "-tag:v", "hvc1", "-video_track_timescale", "48000",
            *(["-nostats", "-progress", "progress.txt", "-stats_period", "2"] if progress else []), "-f", "mp4", output]


def _check_gpu(job, ffmpeg, scratch):
    # Every bar is clipped to integral 8-bit BT.709 studio-range source values.
    # The expected YCbCr values were measured with the CPU workstation transform.
    colors = np.array(((0, 0, 0), (255, 255, 255), (255, 0, 0), (0, 255, 0), (0, 0, 255)), dtype=float) / 255
    y = colors @ np.array([.2126, .7152, .0722])
    rows = (16 + y * 219, 128 + (colors[:, 2] - y) * 112 / (1 - .0722),
            128 + (colors[:, 0] - y) * 112 / (1 - .2126))
    with (scratch / "bars.yuv").open("wb") as fp:
        for levels, scale in zip(rows, (1, 2, 2)):
            fp.write(np.tile(np.repeat(np.rint(levels).astype(np.uint8), 384 // scale), (1080 // scale, 1)).tobytes())
    inputs = ["-f", "rawvideo", "-pixel_format", "yuv420p", "-video_size", "1920x1080", "-framerate", "48",
              "-i", "bars.yuv", "-map", "0:v:0"]
    job._run(_encode(ffmpeg, inputs, _graph(1, False), 1, "gpu-check.mp4"), cwd=scratch)
    # Area/edge resampling is unnecessary for flat patch interiors; use center samples.
    job._run([ffmpeg, "-nostdin", "-v", "error", "-y", "-i", "gpu-check.mp4",
              "-vf", "scale=50:20:flags=neighbor,format=yuv420p10le", "-frames:v", "1", "-f", "rawvideo",
              "gpu-check.yuv"], cwd=scratch)
    raw = np.fromfile(scratch / "gpu-check.yuv", dtype="<u2")
    if len(raw) != 1500:
        raise ProfileUnavailable("无法检查本机 GPU 的 8K 输出")
    read = np.stack((raw[:1000].reshape(20, 50)[10, 5::10],
                     raw[1000:1250].reshape(10, 25)[5, 2::5], raw[1250:].reshape(10, 25)[5, 2::5]), axis=1)
    expected = np.array([[64, 512, 512], [871, 512, 512], [325, 427, 661], [759, 348, 452], [198, 730, 528]])
    error = int(np.max(np.abs(read.astype(int) - expected)))
    if error > 7:
        raise ProfileUnavailable(f"本机 GPU 色卡偏差 {error}，未通过高动态范围校验")
    return error


@contextmanager
def _progress(job, path, count):
    done = threading.Event()
    def monitor():
        offset = 0
        while not done.wait(1):
            try:
                with path.open(encoding="ascii") as fp:
                    fp.seek(offset)
                    for line in fp:
                        if line.startswith("frame="):
                            job.progress(min(68, 5 + 63 * int(line[6:]) / count))
                    offset = fp.tell()
            except (OSError, ValueError):
                pass
    thread = threading.Thread(target=monitor, daemon=True)
    thread.start()
    try:
        yield
    finally:
        done.set()
        thread.join()


def render(job, ffmpeg, tools, output):
    """Write a validated HLG base to output. Cancellation and output I/O failures propagate."""
    from pipeline import find_tool, PipelineCancelled, PipelineError
    if not eligible(job.info, job.cfg.get("picture_plan")) or job.rate != 48:
        raise ProfileUnavailable("原片不符合 1080p24 动画处理规格")
    if job.cfg.get("color_mode") != "dv84" or job.cfg.get("hdr_remaster", "auto") != "auto" or float(job.cfg.get("hdr_peak_nits", 600)) != 600:
        raise ProfileUnavailable("当前任务使用其他色彩设置")
    models = _models()
    job._boundary()
    if shutil.disk_usage(job.job_dir).free < 128 * 1024**2:
        raise PipelineError("工作目录空间不足，至少需要 128 MB 以验证并准备画面模型")
    output = Path(output).resolve()
    with tempfile.TemporaryDirectory(prefix="anime-profile-", dir=job.job_dir) as folder:
        scratch = Path(folder)
        ffprobe = find_tool("ffprobe")
        try:
            count = _check_timeline(job, ffprobe, scratch)
            hdr = _make_shader(job, ffmpeg, scratch, models)
            color_error = _check_gpu(job, ffmpeg, scratch)
        except PipelineCancelled:
            raise
        except PipelineError as exc:
            if any(term in str(exc).lower() for term in ("no space", "disk full", "permission denied", "error writing")):
                raise
            raise ProfileUnavailable("本机无法使用 Vulkan、8K NVENC 或参考色彩转换") from exc
        inputs = ["-i", job.cfg["video"], "-map", f"0:{job.info['stream']['index']}"]
        temp_output = scratch / "encoded.mp4"
        try:
            with _progress(job, scratch / "progress.txt", count):
                job._run(_encode(ffmpeg, inputs, _graph(count), count, temp_output, progress=True), cwd=scratch)
        except PipelineCancelled:
            raise
        except PipelineError as exc:
            if any(token in str(exc).lower() for token in ("vk_error_device_lost", "nv_enc_err_device", "out of device memory")):
                raise ProfileUnavailable("本机显卡在制作过程中不可用") from exc
            raise
        import json
        result = json.loads(job._run([ffprobe, "-v", "error", "-select_streams", "v:0", "-show_entries",
            "stream=nb_frames,width,height,color_range,color_space,color_transfer,color_primaries,pix_fmt,r_frame_rate,has_b_frames",
            "-of", "json", temp_output], cwd=scratch))["streams"][0]
        if ((int(result.get("nb_frames", 0)), result.get("width"), result.get("height"), result.get("r_frame_rate"),
             result.get("color_range"), result.get("color_space"), result.get("color_transfer"), result.get("color_primaries"),
             result.get("pix_fmt"), result.get("has_b_frames")) !=
                (count, 7680, 4320, "48/1", "tv", "bt2020nc", "arib-std-b67", "bt2020", "yuv420p10le", 0)):
            raise PipelineError("8K 动画成片的帧数、画幅、编码或色彩未通过核验")
        job._boundary()
        os.replace(temp_output, output)
    job.manifest["hdr_remaster"] = hdr
    return {"applied": True, "profile": PROFILE, "model": "Anime4K CNN x2 M + x2 S", "model_scale": 4,
            "source_size": [1920, 1080], "model_output_size": [7680, 4320], "output_size": [7680, 4320],
            "model_stages": [[3840, 2160], [7680, 4320]], "encoded_frames": count, "inferred_frames": count,
            "model_sha256": dict(WEIGHTS), "gpu_color_bar_max_error_10bit": color_error,
            "detail": "Anime4K 两次神经超分至 8K，24→48 帧运动补间，600 尼特 HLG 色彩校验通过"}
