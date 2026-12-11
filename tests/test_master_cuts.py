"""Inspect decoded frames on both paths that feed the 8K master encoder."""
from fractions import Fraction
from math import ceil
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest

from consumer_picture import make_master_job, prepare_cut_guard
from pipeline import Pipeline
from quality import inspect_media
from video_sr import source_filter


@unittest.skipUnless(shutil.which("ffmpeg") and shutil.which("ffprobe"), "requires FFmpeg")
class MasterCutTests(unittest.TestCase):
    def render_test_frames(self, source_rate, white_frames):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source = root / "edit.nut"
            graph = f"color=c=black:s=96x64:r={source_rate},drawbox=c=white:t=fill:enable='{white_frames}'"
            subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", graph,
                            "-frames:v", "12", "-c:v", "ffv1", str(source)], check=True, timeout=30)
            info = inspect_media(source)
            cfg = make_master_job(info, str(source))
            plan = cfg["picture_plan"]
            rate = Fraction(cfg["target_fps"])
            job = Pipeline(cfg)
            job.info, job.rate, job.job_dir = info, rate, root
            # Use a small native canvas to check the production color/filter chain.
            job.cfg.update(width=96, height=64, color_mode="sdr", source_transfer_override="auto")
            plan.update(resize="native", active_size=[96, 64])
            # NUT's container duration is the timestamp of the last packet. This
            # lossless test pattern has exactly twelve full input frame intervals.
            info["duration"] = float(12 / source_rate)
            def hashes(filters):
                rows = subprocess.check_output(["ffmpeg", "-v", "error", "-i", str(source),
                                                "-vf", filters, "-f", "framemd5", "-"],
                                               text=True, cwd=root, timeout=30)
                return [line.rsplit(",", 1)[1].strip() for line in rows.splitlines() if not line.startswith("#")]
            old = hashes(source_filter(info, plan, rate))
            report = prepare_cut_guard(job, "ffmpeg")
            self.assertGreater(report["detected_cuts"], 0)
            job.manifest["cut_protection"] = report
            pre_sr = hashes(source_filter(info, plan, rate, lock_cuts=True))
            native = hashes(job._native_filters())
            return old, pre_sr, native, rate

    @staticmethod
    def transitions(frames):
        return [n for n in range(1, len(frames)) if frames[n] != frames[n - 1]]

    def test_cut_occurs_on_frame_30_in_both_routes(self):
        old, pre_sr, native, _ = self.render_test_frames(Fraction(24), "gte(n,6)")
        self.assertEqual(self.transitions(old), [28])
        for frames in (pre_sr, native):
            self.assertEqual(len(frames), 60)
            self.assertEqual(self.transitions(frames), [30])
            self.assertEqual(len(set(frames)), 2)

    def test_fractional_rates_flash_and_first_last_cuts(self):
        for src in (Fraction(24000, 1001), Fraction(25)):
            with self.subTest(source_rate=src):
                _, pre_sr, native, rate = self.render_test_frames(src, "eq(n,1)+between(n,6,10)")
                cut_ticks = [ceil(n * rate / src) for n in (1, 2, 6, 11)]
                for frames in (pre_sr, native):
                    self.assertEqual(len(frames), round(12 * rate / src))
                    self.assertEqual(self.transitions(frames), cut_ticks)
                    self.assertEqual(len(set(frames)), 2)
