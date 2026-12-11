"""Pick a picture route for the desktop and CLI Bilibili export."""
from fractions import Fraction
from math import ceil
from pathlib import Path

from quality import assess_bilibili


def supports_8k_dolby_level(stream, width, height, rate):
    """Check the declared DV level's decoded width and pixels/second limits."""
    # Dolby Vision Profiles and Levels, Table 1 (level IDs 1 through 13).
    limits = ((1280, 22118400), (1280, 27648000), (1920, 49766400),
              (2560, 62208000), (3840, 124416000), (3840, 199065600),
              (3840, 248832000), (3840, 398131200), (3840, 497664000),
              (3840, 995328000), (7680, 995328000), (7680, 1990656000),
              (7680, 3981312000))
    record = next((d for d in stream.get("side_data_list", [])
                   if d.get("side_data_type") == "DOVI configuration record"), {})
    level = record.get("dv_level")
    if not isinstance(level, int) or not 1 <= level <= len(limits):
        return False
    max_width, max_pixel_rate = limits[level - 1]
    return 0 < width <= max_width and height > 0 and 0 < width * height * rate <= max_pixel_rate


def _delivery_size(source):
    """Return the oriented 8K canvas and the aspect-preserving active picture."""
    width = int(source.get("display_width") or source["width"])
    height = int(source.get("display_height") or source["height"])
    if min(width, height) <= 0:
        raise ValueError("无法读取源画面尺寸")
    try:
        sar = Fraction(str(source.get("stream", {}).get("sample_aspect_ratio") or "1:1").replace(":", "/"))
        if sar <= 0:
            sar = Fraction(1)
    except (ValueError, ZeroDivisionError):
        sar = Fraction(1)
    if source.get("rotation") in (90, 270):
        sar = 1 / sar
    display_w, display_h = width * sar, Fraction(height)
    factor = min(7680 / max(display_w, display_h), 4320 / min(display_w, display_h))
    active = tuple(max(2, 2 * round(side * factor / 2)) for side in (display_w, display_h))
    canvas = (7680, 4320) if display_w >= display_h else (4320, 7680)
    return canvas, active


