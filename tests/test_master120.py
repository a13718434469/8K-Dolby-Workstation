from contextlib import redirect_stderr, redirect_stdout
from fractions import Fraction
import io
import json
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest
from unittest.mock import patch

from cli import main
from consumer_audio import master_audio_plan
from consumer_picture import cadence_filter, make_job, make_master_job


def source(rate="24", **fields):
    info = {"width": 1920, "height": 1080, "bit_depth": 8, "pix_fmt": "yuv420p",
            "color_transfer": "bt709", "fps_fraction": rate, "fps": float(Fraction(rate)),
            "stream": {"r_frame_rate": rate, "field_order": "progressive"}}
    return dict(info, **fields)


class Master120Tests(unittest.TestCase):
    def test_master_and_submission_have_independent_time_grids(self):
        for rate, target in (("24", "120"), ("25", "120"), ("30", "120"), ("50", "120"),
                             ("60", "120"), ("24000/1001", "120000/1001"), ("60000/1001", "120000/1001")):
            with self.subTest(rate=rate):
                job = make_master_job(source(rate), "film.mp4")
                self.assertEqual(job["fps_override"], target)
                self.assertEqual(job["picture_plan"]["method"], "motion_interpolation")
                self.assertEqual(job["picture_plan"]["sr_method"], "realesrgan_x4plus")
                self.assertEqual((job["width"], job["height"]), (7680, 4320))
                self.assertEqual((job["delivery"], job["color_mode"], job["audio_mode"]),
                                 ("general", "dv84", "atmos_auto"))
                self.assertTrue(job["require_atmos"])
        self.assertEqual(make_job(source("120"), "film.mp4")["target_fps"], "60")
        rounded = source("2997/100", stream={"r_frame_rate": "30000/1001"})
        self.assertEqual(make_master_job(rounded, "film.mp4")["target_fps"], "120000/1001")

    def test_native_high_precision_keeps_frames(self):
        for rate in ("120", "120000/1001"):
            job = make_master_job(source(rate, bit_depth=10, pix_fmt="p010le", color_transfer="smpte2084"),
                                  "film.mp4")
            self.assertEqual(job["picture_plan"]["method"], "keep")
            self.assertEqual(job["picture_plan"]["sr_method"], "native")
            self.assertEqual(job["target_fps"], rate)
            self.assertNotIn("fps_override", job)

    def test_eligible_native_p84_level13_preserves_bitstream(self):
        stream = {"side_data_list": [{"side_data_type": "DOVI configuration record", "dv_level": 13}]}
        info = source("120", width=7680, height=4320, color_space="bt2020nc", color_primaries="bt2020",
                      color_transfer="arib-std-b67", bit_depth=10, pix_fmt="yuv420p10le", codec_name="hevc",
                      dv_profile=8, dv_compatibility=4, dv_rpu_present=True, dv_bl_present=True,
                      dv_el_present=False, container="mp4", stream=stream)
        self.assertEqual(make_master_job(info, "film.mp4")["route"], "preserve")
        stream["side_data_list"][0]["dv_level"] = 12
        self.assertEqual(make_master_job(info, "film.mp4")["route"], "transcode")

    def test_rejects_cadences_and_formats_that_cannot_be_interpolated(self):
        for info in (source("144"), source(stream={"r_frame_rate": "60"}), source(stream={"field_order": "bb"}),
                     source(color_transfer="smpte2084"), source(bit_depth=10, pix_fmt="yuv420p10le")):
            with self.subTest(info=info), self.assertRaisesRegex(ValueError, "8K120"):
                make_master_job(info, "film.mp4")

    def test_cli_preview_does_not_render_or_create_output(self):
        with tempfile.TemporaryDirectory() as temp, patch("quality.inspect_media", return_value=source()), \
             patch("cli.Pipeline") as runner, redirect_stdout(io.StringIO()) as out:
            output = Path(temp) / "master.mp4"
            result = main(["--master-8k120", "--plan", "-i", "film.mp4", "-o", str(output)])
            self.assertEqual(result, 0)
            self.assertFalse(output.exists())
            runner.assert_not_called()
            report = json.loads(out.getvalue())
            self.assertEqual(report["picture"]["output_fps"], "120")
            self.assertEqual(report["audio"]["required"], "E-AC-3 JOC / Dolby Atmos")
            self.assertEqual(report["audio"]["action"], "missing_audio")

    def test_audio_preview_uses_selected_file_and_all_audio_streams(self):
        streams = [{"codec_type": "audio", "codec_name": "aac"},
                   {"codec_type": "audio", "codec_name": "eac3", "profile": "Dolby Digital Plus + Dolby Atmos"}]
        with patch("quality.inspect_media", return_value=source()), \
             patch("quality.inspect_audio", return_value={"audio_streams": streams}) as probe, \
             patch("cli.Pipeline") as runner, redirect_stdout(io.StringIO()) as out:
            self.assertEqual(main(["--master-8k120", "--plan", "-i", "film.mp4", "--audio", "sound.mkv"]), 0)
            probe.assert_called_once_with("sound.mkv")
            runner.assert_not_called()
            audio = json.loads(out.getvalue())["audio"]
            self.assertEqual((audio["action"], audio["source"], audio["source_audio_ordinal"]),
                             ("copy_joc", "external", 1))

    def test_audio_preview_distinguishes_unconfirmed_stream_and_mediainfo_proof(self):
        info = {"audio_streams": [{"codec_name": "eac3", "tags": {"title": "Atmos"}}],
                "atmos": "unknown", "audio_codec": "eac3"}
        audio = master_audio_plan(info, False, "dee")
        self.assertEqual((audio["action"], audio["encoder"], audio["atmos_evidence"]),
                         ("encode_atmos", "dee", "unknown"))
        audio = master_audio_plan(dict(info, atmos="confirmed"), False, "dee")
        self.assertEqual((audio["action"], audio["source_audio_ordinal"]), ("copy_joc", 0))

    def test_cli_master_rejects_conflicting_export_settings(self):
        for flags in (["--bili-one-click"], ["--fps", "60"], ["--audio-mode", "aac"]):
            with self.subTest(flags=flags), redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
                main(["--master-8k120", "-i", "film.mp4", *flags])

    def test_original_soundtrack_master_has_distinct_name_and_preview(self):
        info = source(audio_streams=[{"codec_name": "aac"}])
        job = make_master_job(info, "film.mp4", copy_audio=True)
        self.assertIn("原声母版", str(job["output"]))
        self.assertEqual((job["audio_mode"], job["require_atmos"]), ("copy", False))
        with patch("quality.inspect_media", return_value=info), redirect_stdout(io.StringIO()) as out:
            self.assertEqual(main(["--master-8k120", "-i", "film.mp4", "--audio-mode", "copy", "--plan"]), 0)
            self.assertEqual(json.loads(out.getvalue())["audio"]["action"], "copy")

    @unittest.skipUnless(shutil.which("ffmpeg"), "requires FFmpeg")
    def test_five_times_motion_preserves_source_anchors(self):
        def frame_hashes(filters):
            result = subprocess.check_output([
                "ffmpeg", "-v", "error", "-f", "lavfi", "-i", "testsrc2=size=160x96:rate=24",
                "-vf", filters, "-f", "framemd5", "-"], timeout=30, text=True)
            return [line.rsplit(",", 1)[1].strip() for line in result.splitlines() if not line.startswith("#")]

        job = make_master_job(source(), "film.mp4")
        original = frame_hashes("trim=end_frame=12")
        motion = cadence_filter(job["picture_plan"], Fraction(job["target_fps"]), Fraction(1, 2))
        output = frame_hashes("trim=end_frame=12," + motion.rstrip(","))
        self.assertEqual(len(output), 60)
        self.assertEqual(output[::5], original)
        self.assertTrue(set(output) - set(original))
