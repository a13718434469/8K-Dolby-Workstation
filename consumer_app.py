"""Desktop entry point for creating a Bilibili submission from a video."""
import argparse
from contextlib import ExitStack
import json
import os
import sys
import tempfile
import threading
import time
from pathlib import Path

from PyQt5.QtCore import Qt, QProcess, QSettings, QStandardPaths, QThread, QTimer, QUrl, pyqtSignal
from PyQt5.QtGui import QDesktopServices, QFont, QImage, QKeySequence
from PyQt5.QtWidgets import (QApplication, QBoxLayout, QFileDialog, QFrame, QHBoxLayout,
                             QLabel, QMainWindow, QProgressBar, QScrollArea, QShortcut, QSizePolicy,
                             QVBoxLayout, QWidget)

from glass_ui import GlassButton, GlassStage, OpticalTabs, action_icon
from app_identity import configure_application
from bili_archive import prepared_inputs
from consumer_picture import make_job
from pipeline import Pipeline, PipelineCancelled, find_tool
from quality import inspect_audio, inspect_media, QualityError
from remote_worker.client import active_profile


def idle_location():
    try:
        profile = active_profile()
    except (OSError, ValueError):
        return "远端配对设置无法读取。"
    return f"由已配对的工作站 {profile['host']} 制作，完成后自动取回。" if profile else "在本机制作，完成后可直接打开成片。"


def choose_inputs(paths, soundtrack=None, cancel=None):
    if not 1 <= len(paths) <= 2:
        raise ValueError("每次请拖入一个视频。若有单独音轨，可与视频一起拖入。")
    video = info = None
    audio = str(soundtrack or "")
    for path in paths:
        if not Path(path).is_file():
            raise ValueError(f"找不到文件：{Path(path).name}")
        try:
            current = inspect_media(path, ffprobe=find_tool("ffprobe"), cancel_event=cancel)
        except QualityError as original:
            if cancel and cancel.is_set():
                raise PipelineCancelled("已取消") from original
            try:
                inspect_audio(path, ffprobe=find_tool("ffprobe"), cancel_event=cancel)
            except QualityError:
                raise ValueError(f"无法读取《{Path(path).name}》，请重新选择原始媒体文件。") from original
            if audio:
                raise ValueError("已选两条独立音轨。请选择一条，再与视频一起拖入。")
            audio = str(path)
        else:
            if video:
                raise ValueError("已选两个视频。若要使用另一个视频里的声音，先点“添加独立音轨”。")
            video, info = str(path), current
    return video, audio, info


def next_output(folder, video, master=False):
    stem = Path(video).stem
    title = "8K120_双杜比母版" if master else "B站投稿"
    folder = Path(folder)
    folder.mkdir(parents=True, exist_ok=True)
    index = 1
    while True:
        suffix = "" if index == 1 else f"_{index}"
        path = folder / f"{stem}_{title}{suffix}.mp4"
        if not path.exists() and not Path(str(path) + ".quality.json").exists():
            return path
        index += 1


