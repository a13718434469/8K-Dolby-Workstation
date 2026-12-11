"""Time the actual portable CLI and sample dedicated GPU memory and work files."""
import argparse
import csv
import hashlib
import json
import os
from pathlib import Path
import platform
import shutil
import subprocess
import sys
import time


def cpu_name():
    if sys.platform == "win32":
        import winreg
        with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, r"HARDWARE\DESCRIPTION\System\CentralProcessor\0") as key:
            return winreg.QueryValueEx(key, "ProcessorNameString")[0].strip()
    return platform.processor() or platform.machine()


def scratch_bytes(work):
    size = 0
    for base, _, names in os.walk(work):
        for name in names:
            try:
                size += (Path(base) / name).stat().st_size
            except FileNotFoundError:
                pass
    return size


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("portable", type=Path, help="unpacked Windows portable folder")
    parser.add_argument("source", type=Path)
    parser.add_argument("folder", type=Path, help="new run directory, containing logs, output and scratch")
    args = parser.parse_args()
    portable, source, folder = (path.resolve() for path in (args.portable, args.source, args.folder))
    if not (portable / "app" / "cli.py").is_file() or not source.is_file():
        parser.error("The portable CLI and source clip must both exist.")
    folder.mkdir(parents=True, exist_ok=True)
    if any(folder.iterdir()):
        parser.error("Choose an empty run directory to preserve existing results.")
    work = folder / "scratch"
    work.mkdir(exist_ok=False)
    output = folder / "motion-lab-8k120.mp4"
    smi = shutil.which("nvidia-smi")
    sampler = None
    metrics = {"platform": platform.platform(), "cpu": cpu_name(),
               "source_sha256": hashlib.sha256(source.read_bytes()).hexdigest(),
               "gpu": None, "dedicated_memory_total_mib": None, "driver": None,
               "gpu_memory_idle_mib": None, "gpu_memory_sampled_peak_mib": None,
               "gpu_sampler_period_seconds": 0.5, "scratch_sampler_period_seconds": 0.5}
    cmd = [str(portable / "runtime" / "python.exe"), "-B", "-X", "utf8",
           str(portable / "app" / "cli.py"), "--master-8k120", "--audio-mode", "copy",
           "-i", str(source), "-o", str(output), "--workspace", str(work)]
    flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    gpu_log = folder / "gpu.csv"
    if smi:
        result = subprocess.check_output([smi, "-i", "0", "--format=csv,noheader,nounits",
            "--query-gpu=name,driver_version,memory.total,memory.used"], text=True)
        gpu, driver, total, used = next(csv.reader([result.strip()], skipinitialspace=True))
        metrics.update(gpu=gpu, driver=driver, dedicated_memory_total_mib=int(total), gpu_memory_idle_mib=int(used))
        sampler = subprocess.Popen([smi, "-i", "0", "--format=csv,noheader,nounits", "--query-gpu=memory.used",
                                    "-lms", "500", "-f", str(gpu_log)], creationflags=flags)
    try:
        peak = 0
        start = time.perf_counter()
        with (folder / "export.log").open("wb") as log:
            process = subprocess.Popen(cmd, cwd=portable / "app", stdout=log, stderr=subprocess.STDOUT)
            while process.poll() is None:
                peak = max(peak, scratch_bytes(work))
                try:
                    process.wait(timeout=0.5)
                except subprocess.TimeoutExpired:
                    pass
        metrics.update(elapsed_seconds=round(time.perf_counter() - start, 3),
                       scratch_logical_sampled_peak_bytes=peak, exit_code=process.returncode)
    finally:
        if sampler is not None:
            sampler.terminate()
            sampler.wait()
    if gpu_log.exists():
        values = [int(v) for v in gpu_log.read_text().splitlines() if v.strip().isdigit()]
        if values:
            metrics["gpu_memory_sampled_peak_mib"] = max(values)
            metrics["gpu_samples"] = len(values)
    if not process.returncode:
        report = json.loads(Path(str(output) + ".quality.json").read_text(encoding="utf-8"))
        m = report["media"]
        metrics["verified_output"] = {k: m.get(k) for k in ("width", "height", "fps", "total_frames",
                                                           "dv_profile", "dv_compatibility", "audio_codec")}
        metrics["sr_model"] = report["export"].get("video_super_resolution", {}).get("model")
        metrics["output_size_bytes"] = output.stat().st_size
    evidence = folder / "benchmark.json"
    evidence.write_text(json.dumps(metrics, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    print(evidence)
    if process.returncode:
        raise SystemExit(process.returncode)


if __name__ == "__main__":
    main()
