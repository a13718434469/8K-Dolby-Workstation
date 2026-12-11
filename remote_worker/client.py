"""OpenSSH client for the opt-in remote workstation. No network connection on import."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import tempfile
import threading
import time
import uuid
from contextlib import suppress

HOST = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,127}\Z")
JOB = re.compile(r"[0-9a-f]{32}\Z")
OPTIONS = ["-oBatchMode=yes", "-oStrictHostKeyChecking=yes", "-oForwardAgent=no",
           "-oClearAllForwardings=yes", "-oConnectTimeout=12", "-oServerAliveInterval=15",
           "-oServerAliveCountMax=3"]
REMOTE_ROOT = "BiliDolby/app"


class RemoteError(RuntimeError):
    pass


class TransferCancelled(RemoteError):
    pass


def config_dir():
    base = os.environ.get("LOCALAPPDATA" if os.name == "nt" else "XDG_CONFIG_HOME")
    return (Path(base) if base else Path.home() / ".config") / "BiliVideoStudio" / "remote"


def _save(path, data):
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    tmp = path.with_name(path.name + "." + uuid.uuid4().hex + ".tmp")
    try:
        tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
        os.replace(tmp, path)
    finally:
        tmp.unlink(missing_ok=True)


def _profile(value):
    if not isinstance(value, dict) or not HOST.fullmatch(value.get("host") or ""):
        raise ValueError("请输入 OpenSSH 配置中的主机别名")
    root = value.get("root", REMOTE_ROOT)
    if not isinstance(root, str) or not all(HOST.fullmatch(part) for part in root.split("/")):
        raise ValueError("安装目录应为相对 SSH 主目录的路径，使用英文字母、数字、横线或下划线")
    layout = value.get("layout", "windows-portable")
    if layout not in ("windows-portable", "linux-source"):
        raise ValueError("未知的远端工作站安装类型")
    return dict(host=value["host"], root=root, layout=layout)


def active_profile():
    path = config_dir() / "active-profile.json"
    if not path.is_file():
        return None
    return _profile(json.loads(path.read_text(encoding="utf-8")))


def save_profile(profile):
    """Explicit opt-in. Only remember a verified compatible workstation."""
    profile = _profile(profile)
    response = check(profile)
    _save(config_dir() / "active-profile.json", profile)
    return response


def clear_profile():
    (config_dir() / "active-profile.json").unlink(missing_ok=True)


def _cancelled(event):
    if event is not None and event.is_set():
        raise TransferCancelled("传输已取消")


def _notify(callback, detail, **fields):
    if callback:
        callback(dict(detail=detail, **fields))


def _run(args, data=None, event=None, tick=None, timeout=None):
    _cancelled(event)
    flags = subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0
    with subprocess.Popen(args, stdin=subprocess.PIPE if data is not None else subprocess.DEVNULL,
                          stdout=subprocess.PIPE, stderr=subprocess.PIPE, creationflags=flags) as proc:
        began = time.monotonic()
        try:
            while True:
                try:
                    out, err = proc.communicate(data, timeout=1)
                    break
                except subprocess.TimeoutExpired:
                    data = None
                    _cancelled(event)
                    if timeout and time.monotonic() - began > timeout:
                        raise RemoteError("远端工作站未在时限内响应")
                    if tick:
                        tick()
        finally:
            if proc.poll() is None:
                proc.kill()
                proc.communicate()
        if proc.returncode:
            raise RemoteError(err.decode("utf-8", "replace").strip()[-1500:] or "SSH / SFTP 连接失败")
        return out


def _rpc(profile, *args):
    p = _profile(profile)
    if any(not re.fullmatch("[A-Za-z0-9_-]+", arg) for arg in args):
        raise ValueError("无效的远端参数")
    root = p["root"]
    if p["layout"] == "windows-portable":
        prefix = (root + "/").replace("/", "\\")
        command = [".\\" + prefix + "runtime\\python.exe", "-X", "utf8",
                   ".\\" + prefix + "app\\remote_worker\\worker.py"]
    else:
        command = ["./" + root + "/.venv/bin/python", "-X", "utf8", "./" + root + "/remote_worker/worker.py"]
    raw = _run(["ssh", *OPTIONS, "-T", p["host"], " ".join([*command, *args])], timeout=75)
    try:
        return json.loads(raw.decode("utf-8"))
    except (UnicodeError, ValueError) as exc:
        raise RemoteError("远端工作站返回了无法读取的结果") from exc


def check(profile):
    response = _rpc(profile, "check")
    if response.get("protocol") != 1 or response.get("ready") is not True:
        raise RemoteError("远端工作站版本不兼容或核心工具未就绪")
    return response


def _job(job_id):
    if not isinstance(job_id, str) or not JOB.fullmatch(job_id):
        raise ValueError("任务编号需为 32 个十六进制字符")
    return job_id


def _digest(path, event=None):
    h = hashlib.sha256()
    with Path(path).open("rb") as f:
        for block in iter(lambda: f.read(1024 * 1024), b""):
            _cancelled(event)
            h.update(block)
    return h.hexdigest()


def _path_arg(path):
    path = str(path).replace("\\", "/") if os.name == "nt" else str(path)
    if any(ord(c) < 32 or ord(c) == 127 for c in path):
        raise ValueError("文件路径含控制字符")
    # Paths are arguments to the OpenSSH SFTP batch language, not shell input.
    # Even quoted SFTP local paths expand glob characters. Escape them as literals.
    return '"' + "".join("\\" + c if c in '\\"*?[]' else c for c in path) + '"'


def _sftp(p, lines, event=None, tick=None):
    payload = ("\n".join(lines) + "\n").encode("utf-8")
    _run(["sftp", *OPTIONS, "-b", "-", p["host"]], payload, event, tick)


def _receipt(p, job_id, **values):
    path = config_dir() / "jobs" / (_job(job_id) + ".json")
    result = json.loads(path.read_text(encoding="utf-8")) if path.is_file() else {}
    result.update(profile=p, job_id=job_id, **values)
    _save(path, result)


def remembered_jobs():
    files = sorted((config_dir() / "jobs").glob("*.json"), key=lambda x: x.stat().st_mtime, reverse=True)
    return [json.loads(f.read_text(encoding="utf-8")) for f in files]


def submit(profile, video, audio=None, on_update=None, cancel_event=None):
    p = _profile(profile)
    files = {"source.media": Path(video).resolve(strict=True)}
    if audio:
        files["audio.media"] = Path(audio).resolve(strict=True)
    if not all(path.is_file() for path in files.values()):
        raise ValueError("请选择视频或音频文件")
    _notify(on_update, "校验本机素材")
    digests = [_digest(path, cancel_event) for path in files.values()]
    _cancelled(cancel_event)
    job_id = uuid.uuid4().hex
    _rpc(p, "prepare", job_id)
    _receipt(p, job_id, source_name=files["source.media"].name, hashes=digests)
    dest = p["root"] + "/jobs/" + job_id + "/"
    try:
        _notify(on_update, "正在向已配对的远端工作站传输素材", job_id=job_id)
        lines = []
        for name, path in files.items():
            lines.extend(["put " + _path_arg(path) + " " + dest + name + ".upload",
                          "rename " + dest + name + ".upload " + dest + name])
        _sftp(p, lines, cancel_event)
        _cancelled(cancel_event)
        _rpc(p, "start", job_id, *digests)
    except TransferCancelled:
        with suppress(OSError, RemoteError):
            cancel(p, job_id)
        raise
    return job_id


def status(profile, job_id):
    return _rpc(profile, "status", _job(job_id))


def cancel(profile, job_id):
    return _rpc(profile, "cancel", _job(job_id))


def restart(profile, job_id):
    job_id = _job(job_id)
    r = json.loads((config_dir() / "jobs" / (job_id + ".json")).read_text(encoding="utf-8"))
    if _profile(profile) != r["profile"]:
        raise RemoteError("此任务属于另一台工作站")
    return _rpc(profile, "start", job_id, *r["hashes"])


def _publish(temp, final, digest):
    if final.exists():
        if _digest(final) == digest:
            return
        raise FileExistsError("输出位置已有其他文件：" + str(final))
    # Both temp and final live on the same volume. Never replace a pre-existing file.
    if os.name == "nt":
        os.rename(temp, final)
    else:
        os.link(temp, final)


def fetch(profile, job_id, output, on_update=None, cancel_event=None):
    p = _profile(profile)
    job_id = _job(job_id)
    info = status(p, job_id)
    if info.get("state") != "succeeded":
        raise RemoteError(info.get("detail") or "远端成片尚未准备好")
    output = Path(output).resolve()
    if output.suffix.lower() != ".mp4":
        raise ValueError("请选择 .mp4 输出路径")
    output.parent.mkdir(parents=True, exist_ok=True)
    report = Path(str(output) + ".quality.json")
    for target, key in [(output, "video_sha256"), (report, "report_sha256")]:
        if target.exists() and _digest(target, cancel_event) != info[key]:
            raise FileExistsError("已有不同文件：" + str(target))
    with tempfile.TemporaryDirectory(prefix="bili-fetch-", dir=output.parent) as tmp:
        video, docs = Path(tmp)/"output.mp4", Path(tmp)/"report.json"
        dest = p["root"] + "/jobs/" + job_id + "/"
        required = [(name, local, final, info[key]) for name, local, final, key in [
            ("output.mp4", video, output, "video_sha256"),
            ("output.mp4.quality.json", docs, report, "report_sha256")] if not final.exists()]
        if required:
            def tick():
                count = video.stat().st_size if video.exists() else 0
                _notify(on_update, "取回远端成片", job_id=job_id, bytes=count, total=info["bytes"])
            tick()
            _sftp(p, ["get " + dest + name + " " + _path_arg(local)
                      for name,local,_,_ in required], cancel_event, tick)
            for _, local, _, expected in required:
                if _digest(local, cancel_event) != expected:
                    raise RemoteError("取回文件的 SHA-256 与工作站记录不同")
            for _, local, final, expected in reversed(required):
                _publish(local, final, expected)
    _receipt(p, job_id, output=str(output))
    return output


def main():
    parser = argparse.ArgumentParser(description="配对或使用自己的远端 B 站投稿工作站")
    actions = parser.add_subparsers(dest="action", required=True)
    pair = actions.add_parser("configure")
    pair.add_argument("host")
    pair.add_argument("--root", default=REMOTE_ROOT)
    pair.add_argument("--layout", choices=["windows-portable", "linux-source"], default="windows-portable")
    for action in ["clear", "check", "jobs"]:
        actions.add_parser(action)
    launch = actions.add_parser("submit")
    launch.add_argument("video")
    launch.add_argument("--audio")
    for action in ["status", "restart", "cancel", "fetch"]:
        parser_action = actions.add_parser(action)
        parser_action.add_argument("job")
        if action == "fetch":
            parser_action.add_argument("output")
    args = parser.parse_args()
    if args.action == "configure":
        result = save_profile(dict(host=args.host, root=args.root, layout=args.layout))
    elif args.action == "clear":
        clear_profile()
        result = {"enabled": False}
    elif args.action == "jobs":
        result = remembered_jobs()
    else:
        profile = active_profile()
        if not profile:
            parser.error("尚未配对工作站，请先用 configure 配置自己的 SSH 别名")
        if args.action == "check":
            result = check(profile)
        elif args.action == "submit":
            result = {"job_id": submit(profile, args.video, args.audio)}
        elif args.action == "fetch":
            result = str(fetch(profile, args.job, args.output))
        else:
            result = {"status": status, "cancel": cancel, "restart": restart}[args.action](profile, args.job)
    print(json.dumps(result, ensure_ascii=False))


if __name__ == "__main__":
    main()