def plan_picture(source, *, master_8k120=False):
    rate = Fraction(str(source["fps_fraction"]))
    if rate <= 0:
        raise ValueError("源视频缺少有效帧率，请选择可正常播放的原视频")
    width = int(source.get("display_width") or source["width"])
    height = int(source.get("display_height") or source["height"])
    (w, h), active = _delivery_size(source)
    padded = active != (w, h)
    resized = (w, h) != (width, height) or padded
    upscale = resized and active[0] * active[1] > width * height
    stream = source.get("stream", {})
    transfer = source.get("color_transfer", "unknown")
    wide = source.get("color_primaries") == "bt2020" or source.get("color_space") in ("bt2020nc", "bt2020c")
    hdr = transfer in ("arib-std-b67", "smpte2084") or bool(source.get("dv_profile")) or wide
    interlaced = stream.get("field_order") in ("tt", "bb", "tb", "bt")
    # Some VFR containers expose an averaged rate very different from the nominal time grid.
    try:
        nominal = Fraction(stream.get("r_frame_rate") or rate)
    except (ValueError, ZeroDivisionError):
        nominal = rate
    stable = float(abs(nominal - rate) / rate) < 0.002
    pix_fmt = source.get("pix_fmt", "")
    motion_input = source.get("bit_depth") == 8 and pix_fmt in (
        "yuv420p", "yuv422p", "yuv444p", "yuvj420p", "yuvj422p", "yuvj444p", "nv12", "nv21")
    if master_8k120:
        ntsc = rate.denominator == 1001 or (stable and nominal.denominator == 1001)
        target = Fraction(120000, 1001) if ntsc else Fraction(120)
        preserve_cadence = rate == target and stable and (source["width"], source["height"]) == (w, h)
    else:
        target = rate / ceil(rate / 60) if rate > 60 else rate
        preserve_cadence = rate <= 60
    suitable = (not interlaced and not resized and preserve_cadence
                and supports_8k_dolby_level(stream, source["width"], source["height"], rate)
                and assess_bilibili(source)["status"] != "fail")
    route = "preserve" if suitable else "transcode"
    method = "keep"
    detail = "沿用源帧率，在 10-bit 画面上制作杜比视界"
    error = None
    if source.get("dv_profile") == 5:
        error = "此杜比视界原片采用 Profile 5 专用色彩。请提供同一视频的 HLG、HDR10 或 SDR 版本后重新拖入。"
    elif wide and transfer in (None, "", "unknown", "unspecified", "reserved"):
        error = "原视频使用广色域，但缺少区分 HLG 和 HDR10 的色彩信息。请提供保留 HDR 信息的原始视频。"
    elif suitable:
        method = "preserve"
        detail = "原片已有合规的杜比视界 8.4，保留原画面、动态元数据与帧率"
    elif master_8k120:
        if interlaced or not stable or rate > target:
            error = "8K120 母版需要帧率稳定、逐行扫描且不高于目标帧率的素材"
        elif rate != target:
            if hdr or not motion_input or width < 64 or height < 48:
                error = "8K120 运动补帧需要至少 64×48 的 8-bit SDR YUV 素材；高精度 HDR / SDR 可使用原生 120 或 120000/1001 fps 素材"
            else:
                method = "motion_interpolation"
                detail = f"按原时间轴运动补帧至 {target} fps，启用切镜检测"
    elif interlaced:
        target = rate * 2 if rate <= 30 else target
        method = "deinterlace_fields" if rate <= 30 else "deinterlace"
        detail = "按原场序去隔行，恢复运动画面的时间顺序"
    elif rate > 60:
        method = "decimate"
        detail = "按原帧率的整数分频选帧，保留运动节奏"
    elif not stable:
        detail = "源视频帧间隔不规则，按原平均节奏制作"
    elif hdr or (source.get("bit_depth") or 0) > 8:
        detail = "沿用原帧率，保留高精度画面后制作杜比视界"
    elif 20 <= rate <= 30 and motion_input and width >= 64 and height >= 48:
        target = rate * 2
        method = "motion_interpolation"
        detail = "按运动轨迹生成中间帧，切镜时保持剪辑边界"
    if resized:
        detail += f"；源画面 {width}×{height}，等比{'放大' if upscale else '缩放'}至 {active[0]}×{active[1]}"
        if padded:
            detail += f"，居中补黑边至 {w}×{h}"
        if source.get("dv_profile"):
            detail += "，按新画面重新生成杜比元数据"
    neural = (upscale and motion_input and not hdr and min(width, height) >= 32
              and max(width, height) <= 1920 and min(width, height) <= 1080)
    sr = ("尝试使用 Real-ESRGAN 通用模型做 4 倍画面超分，再适配成片尺寸" if neural else
          "沿用高精度缩放，保留源信号精度" if resized else "保留原画面尺寸")
    plan = {"method": method, "source_fps": str(rate), "output_fps": str(target),
            "source_size": [width, height], "output_size": [w, h],
            "active_size": list(active),
            "resize": "upscale" if upscale else "fit" if resized else "native",
            "sr_method": "realesrgan_x4plus" if neural else "native",
            "sr_detail": sr, "detail": error or (detail + "；" + sr)}
    if error:
        plan["error"] = error
    if neural and method == "motion_interpolation" and not error and not master_8k120:
        from anime_render import eligible
        if eligible(source, plan):
            # A clock such as 1/16000 can represent 24 fps using alternating
            # packet lengths. Its average rate may be slightly above 24.
            target = Fraction(48)
            plan.update(sr_method="anime4k_vulkan", output_fps="48",
                        sr_detail="自动检测显卡，使用两级 Anime4K 模型放大画面")
            plan["detail"] = detail + "；" + plan["sr_detail"]
    cfg = {"route": route, "delivery": "general" if master_8k120 else "bilibili",
           "color_mode": "dv84", "rpu_mode": "auto",
           "hdr_remaster": "auto", "width": w, "height": h, "target_fps": str(target),
           "picture_plan": plan, "ai": False, "interp": False}
    if target != rate and route != "preserve":
        cfg["fps_override"] = str(target)
    return cfg


def _picture_job(source_info, video, output, audio, workspace, *, master_8k120, copy_audio=False):
    cfg = plan_picture(source_info, master_8k120=master_8k120)
    if cfg["picture_plan"].get("error"):
        raise ValueError(cfg["picture_plan"]["error"])
    if not output:
        source = Path(video).resolve()
        suffix = "8K120_双杜比母版" if master_8k120 else "B站投稿"
        if copy_audio:
            suffix = "8K120_原声母版"
        output = source.with_name(f"{source.stem}_{suffix}.mp4")
        number = 2
        while output.exists():
            output = source.with_name(f"{source.stem}_{suffix}_{number}.mp4")
            number += 1
    cfg.update(video=str(video), output=str(output), audio=str(audio or ""),
               bili_one_click=not master_8k120, audio_mode="atmos_auto" if master_8k120 else "hires",
               ai_denoise=False, music_sr=False, require_atmos=master_8k120, preset="fast", crf=18)
    if master_8k120:
        cfg["master_8k120"] = True
    if copy_audio:
        cfg.update(master_copy_audio=True, audio_mode="copy", require_atmos=False)
    if workspace:
        cfg["workspace"] = str(workspace)
    return cfg


