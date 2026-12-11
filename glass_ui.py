"""Painted glass surfaces for the Qt desktop exporter."""
import ctypes
import math
import sys
from functools import lru_cache

from PyQt5.QtCore import QEasingCurve, QPointF, QRectF, QSize, Qt, QVariantAnimation
from PyQt5.QtGui import (QColor, QFontMetrics, QIcon, QLinearGradient, QPainter,
                         QPainterPath, QPen, QPixmap, QRadialGradient)
from PyQt5.QtWidgets import QApplication, QPushButton, QStyle, QWidget


def _motion_enabled():
    if sys.platform == "win32":
        enabled = ctypes.c_int(1)
        # SPI_GETCLIENTAREAANIMATION reads the Windows accessibility preference.
        if ctypes.windll.user32.SystemParametersInfoW(0x1042, 0, ctypes.byref(enabled), 0):
            return bool(enabled.value)
    return QApplication.isEffectEnabled(Qt.UI_General)


class _Transition(QVariantAnimation):
    """One interruptible interpolation. No timer remains active at rest."""

    def __init__(self, owner, duration):
        super().__init__(owner)
        self.amount = 0.0
        self.owner = owner
        self.setDuration(duration)
        self.setEasingCurve(QEasingCurve.OutCubic)
        self.valueChanged.connect(self._apply)

    def _apply(self, value):
        self.amount = float(value)
        self.owner.update()

    def go(self, value):
        self.stop()
        if not self.owner.isVisible() or not _motion_enabled():
            self._apply(value)
            return
        if abs(self.amount - value) > 0.001:
            start = self.amount
            self.setStartValue(start)
            self.setEndValue(float(value))
            self.start()


def _gradient(x1, y1, x2, y2, stops):
    grad = QLinearGradient(x1, y1, x2, y2)
    for position, color in stops:
        grad.setColorAt(position, QColor(color))
    return grad


def _round_rect(painter, bounds, radius, fill, outline):
    painter.setPen(QPen(outline, 1.0))
    painter.setBrush(fill)
    painter.drawRoundedRect(bounds, radius, radius)


def action_icon(name, dark=False):
    """High-density 16 px action glyph, using the same strokes for every size."""
    glyph = QPainterPath()
    if name == "import":
        glyph.moveTo(8, 2.2)
        glyph.lineTo(8, 10.1)
        glyph.moveTo(4.9, 7.1)
        glyph.lineTo(8, 10.2)
        glyph.lineTo(11.1, 7.1)
        glyph.moveTo(2.4, 10.6)
        glyph.lineTo(2.4, 13.4)
        glyph.lineTo(13.6, 13.4)
        glyph.lineTo(13.6, 10.6)
    elif name == "play":
        glyph.moveTo(4.6, 2.8)
        glyph.lineTo(12.7, 8)
        glyph.lineTo(4.6, 13.2)
        glyph.closeSubpath()
    elif name == "folder":
        glyph.moveTo(1.8, 12.8)
        glyph.lineTo(1.8, 4.2)
        glyph.quadTo(1.8, 3.2, 2.8, 3.2)
        glyph.lineTo(6.1, 3.2)
        glyph.lineTo(7.8, 5)
        glyph.lineTo(12.5, 5)
        glyph.quadTo(13.6, 5, 13.6, 6.1)
        glyph.lineTo(13.6, 7)
        glyph.moveTo(1.8, 12.8)
        glyph.lineTo(3.4, 7.3)
        glyph.lineTo(14.6, 7.3)
        glyph.lineTo(13, 12.8)
        glyph.closeSubpath()
    else:
        raise ValueError(f"Unknown action icon: {name}")
    image = QPixmap(64, 64)
    image.fill(Qt.transparent)
    painter = QPainter(image)
    painter.setRenderHint(QPainter.Antialiasing)
    painter.scale(4, 4)
    pen = QPen(QColor("#173331" if dark else "#dcebe5"), 1.4)
    pen.setCapStyle(Qt.RoundCap)
    pen.setJoinStyle(Qt.RoundJoin)
    painter.setPen(pen)
    painter.drawPath(glyph)
    painter.end()
    image.setDevicePixelRatio(4.0)
    return QIcon(image)