class ExportThread(QThread):
    stage_text = pyqtSignal(str)
    plan_text = pyqtSignal(str)
    progress_value = pyqtSignal(int)
    input_selected = pyqtSignal(str)
    audio_selected = pyqtSignal(str)
    completed = pyqtSignal(str, object)
    failed = pyqtSignal(str)

    def __init__(self, paths, audio, destination, parent=None, *, master=False):
        super().__init__(parent)
        self.paths, self.audio, self.destination = paths, audio, destination
        self.master = master
        self.cancel_event = threading.Event()
        self.detached = threading.Event()
        self.using_remote = False
        self.pipeline = None

    def cancel(self):
        self.cancel_event.set()
        if self.pipeline:
            self.pipeline.cancel()

    def run(self):
        scratch_inputs = ExitStack()
        try:
            paths = scratch_inputs.enter_context(prepared_inputs(self.paths, self.cancel_event, self.stage_text.emit))
            video, audio, info = choose_inputs(paths, self.audio, self.cancel_event)
            if self.cancel_event.is_set():
                raise PipelineCancelled("已取消")
            if not video:
                self.audio_selected.emit(audio)
                return
            self.input_selected.emit(video)
            output = next_output(self.destination, video, self.master)
            profile = None if self.master else active_profile()
            if profile:
                from remote_delivery import export
                self.using_remote = True
                self.plan_text.emit(f"使用远端工作站 {profile['host']}。成片将自动保存到所选文件夹。")
                originals = [*self.paths] + ([self.audio] if self.audio else [])
                result = export(profile, video, audio, originals, output, self.cancel_event,
                                self.detached, self.stage_text.emit, self.progress_value.emit)
                report = json.loads(Path(str(result) + ".quality.json").read_text(encoding="utf8"))
                self.completed.emit(str(result), report)
                return
            with tempfile.TemporaryDirectory(prefix="bili-export-", dir=output.parent if self.master else None) as scratch:
                if self.master:
                    from consumer_picture import make_master_job
                    cfg = make_master_job(info, video, str(output), audio=audio, workspace=scratch)
                    cfg.update(dee_path=os.getenv("DOLBY_DEE_PATH", ""), dee_profile=os.getenv("DOLBY_DEE_PROFILE", ""))
                    sound = "双杜比母版需要通过 JOC 音轨校验。"
                else:
                    cfg = make_job(info, video, str(output), audio=audio, workspace=scratch)
                    sound = self.submission_audio_plan(info, audio)
                plan = cfg["picture_plan"]
                self.plan_text.emit(plan["detail"] + "。\n" + sound)
                self.stage_text.emit(f"{Path(video).name}　·　{cfg['width']} × {cfg['height']}　·　{plan['output_fps']} fps")
                def stage(name, *_):
                    if plan.get("sr_method") == "realesrgan_x4plus" and "Real-ESRGAN" in name:
                        self.stage_text.emit("正在用 Real-ESRGAN 做 AI 画面超分并编码")
                    elif plan["method"] == "motion_interpolation" and name.startswith("1/"):
                        self.stage_text.emit(f"正在生成中间帧并编码画面　·　目标 {plan['output_fps']} fps")
                    else:
                        self.stage_text.emit(name.split(" ", 1)[-1])
                self.pipeline = Pipeline(cfg, stage=stage, progress=lambda p: self.progress_value.emit(int(p)))
                if self.cancel_event.is_set():
                    self.pipeline.cancel()
                result = Path(self.pipeline.run())
                try:
                    report = json.loads(Path(str(result) + ".quality.json").read_text(encoding="utf-8"))
                except (OSError, ValueError):
                    report = {}
                self.completed.emit(str(result), report)
        except Exception as exc:
            self.failed.emit("已取消制作，可以重新拖入视频。" if self.cancel_event.is_set() else str(exc))
        finally:
            scratch_inputs.close()

    def submission_audio_plan(self, info, audio):
        from consumer_audio import select_tracks
        external = inspect_audio(audio, ffprobe=find_tool("ffprobe"), cancel_event=self.cancel_event) if audio else None
        tracks = select_tracks(info["audio_streams"], external["audio_streams"] if external else None)
        if not tracks:
            return "视频没有声音，本次将生成静音投稿文件。"
        if any(t["plan"].get("joc") for t in tracks):
            return "检测到 Atmos，正在准备立体声和全景声两条音轨。"
        if os.getenv("DOLBY_DEE_PATH") and os.getenv("DOLBY_DEE_PROFILE"):
            return "正在准备主音轨，并尝试使用本机编码服务制作 Atmos。"
        return "本次制作主音轨。素材未含可用 Atmos，本机也未配置全景声编码服务。"


