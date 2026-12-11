"""Open a single Bilibili offline video without extracting unrelated ZIP members."""
from contextlib import contextmanager
from pathlib import Path, PurePosixPath
import re
import shutil
import subprocess
import tempfile
import zipfile

from pipeline import find_tool, PipelineCancelled


def _tracks(archive):
    groups = {}
    for entry in archive.infolist():
        path = PurePosixPath(entry.filename)
        if len(path.parts) < 3 or path.name not in ("video.m4s", "audio.m4s"):
            continue
        if not path.parent.name.isdecimal():
            continue
        parent = path.parent.parent
        if not re.fullmatch(r"(?:c_)?\d+", parent.name):
            continue
        variants = groups.setdefault(parent, {})
        pair = variants.setdefault(int(path.parent.name), {})
        if path.name in pair:
            raise ValueError("离线包含有重复音视频分段，请重新导出这一集。")
        pair[path.name] = entry
    if len(groups) != 1:
        raise ValueError("请拖入一集 B站离线 ZIP，或直接拖入要处理的视频文件。")
    variants = next(iter(groups.values()))
    available = [quality for quality, pair in variants.items() if "video.m4s" in pair]
    if not available:
        raise ValueError("这个离线包缺少 video.m4s，请重新导出。")
    return variants[max(available)]


@contextmanager
def prepared_inputs(paths, cancel_event, notify):
    if not any(Path(path).suffix.lower() == ".zip" for path in paths):
        yield paths
        return
    if len(paths) > 2 or sum(Path(path).suffix.lower() == ".zip" for path in paths) != 1:
        raise ValueError("每次请拖入一个离线 ZIP，可以同时添加一条独立音轨。")
    with tempfile.TemporaryDirectory(prefix="bili-offline-") as temp:
        folder = Path(temp)
        prepared = []
        for path in map(Path, paths):
            if path.suffix.lower() != ".zip":
                prepared.append(str(path))
                continue
            notify("正在读取离线视频和原声")
            try:
                with zipfile.ZipFile(path) as archive:
                    tracks = _tracks(archive)
                    size = sum(entry.file_size for entry in tracks.values())
                    if shutil.disk_usage(folder).free < 2 * size + 32 * 1024**2:
                        raise ValueError("临时空间不足以展开这部离线视频。")
                    for name, entry in tracks.items():
                        with archive.open(entry) as source, (folder / name).open("xb") as dest:
                            while chunk := source.read(1024 * 1024):
                                if cancel_event.is_set():
                                    raise PipelineCancelled("已取消")
                                dest.write(chunk)
            except (zipfile.BadZipFile, NotImplementedError) as exc:
                raise ValueError("这个离线 ZIP 无法读取，请重新导出。") from exc
            output = folder / (path.stem + ".mp4")
            cmd = [find_tool("ffmpeg"), "-nostdin", "-v", "error", "-n", "-i", folder / "video.m4s"]
            if "audio.m4s" in tracks:
                cmd += ["-i", folder / "audio.m4s", "-map", "0:v:0", "-map", "1:a:0"]
            else:
                cmd += ["-map", "0:v:0"]
            proc = subprocess.Popen(cmd + ["-c", "copy", output], stderr=subprocess.PIPE,
                                    creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
            try:
                while True:
                    try:
                        error = proc.communicate(timeout=.3)[1]
                        break
                    except subprocess.TimeoutExpired:
                        if cancel_event.is_set():
                            raise PipelineCancelled("已取消")
                if proc.returncode:
                    raise ValueError("离线包中的音视频分段无法合并：" + error.decode("utf8","replace")[-300:])
            finally:
                if proc.poll() is None:
                    proc.kill()
                    proc.communicate()
            prepared.append(str(output))
        yield prepared