class StudioSurface(QWidget):
    def paintEvent(self, event):
        painter = QPainter(self)
        fill = _gradient(0, 0, self.width() * 0.8, self.height(), (
            (0, "#1e2c31"), (0.38, "#162227"), (1, "#10191d"),
        ))
        painter.fillRect(self.rect(), fill)


def _film_point(angle, edge):
    # A wide film strip wound on an inclined cylinder. The near and far sides
    # are painted separately so the rear is visible through the perforations.
    t = (angle + 2.30) / 7.70
    return QPointF(81 * math.cos(angle) + 65 * t - 35 + 7 * edge,
                   111 - 233 * t + 17 * math.sin(angle) + 21 * edge)


def _rail(angles, width_position):
    path = QPainterPath(_film_point(angles[0], width_position))
    for angle in angles[1:]:
        path.lineTo(_film_point(angle, width_position))
    return path


@lru_cache(maxsize=1)
def _film_faces():
    # Break at the silhouettes and draw rear faces first. The paths are
    # resolution independent and can be shared by every repaint.
    faces = []
    for start, end in ((-2.80, 0.0), (math.pi, 5.94), (0.0, math.pi)):
        count = math.ceil((end - start) / 0.055)
        points = [start + (end - start) * i / count for i in range(count + 1)]
        face = _rail(points, -1)
        face.connectPath(_rail(points[::-1], 1))
        face.closeSubpath()
        face.setFillRule(Qt.OddEvenFill)
        frames = QPainterPath()
        picture = _rail(points, -0.54)
        picture.connectPath(_rail(points[::-1], 0.54))
        picture.closeSubpath()
        for index in range(math.ceil((start + 2.30) / 0.20), math.ceil((end + 2.30) / 0.20)):
            center = -2.30 + index * 0.20
            if center + 0.040 >= end:
                break
            if center - 0.040 <= start:
                continue
            if index % 4 == 0:
                frames.moveTo(_film_point(center, -0.54))
                frames.lineTo(_film_point(center, 0.54))
            for row in (-0.76, 0.76):
                face.moveTo(_film_point(center - 0.040, row - 0.074))
                face.lineTo(_film_point(center + 0.040, row - 0.074))
                face.lineTo(_film_point(center + 0.040, row + 0.074))
                face.lineTo(_film_point(center - 0.040, row + 0.074))
                face.closeSubpath()
        faces.append((face, picture, _rail(points, -1), _rail(points, 1),
                      _rail(points, -0.91), frames, start == 0))
    return faces


