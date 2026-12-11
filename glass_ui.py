"""Qt optics for the workstation monitor and its on-image transport."""
import ctypes
import math
import sys
from functools import lru_cache
from pathlib import Path

import numpy as np
from PyQt5.QtCore import QEvent, QEasingCurve, QPoint, QRectF, QSize, Qt, QVariantAnimation
from PyQt5.QtGui import QColor, QFontMetrics, QIcon, QImage, QLinearGradient, QPainter, QPainterPath, QPen, QPixmap
from PyQt5.QtWidgets import QApplication, QPushButton, QTabBar, QWidget


def _motion_enabled():
    if sys.platform == "win32":
        enabled = ctypes.c_int(1)
        if ctypes.windll.user32.SystemParametersInfoW(0x1042, 0, ctypes.byref(enabled), 0):
            return bool(enabled.value)
    return QApplication.isEffectEnabled(Qt.UI_General)


class _Motion(QVariantAnimation):
    """Interruptible interaction. An idle control has no running timer."""
    def __init__(self, owner, duration, changed=None, easing=QEasingCurve.OutCubic):
        super().__init__(owner)
        self.owner = owner
        self.amount = 0.
        self.changed = changed or owner.update
        self.setDuration(duration)
        self.setEasingCurve(easing)
        self.valueChanged.connect(self._apply)

    def _apply(self, value):
        self.amount = float(value)
        self.changed()

    def go(self, end):
        self.stop()
        if not self.owner.isVisible() or not _motion_enabled():
            self._apply(end)
            return
        start = self.amount
        if abs(start - end) > .001:
            self.setStartValue(start)
            self.setEndValue(float(end))
            self.start()


def _path(rect, radius):
    path = QPainterPath()
    path.addRoundedRect(rect, radius, radius)
    return path


def _stroke(painter, path, color, width):
    painter.setPen(QPen(color, width))
    painter.setBrush(Qt.NoBrush)
    painter.drawPath(path)


@lru_cache(maxsize=12)
def action_icon(name, dark=False):
    glyphs = {
        "import": ((8, 2, 8, 10), (5, 7, 8, 10, 11, 7), (2, 11, 2, 14, 14, 14, 14, 11)),
        "play": ((5, 3, 13, 8, 5, 13, 5, 3),),
        "folder": ((2, 12, 2, 4, 6, 4, 8, 6, 14, 6), (2, 13, 4, 8, 15, 8, 13, 13, 2, 13)),
        "mark": ((2, 4, 11, 2, 13, 9, 4, 11, 2, 4), (4, 14, 15, 11), (6, 5, 9, 6, 6.7, 8, 6, 5)),
    }
    pix = QPixmap(64, 64)
    pix.fill(Qt.transparent)
    p = QPainter(pix)
    p.setRenderHint(QPainter.Antialiasing)
    p.scale(4, 4)
    p.setPen(QPen(QColor("#272a29" if dark else "#faf9f3"), 1.45, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin))
    for points in glyphs[name]:
        line = QPainterPath()
        line.moveTo(*points[:2])
        for i in range(2, len(points), 2):
            line.lineTo(*points[i:i + 2])
        p.drawPath(line)
    p.end()
    pix.setDevicePixelRatio(4)
    return QIcon(pix)


@lru_cache(maxsize=5)
def _lens_map(width, height, radius):
    """Displacement along the rounded surface normal, strongest just inside its rim."""
    y, x = np.indices((height, width), dtype=np.float32)
    cx, cy = x - (width - 1) / 2, y - (height - 1) / 2
    qx = abs(cx) - (width / 2 - radius)
    qy = abs(cy) - (height / 2 - radius)
    outside_x, outside_y = np.maximum(qx, 0), np.maximum(qy, 0)
    corner_len = np.hypot(outside_x, outside_y)
    distance = corner_len + np.minimum(np.maximum(qx, qy), 0) - radius
    nx = np.where(corner_len > 0, outside_x / np.maximum(corner_len, .001), qx >= qy) * np.sign(cx)
    ny = np.where(corner_len > 0, outside_y / np.maximum(corner_len, .001), qy > qx) * np.sign(cy)
    depth = np.clip(-distance / 21, 0, 1)
    bevel = (1 - depth) ** 1.8 * 21
    return x, y, nx * bevel, ny * bevel


def _pixels(image):
    image = image.convertToFormat(QImage.Format_RGB32)
    addr = image.constBits()
    addr.setsize(image.byteCount())
    return np.frombuffer(addr, np.uint8).reshape(image.height(), image.width(), 4).copy()


