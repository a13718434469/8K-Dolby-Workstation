"""Optional high-memory smoke: DOLBY_RUN_8K_SMOKE=1 enables real 8K encoding."""
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from pipeline import Pipeline


@unittest.skipUnless(os.environ.get("DOLBY_RUN_8K_SMOKE") == "1", "set DOLBY_RUN_8K_SMOKE=1 for the 8K smoke")
class EightKSmokeTests(unittest.TestCase):
    def test_single_frame_120fps_hdr10_batch_has_valid_timestamps(self):
        ffmpeg, ffprobe = shutil.which("ffmpeg"), shutil.which("ffprobe")
        if not ffmpeg or not ffprobe:
            self.skipTest("FFmpeg required")
        with tempfile.TemporaryDirectory(prefix="dolby-8k-") as temp:
            root = Path(temp)
            source = root / "input.mp4"
            subprocess.run([ffmpeg, "-v", "error", "-f", "lavfi", "-i", "testsrc2=size=64x48:rate=120",
                            "-frames:v", "1", "-c:v", "libx264", str(source)], check=True, capture_output=True)
            output = Pipeline({"video": str(source), "output": str(root / "8k.mp4"),
                               "workspace": str(root / "work"), "width": 7680, "height": 4320,
                               "ai": False, "interp": False, "color_mode": "hdr10",
                               "batch_size": 1, "preset": "ultrafast"}).run()
            result = subprocess.run([ffprobe, "-v", "error", "-count_frames", "-show_streams", "-of", "json", str(output)],
                                    check=True, capture_output=True, text=True)
            video = json.loads(result.stdout)["streams"][0]
            self.assertEqual((video["width"], video["height"]), (7680, 4320))
            self.assertEqual(video["avg_frame_rate"], "120/1")
            self.assertEqual(video["nb_read_frames"], "1")
            self.assertEqual(video["pix_fmt"], "yuv420p10le")
            self.assertEqual(video["color_transfer"], "smpte2084")

    @unittest.skipUnless(os.environ.get("DOLBY_ATMOS_FIXTURE"), "supply a local preencoded JOC audio fixture")
    def test_master_cli_24_to_120_with_second_track_atmos(self):
        """Exercise the shipping CLI, final RPU and mux with a real, local JOC stream."""
        from pipeline import find_tool
        ffmpeg = find_tool("ffmpeg")
        with tempfile.TemporaryDirectory(prefix="master120-smoke-") as temp:
            root = Path(temp)
            source, output = root / "clip.mp4", root / "master.mp4"
            subprocess.run([
                ffmpeg, "-nostdin", "-v", "error", "-f", "lavfi", "-i", "testsrc2=size=160x90:rate=24:duration=0.5",
                "-f", "lavfi", "-i", "sine=frequency=440:duration=0.5", "-i", os.environ["DOLBY_ATMOS_FIXTURE"],
                "-map", "0:v", "-map", "1:a", "-map", "2:a:0", "-c:v", "libx264", "-pix_fmt", "yuv420p",
                "-color_primaries", "bt709", "-color_trc", "bt709", "-colorspace", "bt709", "-color_range", "tv",
                "-c:a:0", "aac", "-c:a:1", "copy", "-t", "0.5", str(source),
            ], check=True)
            subprocess.run([
                sys.executable, str(Path(__file__).resolve().parents[1] / "cli.py"), "--master-8k120",
                "-i", str(source), "-o", str(output), "--workspace", str(root / "work"), "--preset", "ultrafast",
            ], check=True)
            report = json.loads(Path(str(output) + ".quality.json").read_text(encoding="utf-8"))
            media, export = report["media"], report["export"]
            self.assertEqual((media["width"], media["height"], media["fps_fraction"], media["total_frames"]),
                             (7680, 4320, "120", 60))
            self.assertEqual((media["dv_profile"], media["dv_compatibility"]), (8, 4))
            record = next(s for s in media["stream"]["side_data_list"] if s.get("side_data_type") == "DOVI configuration record")
            self.assertEqual(record["dv_level"], 13)
            self.assertTrue(export["decode_verified"])
            self.assertTrue(export["rpu_final_validation"]["verified"])
            self.assertEqual(export["rpu_final_validation"]["frame_count"], 60)
            self.assertEqual((media["audio_codec"], media["atmos"]), ("eac3", "confirmed"))
            self.assertEqual(export["atmos_audio"]["source_audio_ordinal"], 1)
            self.assertTrue(export["atmos_audio"]["payload_preserved"])
