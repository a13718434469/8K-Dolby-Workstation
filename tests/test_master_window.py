"""Exercise the local master option through the actual Qt drop handler."""
import importlib.util
import json
import os
from pathlib import Path
import tempfile
import time
import unittest
from unittest.mock import patch


@unittest.skipUnless(importlib.util.find_spec("PyQt5"), "requires PyQt5")
class MasterWindowTests(unittest.TestCase):
    def test_paired_desktop_drops_to_local_master_and_displays_verified_audio(self):
        from PyQt5.QtCore import QMimeData, QPointF, Qt, QUrl
        from PyQt5.QtGui import QDropEvent
        from PyQt5.QtWidgets import QApplication
        import consumer_app as ui

        with patch.dict(os.environ, QT_QPA_PLATFORM="offscreen"):
            app = QApplication.instance() or QApplication([])
        info = dict(width=640, height=360, fps_fraction="24", pix_fmt="yuv420p", bit_depth=8,
                    stream={"r_frame_rate": "24", "field_order": "progressive"})
        report = {"media": {"width": 7680, "height": 4320, "fps": 120, "dv_profile": 8,
                            "dv_compatibility": 4, "audio_codec": "eac3", "atmos": "confirmed"}}
        with (tempfile.TemporaryDirectory() as folder,
              patch.object(ui, "active_profile", return_value={"host": "test-worker"}) as paired,
              patch.object(ui, "inspect_media", return_value=info), patch.object(ui, "find_tool"),
              patch.object(ui, "Pipeline") as pipeline):
            source = Path(folder) / "original.mp4"
            source.touch()
            output = Path(folder) / "original_8K120_双杜比母版.mp4"
            Path(str(output) + ".quality.json").write_text(json.dumps(report), encoding="utf8")
            # A previous report must keep its name, even if the MP4 was moved.
            next_file = output.with_stem(output.stem + "_2")
            def save_result():
                Path(str(next_file) + ".quality.json").write_text(json.dumps(report), encoding="utf8")
                next_file.touch()
                return next_file
            pipeline.return_value.run.side_effect = save_result
            window = ui.SubmissionWindow(folder)
            self.assertFalse(window.mode.currentData())
            window.mode.setCurrentIndex(window.mode.findData(True))
            self.assertIn("本机", window.detail.text())
            paired.reset_mock()
            mime = QMimeData()
            mime.setUrls([QUrl.fromLocalFile(str(source))])
            event = QDropEvent(QPointF(20, 20), Qt.CopyAction, mime, Qt.LeftButton, Qt.NoModifier)
            window.dropEvent(event)
            self.assertTrue(event.isAccepted())
            self.assertTrue(window.worker.wait(5000))
            until = time.monotonic() + 3
            while window.worker and time.monotonic() < until:
                app.processEvents()
            paired.assert_not_called()
            cfg = pipeline.call_args.args[0]
            self.assertEqual((cfg["target_fps"], cfg["require_atmos"], cfg["bili_one_click"]), ("120", True, False))
            self.assertEqual(Path(cfg["workspace"]).parent, Path(folder))
            self.assertEqual(window.exported, next_file)
            self.assertIn("120 fps", window.detail.text())
            self.assertIn("E-AC-3 JOC", window.detail.text())
            window.close()