def make_job(source_info, video, output=None, audio="", workspace=None):
    return _picture_job(source_info, video, output, audio, workspace, master_8k120=False)


def make_master_job(source, video, output=None, audio="", workspace=None, *, copy_audio=False):
    """Build an 8K120 Dolby Vision master with strict Atmos or explicit source-audio copy."""
    return _picture_job(source, video, output, audio, workspace, master_8k120=True, copy_audio=copy_audio)


def _cut_expression(intervals):
    """A logarithmic number of comparisons per output frame, even for long edits."""
    def branch(lo, hi):
        if hi - lo == 1:
            first, stop = intervals[lo]
            return f"between(n,{first},{stop - 1})"
        mid = (lo + hi) // 2
        return f"if(lt(n,{intervals[mid][0]}),{branch(lo, mid)},{branch(mid, hi)})"
    return branch(0, len(intervals))


def prepare_cut_guard(job, ffmpeg):
    """Map detected cuts to output ticks using the decoded source timestamps."""
    stream = job.info["stream"]
    time_base = Fraction(stream["time_base"])
    metadata = job.job_dir / "master-cut-scores.txt"
    gate = job.job_dir / "master-cut-gate.expr"
    intervals = []
    previous_tick = current_tick = None
    detected = 0
    # scdet uses the same luma difference metric as minterpolate's fdiff.
    # Keep the original time base (including e.g. 1/90000), not printed seconds.
    filters = (f"setpts=PTS-STARTPTS,settb=expr={time_base},scdet=threshold=10,"
               f"metadata=mode=print:file={metadata.name}")
    try:
        job._run([ffmpeg, "-nostdin", "-v", "error", "-xerror", "-i", Path(job.cfg["video"]).resolve(),
                  "-map", f"0:{stream['index']}", "-an", "-sn", "-dn", "-vf", filters,
                  "-fps_mode", "passthrough", "-f", "null", "-"], cwd=job.job_dir)
        with metadata.open(encoding="utf-8", errors="replace") as rows:
            for line in rows:
                if line.startswith("frame:"):
                    job._boundary()
                    pts = int(line.split()[1].split(":", 1)[1])
                    previous_tick, current_tick = current_tick, ceil(pts * time_base * job.rate)
                # scdet.time is present only on a detected cut. Also protect a
                # large luma jump (40% of full scale): in a one-frame flash the
                # incoming and outgoing differences can be equal, giving the
                # return a near-zero fdiff score despite the abrupt change.
                elif line.startswith("lavfi.scd.time=") or (
                        line.startswith("lavfi.scd.mafd=") and float(line.partition("=")[2]) >= 40):
                    if (previous_tick is None or previous_tick >= current_tick
                            or (intervals and intervals[-1][1] == current_tick)):
                        continue
                    detected += 1
                    if intervals and intervals[-1][1] == previous_tick:
                        intervals[-1] = (intervals[-1][0], current_tick)
                    else:
                        intervals.append((previous_tick, current_tick))
    finally:
        metadata.unlink(missing_ok=True)
    if intervals:
        gate.write_text(_cut_expression(intervals), encoding="ascii")
    return {"detected_cuts": detected, "held_output_frames": sum(b - a for a, b in intervals)}


def cadence_filter(plan, rate, duration, *, lock_cuts=False):
    """Generate the target cadence before color conversion and UHD upscaling."""
    method = plan.get("method")
    if method == "motion_interpolation":
        # minterpolate needs neighboring frames. Supply its lookahead at EOF
        # and trim to the source timeline rather than losing the final frames.
        count = max(1, round(Fraction(str(duration)) * rate))
        motion = f"minterpolate=fps={rate}:mi_mode=mci:mc_mode=obmc:me=epzs:search_param=16:scd=fdiff"
        if lock_cuts:
            # The first output tick at or after the new source PTS owns the cut.
            # fps round=up holds the old frame until that tick. The gate belongs
            # to this job, so arbitrarily many cuts fit without growing argv.
            motion = (f"split[interpolate][hold];[interpolate]{motion}[motion];"
                      f"[hold]fps={rate}:round=up[original];[motion][original]"
                      "blend=all_expr=B:/enable=master-cut-gate.expr")
        return f"tpad=stop_mode=clone:stop=3,{motion},trim=end_frame={count},"
    if method in ("deinterlace", "deinterlace_fields"):
        mode = "send_field" if method == "deinterlace_fields" else "send_frame"
        return f"bwdif=mode={mode}:parity=auto:deint=all,fps={rate},"
    return f"fps={rate},"