def result_lines(report, master=False):
    if not report:
        return "成片已保存。本地格式报告未能读取。"
    media = report.get("media", {})
    audio = report.get("export", {}).get("consumer_audio", {})
    picture = (f"杜比视界 8.4　·　{media.get('width', '?')} × {media.get('height', '?')}　·　"
               f"{float(media.get('fps') or 0):g} fps") if (media.get("dv_profile"), media.get("dv_compatibility")) == (8, 4) else "画面已保存"
    plan = report.get("export", {}).get("picture_plan", {})
    if plan.get("resize") == "upscale" and plan.get("source_size"):
        sw, sh = plan["source_size"]
        picture += f"（由 {sw} × {sh} 放大）"
    lines = [picture]
    enhancement = report.get("export", {}).get("video_super_resolution") or {}
    if enhancement.get("detail"):
        lines.append(enhancement["detail"])
    if master:
        confirmed = media.get("atmos") == "confirmed" and media.get("audio_codec") == "eac3"
        lines.append("杜比全景声　·　已校验 E-AC-3 JOC 音轨" if confirmed else "报告缺少 E-AC-3 JOC 音轨验证结果")
        return "\n".join(lines)
    if audio.get("atmos"):
        lines.append("杜比全景声　·　已校验 Atmos 音轨")
    else:
        lines.append("杜比全景声　·　" + (audio.get("atmos_note") or "本片没有可交付的 Atmos 音轨"))
    if audio.get("hires_delivery") or audio.get("hires"):
        origin = {"ai_bandwidth_extension": "AI 重制立体声母版", "atmos_stereo_downmix": "从 Atmos 混制的立体声母版"}.get(audio.get("master_kind"), "保留无损母版")
        lines.append(f"Hi-Res 无损规格　·　{origin}")
    else:
        lines.append("Hi-Res 无损规格　·　" + ("本片使用普通音轨" if audio.get("audio_tracks") else "无音轨"))
    return "\n".join(lines)


class ModeTabs(OpticalTabs):
    def currentData(self):
        return self.tabData(self.currentIndex())

    def findData(self, value):
        return next((i for i in range(self.count()) if self.tabData(i) == value), -1)


class PathLabel(QLabel):
    """Keep the drive and the folder or filename visible when space is limited."""
    def setText(self, text):
        self.path = None
        self.setToolTip("")
        self.setAccessibleName("")
        super().setText(text)

    def setPath(self, path):
        self.path = str(path)
        self.setToolTip(self.path)
        self.setAccessibleName(self.path)
        self.fitPath()

    def fitPath(self):
        super().setText(self.fontMetrics().elidedText(self.path, Qt.ElideMiddle, self.contentsRect().width()))

    def resizeEvent(self, event):
        super().resizeEvent(event)
        if getattr(self, "path", None) is not None:
            self.fitPath()


def info_label(name, kind=QLabel):
    label = kind()
    label.setMinimumWidth(1)
    label.setWordWrap(True)
    label.setTextFormat(Qt.PlainText)
    label.setObjectName(name)
    return label


