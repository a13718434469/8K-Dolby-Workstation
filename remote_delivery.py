"""Desktop handoff, reconnect and download for a paired one-click workstation."""
import hashlib
import json
from pathlib import Path
import time
import uuid

from pipeline import PipelineCancelled
from remote_worker import client


def _receipt(profile, original_paths, output):
    inputs = []
    for value in original_paths:
        path = Path(value).resolve()
        stat = path.stat()
        inputs.append([str(path), stat.st_size, stat.st_mtime_ns])
    identity = json.dumps([profile, inputs, str(output.resolve())], sort_keys=True).encode()
    return client.config_dir() / "desktop" / (hashlib.sha256(identity).hexdigest() + ".json")


def export(profile, video, audio, original_paths, output, cancel, detached, stage, progress):
    record = _receipt(profile, original_paths, output)
    def update(message):
        title = message.get("detail", "远端正在处理")
        if message.get("total"):
            title += f"　{message.get('bytes', 0) / (1024**2):.0f} / {message['total'] / (1024**2):.0f} MB"
        stage(title)
    if record.exists():
        job = json.loads(record.read_text(encoding="utf8"))["job_id"]
        stage("正在恢复远端任务")
    else:
        job = client.submit(profile, video, audio or None, on_update=update, cancel_event=cancel)
        record.parent.mkdir(parents=True, exist_ok=True)
        temp = record.with_suffix("." + uuid.uuid4().hex + ".tmp")
        try:
            temp.write_text(json.dumps({"job_id": job}), encoding="utf8")
            temp.replace(record)
        finally:
            temp.unlink(missing_ok=True)
    lost_at = None
    while True:
        if detached.is_set():
            raise PipelineCancelled("已离开远端任务，再次拖入同一素材即可继续取回。")
        if cancel.is_set():
            client.cancel(profile, job)
            record.unlink(missing_ok=True)
            raise PipelineCancelled("已请求远端取消制作")
        try:
            info = client.status(profile, job)
            state = info["state"]
            stage("远端　" + (info.get("detail") or "正在处理"))
            progress(min(97, int(.97 * float(info.get("progress") or 0))))
            if state == "succeeded":
                result = client.fetch(profile, job, output, on_update=update, cancel_event=cancel)
                record.unlink(missing_ok=True)
                progress(100)
                return Path(result)
            if state in {"failed", "cancelled"}:
                record.unlink(missing_ok=True)
                raise RuntimeError(info.get("detail") or "远端制作已停止")
            lost_at = None
        except client.TransferCancelled:
            raise
        except client.RemoteError as exc:
            lost_at = lost_at or time.monotonic()
            if time.monotonic() - lost_at > 150:
                raise RuntimeError("暂时联系不到远端，任务编号已保留。连接恢复后再次拖入同一素材，即可继续取回。") from exc
            stage("连接中断，正在重新联系远端")
        for _ in range(24):
            if cancel.wait(.5) or detached.is_set():
                break
