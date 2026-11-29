"""Textured controls for the NovaDAW musical typing window."""

from pathlib import Path

from PySide6.QtCore import QEvent, QPointF, QRectF, Qt
from PySide6.QtGui import QColor, QFont, QLinearGradient, QPainter, QPainterPath, QPalette, QPen, QPixmap
from PySide6.QtWidgets import QLabel, QPushButton, QSizePolicy, QSlider

from core.paths import get_resource_path


class KeyboardMaterials:
    def __init__(self):
        path = get_resource_path("assets", "virtual_keyboard", "vintage-materials.png")
        self.atlas = QPixmap(str(path))

    def paint(self, painter, rect, cell, radius=0, *, crop=(0.0, 0.0, 1.0, 1.0)):
        path = QPainterPath()
        path.addRoundedRect(rect, radius, radius)
        painter.save()
        painter.setClipPath(path)
        if self.atlas.isNull():
            painter.fillRect(rect, QColor(("#dfc397", "#282323", "#25201c", "#774723", "#2e2927", "#613c28")[cell]))
        else:
            w, h = self.atlas.width() / 3, self.atlas.height() / 2
            x, y, width, height = crop
            source = QRectF((cell % 3 + x) * w, (cell // 3 + y) * h, width * w, height * h)
            painter.drawPixmap(rect, self.atlas, source)
        painter.restore()


def shade(painter, rect, radius, stops):
    gradient = QLinearGradient(rect.topLeft(), rect.bottomLeft())
    for pos, color in stops:
        gradient.setColorAt(pos, QColor(color))
    painter.setPen(Qt.NoPen)
    painter.setBrush(gradient)
    painter.drawRoundedRect(rect, radius, radius)


class TrackLabel(QLabel):
    def __init__(self):
        super().__init__()
        self.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.setPen(self.palette().color(QPalette.WindowText))
        rect = self.contentsRect()
        text = self.fontMetrics().elidedText(self.text(), Qt.ElideRight, rect.width())
        painter.drawText(rect, Qt.AlignVCenter | Qt.AlignLeft, text)


class KeyboardButton(QPushButton):
    def __init__(self, text, materials, parent=None):
        super().__init__(text, parent)
        self.materials = materials
        self.setFixedHeight(29)
        self.setMinimumWidth(50)
        self.setFont(QFont("Segoe UI", 9, QFont.DemiBold))
        self.setCursor(Qt.PointingHandCursor)
        self.setAutoDefault(False)

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.setRenderHints(QPainter.Antialiasing | QPainter.SmoothPixmapTransform)
        bounds = QRectF(self.rect()).adjusted(1, 1, -1, -1)
        painter.setPen(QColor("#100b08"))
        painter.setBrush(QColor("#170e09"))
        painter.drawRoundedRect(bounds, 5, 5)
        face = bounds.adjusted(1, 1 + int(self.isDown()), -1, -3 + int(self.isDown()))
        self.materials.paint(painter, face, 5, 4)
        shade(painter, face, 4, (
            (0.0, "#50efc88b" if self.underMouse() else "#36e2bc98"),
            (0.55, "#00e8ae76"), (1.0, "#720d0703"),
        ))
        painter.setBrush(Qt.NoBrush)
        painter.setPen(QColor("#ddb27e" if self.hasFocus() else "#825c3e"))
        painter.drawRoundedRect(face, 4, 4)
        painter.setPen(QColor("#fff0d7"))
        painter.drawText(face, Qt.AlignCenter, self.text())


class KeyboardWheel(QSlider):
    """Vertical drag with the spring behavior of a hardware pitch wheel."""

    def __init__(self, materials, spring, parent=None):
        super().__init__(Qt.Vertical, parent)
        self.materials = materials
        self.spring = spring
        self._drag_start = None
        self.setRange(*((-8192, 8191) if spring else (0, 127)))
        self.setValue(0)
        self.setSingleStep(512 if spring else 4)
        self.setPageStep(2048 if spring else 16)
        self.setFixedSize(48, 133)
        self.setCursor(Qt.SizeVerCursor)
        self.setAttribute(Qt.WA_AcceptTouchEvents)
        self.setAccessibleName("Pitch bend" if spring else "Modulation")
        self.setToolTip(
            "Pitch bend · Glisser vers le haut ou le bas. Revient au centre au relâchement."
            if spring else "Modulation MIDI (CC 1) · Glisser verticalement. Clic droit pour la destination NovaSynth."
        )

    def _begin_drag(self, y):
        self._drag_start = y, self.value()
        self.setSliderDown(True)

    def _drag(self, y):
        if self._drag_start is not None:
            anchor, value = self._drag_start
            span = self.maximum() - self.minimum()
            self.setValue(round(value + (anchor - y) * span / (120 if self.spring else 72)))

    def cancel_drag(self):
        self._drag_start = None
        self.setSliderDown(False)
        if self.spring:
            self.setValue(0)

    def event(self, event):
        kind = event.type()
        if kind in (QEvent.Type.TouchBegin, QEvent.Type.TouchUpdate):
            point = event.points()[0]
            if kind == QEvent.Type.TouchBegin:
                self._begin_drag(point.position().y())
            else:
                self._drag(point.position().y())
            return True
        if kind in (QEvent.Type.TouchEnd, QEvent.Type.TouchCancel, QEvent.Type.UngrabMouse):
            self.cancel_drag()
            if kind != QEvent.Type.UngrabMouse:
                return True
        return super().event(event)

    def mousePressEvent(self, event):
        if event.button() == Qt.LeftButton:
            self._begin_drag(event.position().y())

    def mouseMoveEvent(self, event):
        self._drag(event.position().y())

    def mouseReleaseEvent(self, event):
        if event.button() == Qt.LeftButton:
            self.cancel_drag()

    def mouseDoubleClickEvent(self, event):
        if event.button() == Qt.LeftButton:
            self.cancel_drag()
            self.setValue(0)

    def wheelEvent(self, event):
        event.ignore()

    def keyReleaseEvent(self, event):
        if self.spring and event.key() in (Qt.Key_Left, Qt.Key_Right, Qt.Key_Home, Qt.Key_End, Qt.Key_PageUp, Qt.Key_PageDown):
            self.setValue(0)
        super().keyReleaseEvent(event)

    def focusOutEvent(self, event):
        self.cancel_drag()
        super().focusOutEvent(event)

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.setRenderHints(QPainter.Antialiasing | QPainter.SmoothPixmapTransform)
        value = self.value() / (8192.0 if self.spring else 127.0)
        label = "PITCH" if self.spring else "MOD"
        well = QRectF(5, 19, 32, 88)
        face = well.adjusted(3, 3, -3, -3)
        painter.setPen(QColor("#7f6653" if self.hasFocus() else "#605040"))
        painter.setBrush(QColor("#0d0907"))
        painter.drawRoundedRect(well, 8, 8)
        self.materials.paint(painter, face, 4, 5, crop=(0.22, 0.16 + (1 - value) * 0.13, 0.56, 0.52))
        shade(painter, face, 5, ((0.0, "#d4080604"), (0.38, "#00485566"), (0.57, "#18575650"), (1.0, "#de080604")))
        pos = 0.50 - 0.38 * value if self.spring else 0.88 - 0.76 * value
        y = face.top() + face.height() * pos
        painter.setPen(QPen(QColor("#e5ad69"), 2))
        painter.drawLine(QPointF(face.left() + 4, y), QPointF(face.right() - 4, y))
        painter.setPen(QColor("#907153"))
        for offset in (10, 44, 78):
            painter.drawLine(40, 19 + offset, 43, 19 + offset)
        painter.setFont(QFont("Segoe UI", 8, QFont.Bold))
        painter.setPen(QColor("#ead5b8"))
        painter.drawText(QRectF(0, 0, 44, 15), Qt.AlignCenter, label)
        painter.setFont(QFont("Consolas", 8, QFont.Bold))
        painter.setPen(QColor("#fabc7d"))
        percent = round(value * 100)
        readout = f"{percent:+d}%" if self.spring and percent else f"{percent}%"
        painter.drawText(QRectF(0, 111, 44, 18), Qt.AlignCenter, readout)