class OpticalDock(QWidget):
    """Light bends at the rounded boundary and magnifies the frame under the controls."""
    def __init__(self, monitor):
        super().__init__(monitor)
        self.monitor = monitor
        self.cache_key = None
        self.refraction = QImage()

    def event(self, event):
        result = super().event(event)
        if event.type() == QEvent.LayoutRequest:
            self.monitor.place_dock()
        return result

    def paintEvent(self, event):
        stage = self.monitor
        stage.prepare_frame()
        w, h = self.width(), self.height()
        if w < 4 or h < 4:
            return
        radius = min(24, h // 2)
        strength = round(stage.drag.amount + .6 * stage.press.amount + .28 * stage.mode.amount, 2)
        key = (stage.frame_key, self.geometry().getRect(), strength)
        if key != self.cache_key:
            x, y, dx, dy = _lens_map(w, h, radius)
            # In the core a low-pass image softens the text backing. The steep
            # glass bevel redirects sharp scene detail back into the rim.
            sx = np.rint(self.x() + x + (w * .5 - x) * .045 - dx * (1 + .50 * strength)).astype(np.int32)
            sy = np.rint(self.y() + y + (h * .5 - y) * .09 - dy * (1 + .50 * strength)).astype(np.int32)
            np.clip(sx, 0, stage.width() - 1, out=sx)
            np.clip(sy, 0, stage.height() - 1, out=sy)
            sample = stage.soft[sy, sx]
            bevel = np.abs(dx) + np.abs(dy) > 1.9
            sample[bevel] = stage.sharp[sy[bevel], sx[bevel]]
            self.refraction = QImage(sample.data, w, h, sample.strides[0], QImage.Format_RGB32).copy()
            self.cache_key = key
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        bounds = QRectF(self.rect()).adjusted(1.2, 1.2, -1.2, -1.2)
        shape = _path(bounds, radius)
        p.save()
        p.setClipPath(shape)
        p.drawImage(0, 0, self.refraction)
        # Neutral opal interlayer preserves dark text over both night and snow.
        milk = QLinearGradient(0, 0, 0, h)
        milk.setColorAt(0, QColor(251, 252, 248, 171))
        milk.setColorAt(.14, QColor(250, 251, 247, 182))
        milk.setColorAt(.71, QColor(246, 248, 243, 173))
        milk.setColorAt(1, QColor(238, 243, 236, 120))
        p.fillRect(self.rect(), milk)
        p.restore()
        edge = QLinearGradient(0, 0, w * .82, h)
        edge.setColorAt(0, QColor(255, 255, 255, 240))
        edge.setColorAt(.39, QColor(255, 255, 255, 80))
        edge.setColorAt(.74, QColor(250, 254, 247, 190))
        edge.setColorAt(1, QColor(255, 255, 253, 235))
        _stroke(p, shape, edge, 1.4)
        _stroke(p, _path(bounds.adjusted(2, 2, -2, -2), radius - 2), QColor(255, 255, 248, 71), .8)


class GlassStage(QWidget):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.sample = QImage(str(Path(__file__).resolve().parent / "assets/studio-frame.jpg"))
        self.source = self.sample
        self.fit_frame = False
        self.frame_key = None
        self.surface = QImage()
        self.sharp = self.soft = None
        self._phase = "idle"
        self.stage_width = 0
        self.setMouseTracking(True)
        self.setCursor(Qt.CrossCursor)
        self.setToolTip("按住画面并移动，可查看两倍放大的局部")
        self.dock = OpticalDock(self)
        self.entry = _Motion(self, 710, self.place_dock, QEasingCurve.OutBack)
        self.drag = _Motion(self, 340, self.place_dock, QEasingCurve.OutCubic)
        self.press = _Motion(self, 160, self.place_dock)
        self.mode = _Motion(self, 460, self.place_dock, QEasingCurve.InOutCubic)
        self.loupe = _Motion(self, 235, easing=QEasingCurve.OutBack)
        self.aim = QPoint()
        self.entered = False

    def showEvent(self, event):
        super().showEvent(event)
        if not self.entered:
            self.entered = True
            self.entry.go(1)

    def setPhase(self, phase):
        if phase != self._phase:
            self._phase = phase
            self.updateGeometry()
            self.place_dock()

    def setMaster(self, value):
        self.mode.go(float(value))

    def setDragActive(self, active):
        self.drag.go(float(active))

    def setFrame(self, image=None):
        self.fit_frame = image is not None and not image.isNull()
        self.source = image if self.fit_frame else self.sample
        self.frame_key = None
        self.update()
        self.dock.update()

    def prepare_frame(self):
        key = (self.width(), self.height(), self.source.cacheKey())
        if key == self.frame_key:
            return
        w, h = max(1, self.width()), max(1, self.height())
        image = QImage(w, h, QImage.Format_RGB32)
        image.fill(QColor("#222722"))
        self.picture_bounds = QRectF()
        if not self.source.isNull():
            aspect = Qt.KeepAspectRatio if self.fit_frame else Qt.KeepAspectRatioByExpanding
            dims = self.source.size().scaled(w, h, aspect)
            self.picture_bounds = QRectF((w - dims.width()) / 2, (h - dims.height()) / 2,
                                         dims.width(), dims.height())
            draw = QPainter(image)
            draw.setRenderHint(QPainter.SmoothPixmapTransform)
            draw.drawImage(self.picture_bounds, self.source, QRectF(self.source.rect()))
            draw.end()
        self.surface = image
        self.sharp = _pixels(image)
        soft = image.scaled(max(2, w // 7), max(2, h // 7), Qt.IgnoreAspectRatio, Qt.SmoothTransformation)
        self.soft = _pixels(soft.scaled(w, h, Qt.IgnoreAspectRatio, Qt.SmoothTransformation))
        self.frame_key = key

    def place_dock(self):
        if self.dock.layout() is None:
            return
        w, h = self.width(), self.height()
        margin = max(10, min(22, w // 30))
        drag, intro, mode = self.drag.amount, self.entry.amount, self.mode.amount
        inset = round(margin * (1 - .48 * drag))
        width = max(100, w - 2 * inset)
        height = max(self.dock.layout().minimumSize().height(), self.dock.layout().heightForWidth(width))
        # During a preset switch the dock lifts, bends and settles at the new stop.
        lift = 13 * math.sin(math.pi * max(0., min(1., mode))) + 15 * drag - 2 * self.press.amount
        y = round(h - height - margin - lift + (1 - intro) * (height + margin + 6))
        self.dock.setGeometry(inset, y, width, height)
        self.dock.update()
        self.update()

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self.place_dock()

    def mousePressEvent(self, event):
        self.prepare_frame()
        if event.button() == Qt.LeftButton and self.picture_bounds.contains(event.pos()):
            self.aim = event.pos()
            self.loupe.go(1)
            event.accept()
            return
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event):
        if event.buttons() & Qt.LeftButton:
            self.aim = event.pos()
            self.update()
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event):
        if event.button() == Qt.LeftButton:
            self.loupe.go(0)
        super().mouseReleaseEvent(event)

    def paint_loupe(self, p):
        amount = self.loupe.amount
        frame = self.picture_bounds
        if amount < .01 or frame.isEmpty():
            return
        r = min(85, self.width() * .13) * (.48 + .52 * amount)
        cx, cy = self.aim.x(), self.aim.y()
        bounds = QRectF(cx - r, cy - r, 2 * r, 2 * r)
        area = QPainterPath()
        area.addEllipse(bounds)
        p.save()
        p.setOpacity(min(1., amount))
        p.fillPath(area.translated(1.8, 3.5), QColor(10, 16, 15, 84))
        p.setClipPath(area, Qt.IntersectClip)
        p.setRenderHint(QPainter.SmoothPixmapTransform)
        # Draw from the preview's original pixels. The outer rim has a wider
        # field of view than the lens centre, as on a thick inspection loupe.
        for rim, zoom in ((0, 1.34), (4.5, 1 + min(1., amount))):
            circle = bounds.adjusted(rim, rim, -rim, -rim)
            if rim:
                interior = QPainterPath()
                interior.addEllipse(circle)
                p.setClipPath(interior, Qt.IntersectClip)
            span = circle.width() / zoom
            sx, sy = self.source.width() / frame.width(), self.source.height() / frame.height()
            src = QRectF((cx - frame.x() - span / 2) * sx, (cy - frame.y() - span / 2) * sy,
                         span * sx, span * sy)
            p.drawImage(circle, self.source, src)
        p.restore()
        glint = QLinearGradient(bounds.topLeft(), bounds.bottomRight())
        glint.setColorAt(0, QColor(255, 255, 255, round(245 * min(1, amount))))
        glint.setColorAt(.48, QColor(248, 251, 246, round(95 * min(1, amount))))
        glint.setColorAt(1, QColor(255, 255, 255, round(230 * min(1, amount))))
        _stroke(p, area, glint, 1.8)

    def paintEvent(self, event):
        self.prepare_frame()
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        bounds = QRectF(self.rect()).adjusted(.7, .7, -.7, -.7)
        face = _path(bounds, 13)
        p.setClipPath(face)
        p.drawImage(0, 0, self.surface)
        self.paint_loupe(p)
        dock = QRectF(self.dock.geometry())
        for offset, alpha, spread in ((5, 24, 2), (3, 23, 1)):
            p.fillPath(_path(dock.adjusted(-spread, offset, spread, offset + spread), 25), QColor(10, 17, 18, alpha))
        p.setClipping(False)
        _stroke(p, face, QColor(31, 36, 31, 85), 1.15)
        if self.drag.amount > .01:
            _stroke(p, _path(bounds.adjusted(3, 3, -3, -3), 10), QColor(240, 255, 244, round(240 * self.drag.amount)), 2.2)


class OpticalTabs(QTabBar):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.setExpanding(True)
        self.setDrawBase(False)
        self.setCursor(Qt.PointingHandCursor)
        self.slide = _Motion(self, 360, easing=QEasingCurve.OutBack)
        self.currentChanged.connect(lambda index: self.slide.go(float(max(index, 0))))

    def tabSizeHint(self, index):
        return QSize(92 if index == 0 else 145, 40)

    def paintEvent(self, event):
        if not self.count():
            return
        p = QPainter(self)
        p.setFont(self.font())
        p.setRenderHint(QPainter.Antialiasing)
        track = QRectF(self.rect()).adjusted(1, 1, -1, -1)
        p.fillPath(_path(track, 15), QColor("#e4e3dc"))
        a, b = QRectF(self.tabRect(0)), QRectF(self.tabRect(self.count() - 1))
        t = self.slide.amount
        l = a.left() + (b.left() - a.left()) * t
        width = a.width() + (b.width() - a.width()) * t
        thumb = QRectF(l + 4, track.top() + 3, width - 8, track.height() - 6)
        p.fillPath(_path(thumb.translated(0, .8), 11), QColor(41, 46, 34, 65))
        p.fillPath(_path(thumb, 11), QColor("#fffef8"))
        _stroke(p, _path(thumb, 11), QColor(255, 255, 254, 240), 1)
        for i in range(self.count()):
            p.setPen(QColor("#20231f" if i == self.currentIndex() else "#565951"))
            p.drawText(self.tabRect(i), Qt.AlignCenter, self.tabText(i))
        if self.hasFocus():
            _stroke(p, _path(track, 15), QColor("#627e6b"), 1.5)


class GlassButton(QPushButton):
    def __init__(self, text, variant="quiet", parent=None):
        super().__init__(text, parent)
        self._primary = variant == "primary"
        self._hover = _Motion(self, 180)
        self._press = _Motion(self, 140)
        self.pressed.connect(lambda: self._press.go(1))
        self.released.connect(lambda: self._press.go(0))
        self.setIconSize(QSize(15, 15))
        self.setFocusPolicy(Qt.StrongFocus)
        self.setCursor(Qt.PointingHandCursor)

    def enterEvent(self, event):
        super().enterEvent(event)
        self._hover.go(1)

    def leaveEvent(self, event):
        super().leaveEvent(event)
        self._hover.go(0)

    def sizeHint(self):
        metrics = QFontMetrics(self.font())
        icon = self.iconSize().width() + 7 if not self.icon().isNull() else 0
        return QSize(metrics.horizontalAdvance(self.text()) + icon + (32 if self._primary else 20),
                     max(39 if self._primary else 30, metrics.height() + 10))

    def minimumSizeHint(self):
        return self.sizeHint()

    def paintEvent(self, event):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        p.setFont(self.font())
        width, height = self.width(), self.height()
        hover, press = self._hover.amount, self._press.amount
        parent = self.parentWidget()
        docked = isinstance(parent, OpticalDock) or (parent is not None and isinstance(parent.parentWidget(), OpticalDock))
        pad = 2 + 1.6 * press - hover * .65
        bounds = QRectF(self.rect()).adjusted(pad, pad, -pad, -pad).translated(0, .8 * press)
        shape = _path(bounds, min(bounds.height() / 2, 16 if self._primary else 9))
        if self._primary:
            fill = QColor.fromRgbF(.11 + .07 * hover, .14 + .06 * hover, .13 + .06 * hover)
            p.fillPath(shape, fill)
            _stroke(p, shape, QColor(255, 255, 255, 105), .9)
            ink = QColor("#fffcf6")
        else:
            if docked:
                p.fillPath(shape, QColor(255, 255, 252, round(118 + 80 * hover)))
            else:
                p.fillPath(shape, QColor(91, 98, 85, round(10 + 24 * hover + 12 * press)))
            ink = QColor("#303b33")
        if self.hasFocus():
            _stroke(p, _path(bounds.adjusted(-1, -1, 1, 1), 15 if self._primary else 10), QColor("#4e745d"), 1.5)
        if not self.isEnabled():
            p.setOpacity(.50)
        icon = self.icon()
        metrics = self.fontMetrics()
        text_w = metrics.horizontalAdvance(self.text())
        extent = self.iconSize().width() if not icon.isNull() else 0
        start = round((width - text_w - (extent + 6 if extent else 0)) / 2)
        y = round(press)
        if extent:
            icon.paint(p, start, (height - extent) // 2 + y, extent, extent)
            start += extent + 6
        p.setPen(ink)
        p.drawText(start, y, text_w + 2, height, Qt.AlignLeft | Qt.AlignVCenter, self.text())
