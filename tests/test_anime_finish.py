from pathlib import Path
import shutil
import subprocess
import tempfile
from types import SimpleNamespace
import unittest

from anime_finish import (_filter_file_option, _highlight_indices, _selected_frames,
                          audio_packet_digest, complete_aac_applicable)


class ShotMeasurementTests(unittest.TestCase):
    def test_selects_a_full_resolution_highlight_frame_in_each_shot(self):
        rows = [{"max_pq": peak, "avg_pq": mean}
                for peak, mean in [(0.4, 0.1), (0.9, 0.2), (0.9, 0.3),
                                   (0.5, 0.2), (0.5, 0.2), (0.5, 0.2), (0.5, 0.2)]]
        self.assertEqual(_highlight_indices(rows, [0, 3]), [2, 4])

    @unittest.skipUnless(shutil.which("ffmpeg"), "requires FFmpeg")
    def test_large_sparse_selection_decodes_only_the_requested_frames_in_order(self):
        # Avoid a linear-depth FFmpeg expression or the Windows command length limit.
        indices = list(range(2, 581, 7))
        graph = "select='" + _selected_frames(indices) + "'"
        with tempfile.TemporaryDirectory() as folder:
            script = Path(folder) / "timestamps.filter"
            script.write_text(graph, encoding="ascii")
            result = subprocess.check_output(["ffmpeg", "-nostdin", "-v", "error", "-f", "lavfi", "-i",
                "color=s=16x16:r=24:d=25", _filter_file_option("ffmpeg"), str(script), "-fps_mode", "passthrough",
                "-f", "framecrc", "-"]).decode("ascii")
        pts = [int(row.split(",")[2]) for row in result.splitlines() if row and not row.startswith("#")]
        self.assertEqual(pts, indices)


@unittest.skipUnless(shutil.which("ffmpeg") and shutil.which("ffprobe"), "requires FFmpeg")
class OriginalAacTests(unittest.TestCase):
    def test_trimmed_payload_cannot_pass_the_original_tail_verification(self):
        with tempfile.TemporaryDirectory() as folder:
            original = Path(folder) / "full.m4a"
            trimmed = Path(folder) / "shortened.m4a"
            subprocess.run(["ffmpeg", "-nostdin", "-v", "error", "-f", "lavfi", "-i",
                "sine=440:sample_rate=48000:duration=1.074", "-c:a", "aac", "-movie_timescale", "48000",
                str(original)], check=True)
            subprocess.run(["ffmpeg", "-nostdin", "-v", "error", "-i", str(original), "-t", "1", "-c", "copy",
                "-movie_timescale", "48000", str(trimmed)], check=True)
            src = audio_packet_digest("ffprobe", original, 0, None)
            dst = audio_packet_digest("ffprobe", trimmed, 0, None)
            self.assertGreater(src["packets"], dst["packets"])
            self.assertNotEqual(src["packet_timeline_sha256"], dst["packet_timeline_sha256"])
            job = SimpleNamespace(cfg={"video": str(original)}, audio_source=original, audio_offset=0,
                audio_stream={"codec_name": "aac", "time_base": "1/48000", "sample_rate": "48000",
                              "duration": "1.074"},
                info={"format": {"format_name": "mov,mp4,m4a"}, "stream": {"start_time": "0"}})
            self.assertTrue(complete_aac_applicable(job, 1.0))
            job.cfg["audio"] = str(trimmed)
            self.assertFalse(complete_aac_applicable(job, 1.0))