def _draw_film(painter, bounds, refraction):
    painter.save()
    scale = min(bounds.height() / 205.0, bounds.width() * 0.39 / 216.0)
    painter.translate(bounds.width() * 0.836, bounds.center().y() + 2)
    painter.scale(scale * 1.13, scale)
    painter.rotate(11 - 4 * refraction)
    for face, picture, inner, outer, bevel, frames, front in _film_faces():
        if front:
            stops = ((0, "#8aa9a0"), (0.12, "#233a43"), (0.28, "#50656a"),
                     (0.42, "#8eaaa2"), (0.52, "#d5ded0"), (0.55, "#edf0da"),
                     (0.60, "#a5bdb1"), (0.74, "#558881"),
                     (0.88, "#2e5055"), (1, "#91aaa0"))
        else:
            stops = ((0, "#526e70"), (0.18, "#30464e"), (0.39, "#233940"),
                     (0.63, "#607677"), (0.79, "#a2afa7"), (1, "#3c595b"))
        shift = 10 * refraction
        material = _gradient(-107 + shift, -37, 103 + shift, 28, stops)
        painter.fillPath(face, material)
        # A narrow studio-light reflection passes through the image area.
        # The darker edges retain the thickness of the perforated film base.
        reflection = _gradient(-82 + shift, 26, 83 + shift, -18, (
            (0, QColor(13, 43, 47, 66)), (0.36, QColor(35, 52, 55, 23)),
            (0.47, QColor(226, 234, 215, 22)),
            (0.50, QColor(244, 249, 228, 114 if front else 56)),
            (0.54, QColor(199, 224, 209, 36)), (0.63, QColor(203, 232, 217, 12)),
            (0.77, QColor(26, 54, 55, 31)), (1, QColor(34, 58, 62, 62))))
        painter.fillPath(picture, reflection)
        painter.setBrush(Qt.NoBrush)
        painter.setPen(QPen(QColor(214, 238, 221, 206 if front else 112), 0.88))
        painter.drawPath(inner)
        painter.setPen(QPen(QColor(159, 207, 202, 158 if front else 76), 1.15))
        painter.drawPath(outer)
        painter.setPen(QPen(QColor(237, 250, 223, 112 if front else 45), 0.56))
        painter.drawPath(bevel)
        painter.setPen(QPen(QColor(18, 42, 46, 116 if front else 76), 0.58))
        painter.drawPath(frames)
    painter.restore()


class GlassStage(QWidget):
    """A steady reading surface with a single optical film detail on the right."""

    _tints = {"idle": "#335054", "running": "#345660",
              "success": "#355c50", "error": "#5d4949"}

    def __init__(self, parent=None):
        super().__init__(parent)
        self._phase = "idle"
        self._drag_active = False
        self._refraction = _Transition(self, 220)
        self._tint_mix = _Transition(self, 200)
        self._previous_tint = QColor(self._tints["idle"])

    def _tint(self):
        dest = QColor(self._tints[self._phase])
        t = self._tint_mix.amount
        return QColor.fromRgbF(*(a * (1 - t) + b * t for a, b in zip(
            self._previous_tint.getRgbF()[:3], dest.getRgbF()[:3])))

    def setPhase(self, phase):
        if phase in self._tints and phase != self._phase:
            self._previous_tint = self._tint()
            self._phase = phase
            self._tint_mix.stop()
            self._tint_mix.amount = 0.0
            self._tint_mix.go(1.0)

    def setDragActive(self, active):
        if bool(active) != self._drag_active:
            self._drag_active = bool(active)
            self._refraction.go(float(active))

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing)
        bounds = QRectF(self.rect()).adjusted(1, 1, -1, -1)
        radius = min(23.0, bounds.height() / 2)
        clip = QPainterPath()
        clip.addRoundedRect(bounds, radius, radius)
        painter.save()
        painter.setClipPath(clip)
        w, h = self.width(), self.height()
        amount = self._refraction.amount
        fill = _gradient(0, h, w, 0, ((0, "#1b2a30"), (0.48, "#24383d"),
                                      (0.83, self._tint()), (1, "#577171")))
        painter.fillRect(bounds, fill)
        painter.save()
        painter.translate(w * 0.83, h * 0.50)
        painter.scale(w * 0.21, h * 1.15)
        softbox = QRadialGradient(0, 0, 1)
        softbox.setColorAt(0, QColor(183, 204, 180, 48))
        softbox.setColorAt(1, QColor(183, 204, 180, 0))
        painter.fillRect(QRectF(-1, -1, 2, 2), softbox)
        painter.restore()
        _draw_film(painter, bounds, amount)
        # The dark graduated coating keeps text readable up to the optical edge.
        coating = _gradient(w * 0.53, 0, w * 0.83, 0, (
            (0, QColor(26, 43, 48, 118)), (1, QColor(26, 43, 48, 0))))
        painter.fillRect(bounds, coating)
        if amount:
            painter.fillRect(bounds, QColor(143, 221, 205, round(21 * amount)))
        painter.restore()
        edge = _gradient(0, h, w * 0.72, -h * 0.35, (
            (0, QColor(160, 199, 194, 70)), (0.43, QColor(203, 226, 216, 105)),
            (0.72, QColor(155, 191, 185, 70)), (1, QColor(241, 249, 230, 178))))
        _round_rect(painter, bounds, radius, Qt.NoBrush, edge)
        if amount:
            inset = bounds.adjusted(2, 2, -2, -2)
            _round_rect(painter, inset, radius - 2, Qt.NoBrush,
                        QColor(166, 241, 220, round(215 * amount)))


