"""Remote-side command entry point. The workstation's one-click CLI owns every export."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
from contextlib import contextmanager, redirect_stderr, redirect_stdout
import time
import threading
import uuid

APP = Path(__file__).resolve().parents[1]
PORTABLE = (APP.parent / "runtime" / "python.exe").is_file() and APP.name == "app"
JOBS = (APP.parent if PORTABLE else APP) / "jobs"
PROTOCOL = 1
JOB_ID = re.compile(r"[0-9a-f]{32}\Z")


def emit(data):
    print(json.dumps(data, ensure_ascii=True), flush=True)


def atomic(path, data):
    temp = path.with_name(path.name + "." + uuid.uuid4().hex + ".tmp")
    try:
        temp.write_text(json.dumps(data, ensure_ascii=True), encoding="utf-8")
        os.replace(temp, path)
    finally:
        temp.unlink(missing_ok=True)


def sha256(path):
    with path.open("rb") as src:
        h = hashlib.sha256()
        for block in iter(lambda: src.read(2**20), b""):
            h.update(block)
        return h.hexdigest()


def ensure_jobs():
    JOBS.mkdir(mode=0o700, parents=True, exist_ok=True)
    try:
        with (JOBS / ".gitignore").open("x", encoding="ascii") as f:
            f.write("*\n")
    except FileExistsError:
        pass


def check():
    # Use the deployed app paths before any tools inherited from the SSH login environment.
    sys.path.insert(0, str(APP))
    import numpy
    from pipeline import find_tool
    for tool in ("ffmpeg", "ffprobe", "dovi_tool"):
        subprocess.run([find_tool(tool), "--version" if tool == "dovi_tool" else "-version"],
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=15, check=True)
    ensure_jobs()
    return {"protocol": PROTOCOL, "ready": True, "platform": sys.platform, "free_bytes": shutil.disk_usage(JOBS).free}


@contextmanager
def file_lock(path, wait, stop=None):
    """OS locks release on worker exit or reboot, on Windows and POSIX alike."""
    with path.open("a+b") as f:
        if f.tell() == 0:
            f.write(b"0")
            f.flush()
        if os.name == "nt":
            import msvcrt
            def lock():
                f.seek(0)
                msvcrt.locking(f.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl
            def lock():
                fcntl.flock(f.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        while True:
            try:
                lock()
                break
            except (BlockingIOError, PermissionError, OSError) as exc:
                if exc.errno not in (11, 13, 36):
                    raise
                if not wait or (stop is not None and stop.exists()):
                    yield False
                    return
                time.sleep(1)
        yield True


def folder(job):
    if not JOB_ID.fullmatch(job):
        raise ValueError("Invalid job id")
    return JOBS / job


def state(jobdir):
    return json.loads((jobdir / "status.json").read_text(encoding="utf-8"))


def update(jobdir, state_name, detail="", progress=0.0, **extra):
    atomic(jobdir / "status.json", dict(state=state_name, progress=progress, detail=detail, **extra))


def verify_output(jobdir):
    video = jobdir / "output.mp4"
    report = jobdir / "output.mp4.quality.json"
    payload = json.loads(report.read_text(encoding="utf-8"))
    if not video.is_file() or video.stat().st_size == 0 or payload.get("status") not in ("pass", "warning"):
        raise ValueError("The workstation did not return a verified output")
    return {"video_sha256": sha256(video), "report_sha256": sha256(report), "bytes": video.stat().st_size}


def work(jobdir):
    sys.path.insert(0, str(APP))
    os.environ["PATH"] = str(APP / "tools") + os.pathsep + os.environ.get("PATH", "")
    from pipeline import PipelineCancelled
    stop = jobdir / "cancel.request"
    with file_lock(jobdir / "job.lock", False) as acquired:
        if not acquired or state(jobdir)["state"] == "succeeded":
            return
        try:
            with file_lock(JOBS / "render.lock", True, stop) as can_render:
                if not can_render or stop.exists():
                    raise PipelineCancelled("任务已取消")
                update(jobdir, "running", "校验输入文件")
                receipt = json.loads((jobdir / "request.json").read_text(encoding="utf-8"))
                for name, digest in receipt.items():
                    if sha256(jobdir / name) != digest:
                        raise ValueError("Uploaded data checksum mismatch: " + name)
                output = jobdir / "output.mp4"
                quality = jobdir / "output.mp4.quality.json"
                if not (output.is_file() and quality.is_file()):
                    render(jobdir, "audio.media" in receipt)
                update(jobdir, "running", "核验成片", 99.9)
                update(jobdir, "succeeded", "成片可取回", 100, **verify_output(jobdir))
        except PipelineCancelled:
            update(jobdir, "cancelled", "任务已取消")
        except Exception as exc:
            update(jobdir, "failed", str(exc))
            raise


def render(jobdir, audio):
    from consumer_picture import make_job
    from pipeline import Pipeline, load_checkpoint
    from quality import inspect_media
    workspace = jobdir / "workspace"
    source = str(jobdir / "source.media")
    checkpoint = load_checkpoint(workspace / "checkpoint.json")
    cfg = dict(checkpoint["cfg"], resume=True) if checkpoint else make_job(
        inspect_media(source), source, str(jobdir / "output.mp4"),
        str(jobdir / "audio.media") if audio else "", str(workspace))
    detail, last = "工作站正在处理", 0.0
    def stage(name, *_):
        nonlocal detail
        detail = str(name)
    def progress(value):
        nonlocal last
        if time.monotonic() - last >= 2:
            update(jobdir, "running", detail, min(float(value), 99.9))
            last = time.monotonic()
    with (jobdir / "export.log").open("a", encoding="utf-8", buffering=1) as log:
        runner = Pipeline(cfg, log=lambda line: print(line, file=log), progress=progress, stage=stage)
        done = threading.Event()
        def watch():
            while not done.wait(0.5):
                if (jobdir / "cancel.request").exists():
                    runner.cancel()
                    return
        thread = threading.Thread(target=watch, daemon=True)
        thread.start()
        try:
            runner.run()
        finally:
            done.set()
            thread.join()


def start(jobdir, video, audio):
    if not re.fullmatch("[0-9a-f]{64}", video) or (audio and not re.fullmatch("[0-9a-f]{64}", audio)):
        raise ValueError("Invalid SHA-256")
    request = {"source.media": video}
    if audio:
        request["audio.media"] = audio
    with file_lock(jobdir / "launch.lock", True):
        request_path = jobdir / "request.json"
        if request_path.is_file() and request != json.loads(request_path.read_text(encoding="utf-8")):
            raise ValueError("Job id already belongs to another input")
        if any(not (jobdir / name).is_file() for name in request):
            raise FileNotFoundError("Upload is incomplete")
        if state(jobdir)["state"] in ("succeeded", "cancelled") or (jobdir / "cancel.request").exists():
            return
        atomic(request_path, request)
        with file_lock(jobdir / "job.lock", False) as available:
            if not available:
                return
            update(jobdir, "queued", "等待远端工作站")
        args = [sys.executable, "-X", "utf8", str(Path(__file__).resolve()), "_work", jobdir.name]
        popen = dict(stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, cwd=APP)
        if os.name == "nt":
            # A plain detached child can still belong to the Windows OpenSSH session's
            # kill-on-close job. WMI creates a current-user process outside that session.
            cmd = ("$ErrorActionPreference='Stop';"
                   "$opt=New-CimInstance -ClassName Win32_ProcessStartup -ClientOnly "
                   "-Property @{ShowWindow=[uint16]0};"
                   "$r=Invoke-CimMethod -ClassName Win32_Process -MethodName Create "
                   "-Arguments @{CommandLine=$env:BILI_WORKER_CMD;CurrentDirectory=$env:BILI_WORKER_CWD;"
                   "ProcessStartupInformation=$opt};exit [int]$r.ReturnValue")
            pwsh = Path(os.environ["SystemRoot"]) / "System32/WindowsPowerShell/v1.0/powershell.exe"
            launcher = subprocess.run([str(pwsh), "-NoProfile", "-NonInteractive", "-Command", cmd],
                                      env={**os.environ, "BILI_WORKER_CMD": subprocess.list2cmdline(args),
                                           "BILI_WORKER_CWD": str(APP)},
                                      stdin=subprocess.DEVNULL, capture_output=True, timeout=30,
                                      creationflags=subprocess.CREATE_NO_WINDOW)
            if not launcher.returncode:
                return
            flags = subprocess.DETACHED_PROCESS | subprocess.CREATE_NEW_PROCESS_GROUP
            try:
                subprocess.Popen(args, creationflags=flags | subprocess.CREATE_BREAKAWAY_FROM_JOB, **popen)
                return
            except OSError as exc:
                update(jobdir, "failed", "工作机未允许在 SSH 断开后继续运行后台任务")
                raise RuntimeError("无法在此 SSH 会话之外启动工作进程，请检查当前用户 WMI 进程创建权限") from exc
        else:
            subprocess.Popen(args, start_new_session=True, **popen)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("verb", choices=["check", "prepare", "start", "status", "cancel", "_work"])
    parser.add_argument("job", nargs="?")
    parser.add_argument("video_hash", nargs="?")
    parser.add_argument("audio_hash", nargs="?")
    args = parser.parse_args()
    if args.verb == "check":
        emit(check())
        return
    jobdir = folder(args.job or "")
    if args.verb == "prepare":
        ensure_jobs()
        jobdir.mkdir(mode=0o700, exist_ok=False)
        update(jobdir, "uploading", "正在接收素材")
    elif args.verb == "start":
        start(jobdir, args.video_hash or "", args.audio_hash)
    elif args.verb == "cancel":
        if state(jobdir)["state"] not in ("failed", "succeeded", "cancelled"):
            (jobdir / "cancel.request").touch()
            with file_lock(jobdir / "job.lock", False) as available:
                if available:
                    update(jobdir, "cancelled", "任务已取消")
    elif args.verb == "_work":
        with (jobdir / "worker.log").open("a", encoding="utf-8", buffering=1) as stream:
            with redirect_stdout(stream), redirect_stderr(stream):
                try:
                    work(jobdir)
                except Exception as exc:
                    print(str(exc), file=stream)
                    if state(jobdir)["state"] not in ("succeeded", "cancelled", "failed"):
                        update(jobdir, "failed", str(exc))
                    raise
        return
    emit(state(jobdir))


if __name__ == "__main__":
    try:
        main()
    except Exception as error:
        print(str(error), file=sys.stderr)
        raise SystemExit(1)
