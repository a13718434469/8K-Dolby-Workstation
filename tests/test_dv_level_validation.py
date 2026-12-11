import unittest
from fractions import Fraction
from unittest.mock import patch

from consumer_picture import supports_8k_dolby_level
from pipeline import Pipeline, PipelineError


def video(rate, level):
    record = {"side_data_type": "DOVI configuration record", "dv_level": level,
              "dv_profile": 8, "dv_bl_signal_compatibility_id": 4,
              "rpu_present_flag": 1, "bl_present_flag": 1, "el_present_flag": 0}
    return {"width": 7680, "height": 4320, "avg_frame_rate": str(rate),
            "codec_type": "video", "codec_name": "hevc", "pix_fmt": "yuv420p10le",
            "color_transfer": "arib-std-b67", "color_primaries": "bt2020",
            "color_space": "bt2020nc", "nb_read_frames": "4", "side_data_list": [record]}


class DolbyLevelTests(unittest.TestCase):
    def test_8k_pixel_rate_boundaries(self):
        for rate, level, ok in ((30, 11, True), (48, 11, False), (60, 12, True),
                                (Fraction(60001, 1000), 12, False),
                                (Fraction(120000, 1001), 12, False),
                                (Fraction(120000, 1001), 13, True), (120, 13, True),
                                (121, 13, False), (120, 14, False), (120, None, False)):
            with self.subTest(rate=rate, level=level):
                self.assertEqual(supports_8k_dolby_level(video(rate, level), 7680, 4320, rate), ok)

    def test_correct_width_and_level_are_required_at_lower_resolutions(self):
        self.assertFalse(supports_8k_dolby_level(video(24, 3), 3840, 480, 24))
        self.assertTrue(supports_8k_dolby_level(video(60, 9), 3840, 2160, 60))
        self.assertFalse(supports_8k_dolby_level({}, 1920, 1080, 24))

    def test_final_file_checks_level_on_manual_and_master_routes(self):
        for master in (False, True):
            job = Pipeline({"width": 7680, "height": 4320, "color_mode": "dv84",
                            "master_8k120": master, "bili_one_click": False})
            job.rate = Fraction(120)
            stream = video(120, 12)
            probe = {"stream": stream, "audio_streams": [], "format": {}}
            with self.subTest(master=master), patch.object(job, "_inspect", return_value=probe):
                with self.assertRaisesRegex(PipelineError, "解码级别"):
                    job._validate_video("render.mp4", count=4, final=True)
                stream["side_data_list"][0]["dv_level"] = 13
                self.assertEqual(job._validate_video("render.mp4", count=4, final=True)["streams"][0], stream)
                if master:
                    stream["side_data_list"][0]["rpu_present_flag"] = 0
                    with self.assertRaisesRegex(PipelineError, "8K120"):
                        job._validate_video("render.mp4", count=4, final=True)