class SubmissionWindow(QMainWindow):
    def __init__(self, destination=None):
        super().__init__()
        self.setWindowTitle("8K 杜比工作站")
        self.setAcceptDrops(True)
        self.resize(1120, 660)
        self.settings = QSettings("DolbyWorkstationCommunity", "Dolby Workstation")
        self.remember_folder = destination is None
        remembered = self.settings.value("export/folder", "", type=str) if self.remember_folder else ""
        movies = QStandardPaths.writableLocation(QStandardPaths.MoviesLocation) or Path.home() / "Videos"
        self.destination = Path(destination or (remembered if remembered and Path(remembered).is_dir()
                                                else Path(movies) / "B站投稿"))
        self.soundtrack = ""
        self.exported = None
        self.worker = None
        self.closing = False
        self.started_at = 0
        self.error_text = ""
        self.drag_heading = None
        self.preview_process = None
        self.setup_ui()
        self.refresh_path()
        self.refresh_mode()
        self.mode.currentChanged.connect(self.refresh_mode)
        self.clock = QTimer(self)
        self.clock.setInterval(1000)
        self.clock.timeout.connect(self.show_elapsed)

    def setup_ui(self):
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        scroll.setFrameShape(QFrame.NoFrame)
        self.setCentralWidget(scroll)
        canvas = QWidget()
        canvas.setObjectName("canvas")
        scroll.setWidget(canvas)
        page = QHBoxLayout(canvas)
        page.setContentsMargins(24, 22, 24, 18)
        panel = QWidget()
        panel.setMaximumWidth(1420)
        page.addStretch()
        page.addWidget(panel, 100)
        page.addStretch()
        body = QVBoxLayout(panel)
        body.setContentsMargins(0, 0, 0, 0)
        body.setSpacing(15)
        title = QHBoxLayout()
        logo = QLabel()
        logo.setPixmap(action_icon("mark", dark=True).pixmap(33, 33))
        title.addWidget(logo)
        title.addSpacing(2)
        brand = QLabel("8K 杜比工作站")
        brand.setObjectName("brand")
        title.addWidget(brand)
        title.addStretch()
        body.addLayout(title)
        self.rule(body)
        self.workspace = QBoxLayout(QBoxLayout.LeftToRight)
        self.workspace.setSpacing(24)
        body.addLayout(self.workspace)
        monitor = QWidget()
        monitor.setMinimumWidth(0)
        screen = QVBoxLayout(monitor)
        screen.setContentsMargins(0, 0, 0, 0)
        screen.setSpacing(10)
        caption = QHBoxLayout()
        caption.addWidget(self.caption("素材监视器", "section"))
        caption.addWidget(self.caption("按住放大", "key"))
        self.frame_caption = PathLabel()
        self.frame_caption.setObjectName("frameCaption")
        self.frame_caption.setAlignment(Qt.AlignRight | Qt.AlignVCenter)
        self.frame_caption.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
        self.frame_caption.setPath("示例画面 · Big Buck Bunny")
        caption.addWidget(self.frame_caption, 1)
        screen.addLayout(caption)
        self.stage = GlassStage()
        self.stage.setAccessibleName("素材拖放区")
        screen.addWidget(self.stage)
        screen.addStretch()
        self.workspace.addWidget(monitor, 7)

        self.dock_row = QBoxLayout(QBoxLayout.LeftToRight, self.stage.dock)
        self.dock_row.setContentsMargins(20, 13, 16, 13)
        self.dock_row.setSpacing(12)
        dock_text = QWidget()
        dock_text.setMinimumWidth(1)
        dock_text.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Preferred)
        copy = QVBoxLayout(dock_text)
        copy.setContentsMargins(0, 0, 0, 0)
        copy.setSpacing(2)
        self.heading = info_label("heading")
        copy.addWidget(self.heading)
        self.message = info_label("message", PathLabel)
        copy.addWidget(self.message)
        progress = QHBoxLayout()
        progress.setSpacing(8)
        self.bar = QProgressBar()
        self.bar.setFixedHeight(5)
        self.bar.setTextVisible(False)
        self.bar.setAccessibleName("导出进度")
        progress.addWidget(self.bar, 1)
        self.timing = self.caption("", "timing")
        progress.addWidget(self.timing)
        copy.addLayout(progress)
        self.dock_row.addWidget(dock_text, 1)
        self.bar.hide()
        self.timing.hide()
        self.action_strip = QWidget()
        self.action_strip.setSizePolicy(QSizePolicy.Maximum, QSizePolicy.Fixed)
        self.actions = QHBoxLayout(self.action_strip)
        self.actions.setContentsMargins(0, 0, 0, 0)
        self.actions.setSpacing(4)
        self.primary = GlassButton("选择视频", "primary")
        self.primary.setObjectName("primary")
        self.primary.clicked.connect(self.choose_video)
        self.stop = GlassButton("取消制作")
        self.stop.clicked.connect(self.stop_work)
        self.next_video = GlassButton("再做一个视频")
        self.next_video.clicked.connect(self.choose_next)
        for btn in (self.primary, self.next_video, self.stop):
            btn.pressed.connect(lambda: self.stage.press.go(1))
            btn.released.connect(lambda: self.stage.press.go(0))
            self.actions.addWidget(btn)
        self.dock_row.addWidget(self.action_strip, 0, Qt.AlignLeft | Qt.AlignVCenter)
        self.next_video.hide()
        self.stop.hide()
        self.open_shortcut = QShortcut(QKeySequence.Open, self)
        self.open_shortcut.activated.connect(self.choose_next)

        self.inspector = QWidget()
        controls = QVBoxLayout(self.inspector)
        controls.setContentsMargins(0, 0, 0, 0)
        controls.setSpacing(8)
        controls.addWidget(self.caption("导出设置", "section"))
        controls.addSpacing(3)
        self.mode = ModeTabs()
        self.mode.setAccessibleName("制作目标")
        self.mode.setFocusPolicy(Qt.StrongFocus)
        for title, master in (("B站投稿", False), ("8K120 双杜比母版", True)):
            self.mode.setTabData(self.mode.addTab(title), master)
        self.mode.setTabToolTip(0, "按片源选择投稿帧率与音轨")
        self.mode.setTabToolTip(1, "本机导出 8K120 并校验 Atmos 音轨")
        controls.addWidget(self.mode)
        self.detail_title = self.caption("制作方式", "key")
        controls.addWidget(self.detail_title)
        self.detail = info_label("detail")
        self.detail.setTextInteractionFlags(Qt.TextSelectableByMouse)
        controls.addWidget(self.detail)
        self.copy_error = GlassButton("复制错误详情")
        self.copy_error.clicked.connect(lambda: QApplication.clipboard().setText(self.error_text))
        controls.addWidget(self.copy_error, 0, Qt.AlignLeft)
        self.copy_error.hide()
        self.rule(controls)
        audio = QHBoxLayout()
        audio.addWidget(self.caption("音轨", "key"))
        audio.addStretch()
        self.add_sound = GlassButton("添加独立音轨…")
        self.add_sound.clicked.connect(self.choose_sound)
        audio.addWidget(self.add_sound)
        controls.addLayout(audio)
        self.audio_label = PathLabel()
        self.save_label = PathLabel()
        for label in (self.audio_label, self.save_label):
            label.setObjectName("value")
            label.setTextFormat(Qt.PlainText)
            label.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
        self.audio_label.setPath("随素材读取")
        controls.addWidget(self.audio_label)
        self.rule(controls)
        directory = QHBoxLayout()
        directory.addWidget(self.caption("保存位置", "key"))
        directory.addStretch()
        self.folder = GlassButton("打开所在文件夹")
        self.folder.setIcon(action_icon("folder", dark=True))
        self.folder.clicked.connect(self.open_folder)
        self.change_folder = GlassButton("更改保存位置…")
        self.change_folder.clicked.connect(self.choose_folder)
        directory.addWidget(self.folder)
        directory.addWidget(self.change_folder)
        controls.addLayout(directory)
        controls.addWidget(self.save_label)
        self.folder.hide()
        controls.addStretch()
        self.workspace.addWidget(self.inspector, 3)
        body.addStretch()
        self.setTabOrder(self.mode, self.primary)
        self.setTabOrder(self.primary, self.next_video)
        self.setTabOrder(self.next_video, self.add_sound)
        self.setTabOrder(self.add_sound, self.change_folder)
        self.setStyleSheet("""
            QScrollArea, QWidget#canvas { background: #f4f3ed; }
            QLabel { background: transparent; color: #242822; font: 14px "Microsoft YaHei UI"; }
            QLabel#brand { font-size: 24px; font-weight: 600; }
            QLabel#section { font-size: 17px; font-weight: 600; }
            QLabel#frameCaption, QLabel#key { font-size: 12px; color: #50584e; }
            QLabel#heading { font-size: 21px; font-weight: 600; color: #152019; }
            QLabel#message { font-size: 13px; color: #243127; }
            QLabel#timing { font: 13px "Consolas"; color: #243127; }
            QLabel#value, QLabel#detail { font-size: 14px; color: #252c24; }
            QFrame#rule { background: #d4d5ca; }
            QPushButton, QTabBar { font: 13px "Microsoft YaHei UI"; }
            QPushButton#primary { font-weight: 600; }
            QProgressBar { border: 0; border-radius: 2px; background: rgba(30,50,40,55); }
            QProgressBar::chunk { border-radius: 2px; background: #305c41; }
            QScrollBar:vertical { background: #f4f3ed; width: 9px; }
            QScrollBar::handle:vertical { background: #acb2a6; border: 2px solid #f4f3ed; border-radius: 4px; min-height: 20px; }
            QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical { height: 0; }
            QScrollBar::add-page:vertical, QScrollBar::sub-page:vertical { background: transparent; }
            """)
        self.reflow()

    @staticmethod
    def caption(text, name):
        label = QLabel(text)
        label.setObjectName(name)
        return label

    @staticmethod
    def rule(layout):
        rule = QFrame()
        rule.setObjectName("rule")
        rule.setFixedHeight(1)
        layout.addWidget(rule)

    def reflow(self):
        width = min(self.width() - 50, 1420)
        compact = width < 760
        self.workspace.setDirection(QBoxLayout.TopToBottom if compact else QBoxLayout.LeftToRight)
        self.workspace.setStretch(0, 0 if compact else 7)
        self.workspace.setStretch(1, 0 if compact else 3)
        expected = width if compact else width * .67
        self.dock_row.setDirection(QBoxLayout.TopToBottom if expected < 470 else QBoxLayout.LeftToRight)
        self.stage.setFixedHeight(max(250, round(expected * .64)))
        self.stage.place_dock()

    def resizeEvent(self, event):
        super().resizeEvent(event)
        if hasattr(self, "inspector"):
            self.reflow()

    def load_preview(self, path):
        """Read one small frame asynchronously, independently of the export process."""
        self.clear_preview()
        try:
            exe = find_tool("ffmpeg")
        except (OSError, RuntimeError):
            return
        if not isinstance(exe, (str, Path)):
            return
        process = QProcess(self)
        self.preview_process = process
        timeout = QTimer(process)
        timeout.setSingleShot(True)
        timeout.timeout.connect(process.kill)
        timeout.start(6000)

        def finish(*_):
            if self.preview_process is not process:
                return
            self.preview_process = None
            timeout.stop()
            image = QImage.fromData(bytes(process.readAllStandardOutput()), "PNG")
            if not image.isNull():
                self.stage.setFrame(image)
                self.frame_caption.setPath(Path(path).name)

        process.finished.connect(finish)
        process.finished.connect(process.deleteLater)
        def failed(error):
            if error == QProcess.FailedToStart:
                finish()
                process.deleteLater()
        process.errorOccurred.connect(failed)
        process.start(str(exe), ["-nostdin", "-hide_banner", "-loglevel", "error", "-i", str(path),
                                 "-map", "0:v:0", "-frames:v", "1", "-vf",
                                 "scale=960:640:force_original_aspect_ratio=decrease", "-threads", "1",
                                 "-c:v", "png", "-f", "image2pipe", "pipe:1"])

    def clear_preview(self):
        if self.preview_process is not None:
            process, self.preview_process = self.preview_process, None
            process.kill()
        self.stage.setFrame()
        self.frame_caption.setPath("示例画面 · Big Buck Bunny")


    def refresh_path(self):
        self.save_label.setPath(self.exported.parent if self.exported else self.destination)

    def choose_folder(self):
        path = QFileDialog.getExistingDirectory(self, "选择保存文件夹", str(self.destination))
        if path:
            self.destination = Path(path)
            if self.remember_folder:
                self.settings.setValue("export/folder", path)
            self.refresh_path()

    def open_folder(self):
        QDesktopServices.openUrl(QUrl.fromLocalFile(str(self.exported.parent if self.exported else self.destination)))

    def choose_video(self):
        if self.worker:
            return
        if self.exported:
            QDesktopServices.openUrl(QUrl.fromLocalFile(str(self.exported)))
            return
        self.choose_next()

    def choose_next(self):
        if self.worker:
            return
        files, _ = QFileDialog.getOpenFileNames(self, "选择视频，可同时选择一条音轨", "", "媒体文件 (*.*)")
        if files:
            self.start_files(files)

    def choose_sound(self):
        if self.soundtrack:
            self.reset_idle()
            return
        f, _ = QFileDialog.getOpenFileName(self, "选择要配入的音轨")
        if f:
            self.waiting_video(f)

    def reset_idle(self):
        self.exported = None
        self.soundtrack = ""
        self.add_sound.setText("添加独立音轨…")
        self.audio_label.setPath("随素材读取")
        self.folder.hide()
        self.refresh_mode()

    def refresh_mode(self):
        if self.exported:
            self.exported = None
            self.soundtrack = ""
            self.add_sound.setText("添加独立音轨…")
            self.audio_label.setPath("随素材读取")
        self.primary.setText("选择视频")
        self.primary.setIcon(action_icon("import"))
        self.primary.setToolTip("选择视频，立即制作（Ctrl+O）")
        self.next_video.hide()
        self.folder.hide()
        self.copy_error.hide()
        self.error_text = ""
        self.add_sound.show()
        self.change_folder.show()
        self.stage.setPhase("idle")
        self.detail_title.setText("制作方式")
        master = self.mode.currentData()
        self.stage.setMaster(master)
        self.clear_preview()
        self.heading.setText("拖入视频")
        self.detail.setText("本机导出 8K120 母版。需要已有 Atmos（JOC）音轨，或配置可用的 Atmos 编码器。" if master else
                            "按片源选择投稿帧率和音轨。" + idle_location())
        if not self.soundtrack:
            self.message.setText("选取或拖入后立即制作。也支持 B站离线 ZIP。")

    @staticmethod
    def local_drop(event):
        urls = event.mimeData().urls()
        return bool(urls) and all(u.isLocalFile() for u in urls)

    def dragEnterEvent(self, event):
        if not self.worker and self.local_drop(event):
            if self.drag_heading is None:
                self.drag_heading = self.heading.text()
                self.heading.setText("松开以载入素材")
            self.stage.setDragActive(True)
            event.acceptProposedAction()

    def clear_drag(self):
        self.stage.setDragActive(False)
        if self.drag_heading is not None:
            self.heading.setText(self.drag_heading)
            self.drag_heading = None

    def dragLeaveEvent(self, event):
        self.clear_drag()
        event.accept()

    def dropEvent(self, event):
        self.clear_drag()
        if not self.worker and self.local_drop(event):
            self.start_files([u.toLocalFile() for u in event.mimeData().urls()])
            event.acceptProposedAction()

    def show_elapsed(self):
        if self.worker:
            seconds = int(time.monotonic() - self.started_at)
            percent = f"{self.bar.value()}%   ·   " if self.bar.maximum() else ""
            self.timing.setText(f"{percent}{seconds // 60:02d}:{seconds % 60:02d}")

    def start_files(self, paths):
        if self.worker or not paths:
            return
        if self.exported:
            self.reset_idle()
        master = self.mode.currentData()
        self.stage.setPhase("running")
        self.next_video.hide()
        self.copy_error.hide()
        self.detail_title.setText("制作方案")
        self.clear_preview()
        self.heading.setText("正在制作母版" if master else "正在制作投稿文件")
        self.message.setText(f"读取素材 · {Path(paths[0]).name}")
        self.detail.setText("正在检查素材的画面和音轨。")
        self.bar.setRange(0, 0)
        self.bar.reset()
        self.bar.show()
        self.timing.setText("00:00")
        self.timing.show()
        self.started_at = time.monotonic()
        for w in (self.primary, self.add_sound, self.folder, self.change_folder):
            w.hide()
        self.mode.setEnabled(False)
        self.stop.setEnabled(True)
        self.stop.show()
        job = ExportThread(paths, self.soundtrack, self.destination, self, master=master)
        self.worker = job
        job.input_selected.connect(self.load_preview)
        job.stage_text.connect(self.message.setText)
        job.plan_text.connect(self.detail.setText)
        job.progress_value.connect(self.set_progress)
        job.completed.connect(self.done)
        job.failed.connect(self.error)
        job.audio_selected.connect(self.waiting_video)
        job.finished.connect(self.thread_done)
        self.clock.start()
        job.start()

    def set_progress(self, value):
        if value > 0:
            self.bar.setRange(0, 100)
            self.bar.setValue(min(100, max(self.bar.value(), value)))
            self.show_elapsed()

    def waiting_video(self, path):
        self.reset_idle()
        self.soundtrack = path
        self.audio_label.setPath(Path(path).name)
        self.audio_label.setToolTip(str(path))
        self.add_sound.setText("移除独立音轨")
        self.message.setText(f"已选音轨《{Path(path).name}》，请拖入视频。")

    def done(self, path, report):
        self.exported = Path(path)
        self.stage.setPhase("success")
        self.detail_title.setText("成片规格")
        master = self.mode.currentData()
        self.heading.setText("母版已保存" if master else "投稿文件已保存")
        self.message.setPath(self.exported.name)
        detail = result_lines(report, master)
        if not master:
            detail += "\n投稿时请按成片音轨选择音质选项，最终标识以 B站转码结果为准。"
        self.detail.setText(detail)
        self.primary.setText("播放成片")
        self.primary.setIcon(action_icon("play"))
        self.primary.setToolTip("用默认播放器打开成片")
        self.next_video.show()
        self.add_sound.hide()
        self.folder.show()

    def error(self, message):
        if self.soundtrack and Path(self.soundtrack).is_file():
            self.waiting_video(self.soundtrack)
            self.detail.setText(f"已保留音轨《{Path(self.soundtrack).name}》，可重新选择视频。")
        else:
            self.reset_idle()
        cancelled = self.worker is not None and self.worker.cancel_event.is_set()
        self.stage.setPhase("idle" if cancelled else "error")
        self.heading.setText("制作已取消" if cancelled else "制作遇到问题")
        self.message.setText(message if len(message) <= 160 else "处理失败。可复制完整错误详情以排查原因。")
        if not cancelled:
            self.error_text = message
            self.copy_error.show()

    def thread_done(self):
        job, self.worker = self.worker, None
        self.clock.stop()
        self.bar.hide()
        self.timing.hide()
        self.stop.hide()
        self.primary.show()
        self.mode.setEnabled(True)
        self.add_sound.setVisible(self.exported is None)
        self.change_folder.setVisible(self.exported is None)
        self.refresh_path()
        if job:
            job.deleteLater()
        if self.closing:
            self.close()

    def stop_work(self):
        if self.worker:
            self.worker.cancel()
            self.stop.setEnabled(False)
            self.message.setText("正在结束本次制作…")

    def closeEvent(self, event):
        if self.worker:
            self.closing = True
            if self.worker.using_remote:
                self.worker.detached.set()
                self.message.setText("正在保存远端任务，稍后可再次拖入素材取回。")
            else:
                self.stop_work()
            event.ignore()
        else:
            self.clear_preview()
            event.accept()


def main(argv=None):
    opts = argparse.ArgumentParser(description="B站投稿助手")
    opts.add_argument("files", nargs="*")
    opts.add_argument("--output-dir")
    opts.add_argument("--smoke", action="store_true", help=argparse.SUPPRESS)
    args = opts.parse_args(argv)
    import PyQt5
    QApplication.setAttribute(Qt.AA_EnableHighDpiScaling, True)
    QApplication.setAttribute(Qt.AA_UseHighDpiPixmaps, True)
    plugins = Path(PyQt5.__file__).resolve().parent / "Qt5" / "plugins"
    if plugins.is_dir():
        QApplication.setLibraryPaths([str(plugins)])
    app = QApplication([sys.argv[0]])
    app.setStyle("Fusion")
    app.setFont(QFont("Microsoft YaHei UI", 12))
    configure_application(app)
    window = SubmissionWindow(args.output_dir)
    window.showMaximized()
    if args.smoke:
        QTimer.singleShot(180, app.quit)
    elif args.files:
        QTimer.singleShot(0, lambda: window.start_files(args.files))
    return app.exec_()


if __name__ == "__main__":
    sys.exit(main())