class GlassButton(QPushButton):
    """A native actionable button with a responsive material and focus ring."""

    def __init__(self, text, variant="quiet", parent=None):
        super().__init__(text, parent)
        self._primary = variant == "primary"
        self._hover = _Transition(self, 130)
        self.setIconSize(QSize(16, 16))
        self.setFocusPolicy(Qt.StrongFocus)
        self.setCursor(Qt.PointingHandCursor)

    def enterEvent(self, event):
        super().enterEvent(event)
        self._hover.go(1.0)

    def leaveEvent(self, event):
        super().leaveEvent(event)
        self._hover.go(0.0)

    def sizeHint(self):
        metrics = QFontMetrics(self.font())
        label_width = metrics.size(Qt.TextShowMnemonic, self.text()).width()
        icon_width = self.iconSize().width() + 7 if not self.icon().isNull() else 0
        return QSize(label_width + icon_width + 34,
                     max(40 if self._primary else 36, metrics.height() + 16))

    def minimumSizeHint(self):
        return self.sizeHint()

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing)
        painter.setFont(self.font())
        bounds = QRectF(self.rect()).adjusted(2, 2, -2, -2)
        down = self.isDown()
        hover = self._hover.amount if self.isEnabled() else 0.0
        if self._primary:
            fill = _gradient(0, 0, self.width() * 0.4, self.height(), (
                (0, "#eff7eb"), (0.46, "#d8e8dc"), (1, "#b9d2c8")))
            edge, ink = QColor("#e1eee3"), QColor("#152c2b")
        else:
            fill = _gradient(0, 0, self.width() * 0.3, self.height(), (
                (0, QColor(169, 205, 203, 34)), (1, QColor(162, 197, 193, 12))))
            edge, ink = QColor(162, 193, 188, 105), QColor("#e4efea")
        if not self.isEnabled():
            painter.setOpacity(0.47)
        _round_rect(painter, bounds, 10, fill, edge)
        if hover or down:
            sheen = QColor(4, 24, 26, 35) if down else QColor(237, 255, 244, round(32 * hover))
            _round_rect(painter, bounds, 10, sheen, Qt.transparent)
        if self.hasFocus():
            _round_rect(painter, bounds.adjusted(-1.5, -1.5, 1.5, 1.5), 12,
                        Qt.NoBrush, QColor("#b4efdd"))
        alignment = Qt.AlignCenter | Qt.TextSingleLine | Qt.TextShowMnemonic
        if not self.style().styleHint(QStyle.SH_UnderlineShortcut, None, self):
            alignment |= Qt.TextHideMnemonic
        label = self.rect().translated(0, int(down))
        if not self.icon().isNull():
            icon_mode = QIcon.Normal if self.isEnabled() else QIcon.Disabled
            extent = self.iconSize()
            text_width = self.fontMetrics().size(Qt.TextShowMnemonic, self.text()).width()
            start = (label.width() - extent.width() - 7 - text_width) // 2
            icon_rect = label.adjusted(start, 0, 0, 0)
            icon_rect.setWidth(extent.width())
            self.icon().paint(painter, icon_rect, Qt.AlignCenter, icon_mode)
            label.setLeft(start + extent.width() + 7)
            label.setWidth(text_width)
        painter.setPen(ink)
        painter.drawText(label, alignment, self.text())
