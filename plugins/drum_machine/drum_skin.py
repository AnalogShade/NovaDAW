"""Photographic controls and click regions for the Nova Drums faceplate."""
from dataclasses import dataclass
from pathlib import Path

import numpy as np
from PySide6.QtCore import QPointF, QRect, QRectF, QSize, Qt, QTimer, Signal
from PySide6.QtGui import (
    QColor, QFont, QPainter, QPainterPath, QPen, QPixmap, QRadialGradient, QTransform,
)
from PySide6.QtWidgets import (
    QCheckBox, QComboBox, QLabel, QPushButton, QSlider, QStyle, QStyleOptionSlider, QWidget,
)

from core.paths import get_resource_path
from plugins.drum_machine.drum_plugin import DrumPad


ART_DIR = get_resource_path("assets", "nova_drums")
FACE_SIZE = QSize(1536, 1024)
KIT_RECT = QRect(14, 96, 1048, 749)
IVORY = "#f1e5ce"
CYAN = "#74e2fa"


def art(name: str) -> QPixmap:
    return QPixmap(str(ART_DIR / f"{name}.png"))


def engraved_font(size: float, bold: bool = False) -> QFont:
    font = QFont("Georgia")
    font.setPixelSize(max(1, round(size)))
    font.setBold(bold)
    return font


def scale_art(widget: QWidget) -> QPainter:
    painter = QPainter(widget)
    painter.setRenderHints(QPainter.Antialiasing | QPainter.SmoothPixmapTransform)
    return painter


def draw_focus(painter: QPainter, rect: QRectF, radius: float = 4):
    painter.setBrush(Qt.NoBrush)
    painter.setPen(QPen(QColor(CYAN), 1.25))
    painter.drawRoundedRect(rect, radius, radius)


@dataclass(frozen=True)
class PadArtwork:
    name: str
    chip: QRect
    arrow_x: int
    surface: tuple[tuple[int, int], ...]

    def hit_path(self) -> QPainterPath:
        path = QPainterPath(QPointF(*self.surface[0]))
        for x, y in self.surface[1:]:
            path.lineTo(x, y)
        path.closeSubpath()
        return path


# Coordinates in the original faceplate image. Each cymbal and drum uses its visible
# silhouette. The two cymbals of the hi-hat provide separate upper and lower targets.
PAD_ARTWORK = {
    "crash": PadArtwork("Crash", QRect(194, 140, 139, 46), 293, (
        (146, 203), (155, 187), (186, 175), (229, 169), (278, 171), (325, 184),
        (370, 200), (399, 219), (414, 233), (411, 246), (379, 260), (338, 268),
        (295, 267), (250, 260), (207, 247), (171, 230), (151, 215),
    )),
    "ride": PadArtwork("Ride", QRect(891, 146, 124, 45), 975, (
        (781, 267), (789, 246), (810, 228), (840, 211), (884, 198), (922, 189),
        (961, 186), (1010, 190), (1059, 200), (1059, 291), (1034, 304),
        (996, 315), (949, 321), (900, 320), (854, 313), (814, 301), (792, 285),
    )),
    "tom_h": PadArtwork("Tom aigu", QRect(426, 201, 152, 46), 536, (
        (389, 282), (404, 269), (435, 260), (470, 257), (510, 263), (541, 274),
        (558, 289), (566, 307), (556, 389), (542, 414), (519, 426), (478, 433),
        (437, 430), (407, 418), (381, 398), (376, 377),
    )),
    "tom_m": PadArtwork("Tom médium", QRect(602, 198, 189, 47), 750, (
        (594, 282), (611, 269), (642, 258), (678, 255), (720, 258), (754, 270),
        (775, 287), (783, 303), (777, 405), (763, 426), (738, 437), (699, 442),
        (657, 440), (620, 430), (600, 413),
    )),
    "hihat_o": PadArtwork("HH ouvert", QRect(179, 313, 149, 44), 288, (
        (22, 338), (32, 330), (60, 321), (91, 317), (139, 315), (184, 318),
        (220, 325), (244, 334), (251, 342), (240, 350), (216, 355), (181, 359),
        (147, 362), (108, 362), (74, 359), (41, 352), (22, 344),
    )),
    "hihat_c": PadArtwork("HH fermé", QRect(179, 358, 149, 44), 288, (
        (24, 355), (41, 352), (74, 359), (108, 362), (147, 362), (181, 359),
        (216, 355), (240, 350), (251, 355), (249, 364), (232, 372), (204, 379),
        (170, 383), (132, 384), (100, 382), (58, 376), (36, 370), (23, 362),
    )),
    "tom_l": PadArtwork("Tom grave", QRect(837, 398, 167, 45), 962, (
        (756, 447), (773, 430), (812, 419), (855, 413), (903, 413), (948, 419),
        (981, 429), (1001, 447), (1006, 468), (998, 643), (961, 679),
        (927, 688), (879, 695), (833, 689), (788, 671), (753, 647),
    )),
    "snare": PadArtwork("Snare", QRect(169, 502, 138, 45), 265, (
        (188, 457), (205, 443), (241, 431), (279, 426), (329, 428), (375, 436),
        (404, 449), (416, 463), (419, 485), (413, 534), (398, 560), (377, 576),
        (343, 590), (301, 594), (255, 587), (212, 576), (188, 555), (180, 528),
    )),
    "kick": PadArtwork("Kick", QRect(493, 562, 166, 70), 605, (
        (436, 520), (456, 493), (497, 461), (539, 445), (578, 443), (619, 450),
        (662, 469), (697, 495), (720, 528), (741, 570), (753, 617), (757, 664),
        (747, 711), (724, 754), (691, 790), (642, 814), (602, 824), (551, 825),
        (503, 816), (464, 794), (433, 767), (412, 728), (398, 687), (394, 645),
        (399, 602), (413, 553),
    )),
}


class SampleArrow(QPushButton):
    """A separate keyboard-accessible target over the photographed chevron."""

    def __init__(self, pad_name: str, parent: QWidget):
        super().__init__("▾", parent)
        self.setAccessibleName(f"Choisir un échantillon pour {pad_name}")
        self.setToolTip(self.accessibleName())
        self.setCursor(Qt.PointingHandCursor)
        self.setAutoDefault(False)
        self.setAttribute(Qt.WA_Hover)

    def paintEvent(self, event):
        painter = scale_art(self)
        area = QRectF(self.rect()).adjusted(1, 1, -1, -1)
        if self.underMouse() or self.isDown():
            painter.setPen(Qt.NoPen)
            painter.setBrush(QColor(175, 229, 239, 35 if self.isDown() else 22))
            painter.drawRoundedRect(area, 3, 3)
        if self.hasFocus():
            draw_focus(painter, area, 3)


class PadButton(QPushButton):
    menu_requested = Signal(object, object)

    def __init__(self, pad: DrumPad, artwork: PadArtwork, parent: QWidget):
        super().__init__(artwork.name, parent)
        self.pad = pad
        self.artwork = artwork
        self._normal = art(f"pad-{pad.pad_id}")
        self._kick_selected = art("pad-kick-selected") if pad.pad_id == "kick" else None
        self._selected = False
        self.setCursor(Qt.PointingHandCursor)
        self.setAutoDefault(False)
        self.setAttribute(Qt.WA_Hover)
        self.btn_arrow = SampleArrow(artwork.name, self)
        self.btn_arrow.clicked.connect(lambda: self.menu_requested.emit(self.pad, self.btn_arrow))
        self._flash = QTimer(self, singleShot=True, interval=120)
        self._flash.timeout.connect(self.update)
        self.refresh()

    @property
    def name_with_note(self) -> str:
        return f"{self.text()} · GM {self.pad.midi_pitches[0]}"

    def resizeEvent(self, event):
        chip = self.artwork.chip
        split = round(self.width() * (self.artwork.arrow_x - chip.x()) / chip.width())
        if self.pad.pad_id == "kick":
            self.btn_arrow.setGeometry(
                split, round(self.height() * 0.16),
                round(self.width() * 0.24), round(self.height() * 0.62),
            )
        else:
            self.btn_arrow.setGeometry(split, 0, self.width() - split, self.height())
        super().resizeEvent(event)

    def set_selected(self, selected: bool):
        if self._selected != selected:
            self._selected = selected
            self.update()

    def flash(self):
        self._flash.start()
        self.update()

    def refresh(self):
        self.setAccessibleName(f"Jouer {self.name_with_note}")
        self.setToolTip(f"{self.name_with_note}\nÉchantillon actif : {self.pad.sample_filename}")
        self.update()

    def paintEvent(self, event):
        painter = scale_art(self)
        kick_lit = self._kick_selected is not None and self._selected
        painter.drawPixmap(self.rect(), self._kick_selected if kick_lit else self._normal)
        border = QRectF(self.rect()).adjusted(2, 2, -2, -3)
        if self.pad.pad_id == "kick":
            border = QRectF(self.width() * 0.08, self.height() * 0.17,
                            self.width() * 0.84, self.height() * 0.57)
        if self._flash.isActive() or self.isDown() or self.underMouse():
            wash = QColor(116, 226, 250, 65 if self._flash.isActive() else 24)
            painter.setPen(Qt.NoPen)
            painter.setBrush(wash)
            painter.drawRoundedRect(border, 4, 4)
        if self.hasFocus() or (self._selected and not kick_lit):
            draw_focus(painter, border)
        if self.pad.muted or self.pad.soloed:
            painter.setPen(Qt.NoPen)
            painter.setBrush(QColor("#eda17a" if self.pad.muted else "#ffd27b"))
            painter.drawEllipse(border.topLeft() + QPointF(6, 6), 2.4, 2.4)


class DrumKit(QWidget):
    """Routes clicks on the photograph to the same buttons as the pad labels."""

    def __init__(self, pads: list[DrumPad], parent=None):
        super().__init__(parent)
        self.setMouseTracking(True)
        self.setAccessibleName("Kit de batterie acoustique")
        self.pad_buttons = {}
        self._hit_paths = {}
        self._selected_id = None
        self._transform = QTransform()
        self._inverse = QTransform()
        pads_by_id = {pad.pad_id: pad for pad in pads}
        for pad_id, artwork in PAD_ARTWORK.items():
            pad = pads_by_id.get(pad_id)
            if pad is not None:
                self.pad_buttons[pad_id] = PadButton(pad, artwork, self)
                self._hit_paths[pad_id] = artwork.hit_path()
        self._kick_rim = QPainterPath(QPointF(452, 522))
        self._kick_rim.cubicTo(485, 488, 532, 468, 578, 469)
        self._kick_rim.cubicTo(625, 465, 671, 488, 700, 514)

    def resizeEvent(self, event):
        sx = self.width() / KIT_RECT.width()
        sy = self.height() / KIT_RECT.height()
        self._transform = QTransform(sx, 0, 0, sy, -KIT_RECT.x() * sx, -KIT_RECT.y() * sy)
        self._inverse = self._transform.inverted()[0]
        for button in self.pad_buttons.values():
            button.setGeometry(self._transform.mapRect(button.artwork.chip))
        super().resizeEvent(event)

    def select_pad(self, pad_id: str):
        self._selected_id = pad_id
        for button in self.pad_buttons.values():
            button.set_selected(button.pad.pad_id == pad_id)
        self.update()

    def _button_at(self, position: QPointF):
        point = self._inverse.map(position)
        for pad_id, path in self._hit_paths.items():
            if path.contains(point):
                return self.pad_buttons[pad_id]
        return None

    def mouseMoveEvent(self, event):
        self.setCursor(Qt.PointingHandCursor if self._button_at(event.position()) else Qt.ArrowCursor)

    def mousePressEvent(self, event):
        if event.button() == Qt.LeftButton:
            button = self._button_at(event.position())
            if button is not None:
                button.setFocus(Qt.MouseFocusReason)
                button.click()
                event.accept()
                return
        super().mousePressEvent(event)

    def paintEvent(self, event):
        if self._selected_id != "kick":
            return
        painter = scale_art(self)
        painter.setTransform(self._transform)
        for width, alpha in ((9, 30), (5, 90), (2.2, 235)):
            pen = QPen(QColor(112, 224, 247, alpha), width)
            pen.setCapStyle(Qt.RoundCap)
            painter.setPen(pen)
            painter.drawPath(self._kick_rim)


class DrumButton(QPushButton):
    def __init__(self, text: str, asset_name: str, lamp: str | None = None, parent=None):
        super().__init__(text, parent)
        self._art = art(asset_name)
        self._lamp = lamp
        self.setAutoDefault(False)
        self.setCursor(Qt.PointingHandCursor)
        self.setAttribute(Qt.WA_Hover)

    def paintEvent(self, event):
        painter = scale_art(self)
        painter.setWindow(self._art.rect())
        painter.drawPixmap(0, 0, self._art)
        if self._lamp and self.isChecked():
            center = QPointF(self._art.width() * 0.50, self._art.height() * 0.65)
            light = QRadialGradient(center, 11)
            color = QColor(self._lamp)
            light.setColorAt(0, QColor("#fff5d8"))
            light.setColorAt(0.49, color)
            color.setAlpha(0)
            light.setColorAt(1, color)
            painter.setPen(Qt.NoPen)
            painter.setBrush(light)
            painter.drawEllipse(center, 11, 11)
        inside = QRectF(self._art.rect()).adjusted(7, 7, -7, -12)
        if not self.isEnabled() or self.isDown() or self.underMouse():
            painter.setPen(Qt.NoPen)
            if not self.isEnabled():
                painter.setBrush(QColor(13, 11, 10, 102))
            elif self.isDown():
                painter.setBrush(QColor(10, 7, 5, 88))
            else:
                painter.setBrush(QColor(255, 231, 193, 20))
            painter.drawRoundedRect(inside, 5, 5)
        if self.hasFocus():
            draw_focus(painter, inside, 5)


class DrumCombo(QComboBox):
    def __init__(self, asset_name: str, accessible_name: str, parent=None):
        super().__init__(parent)
        self._art = art(asset_name)
        self.setAccessibleName(accessible_name)
        self.setCursor(Qt.PointingHandCursor)
        self.currentTextChanged.connect(self.setToolTip)

    def paintEvent(self, event):
        painter = scale_art(self)
        height = self._art.height()
        width = max(1, round(self.width() * height / self.height()))
        painter.setWindow(0, 0, width, height)

        # Give the original frame and chevron a fixed width, stretching only the center.
        sides = 42
        source_width = self._art.width()
        for source_x, source_w, x, w in (
            (0, sides, 0, sides),
            (sides, source_width - 2 * sides, sides, width - 2 * sides),
            (source_width - sides, sides, width - sides, sides),
        ):
            painter.drawPixmap(QRect(x, 0, w, height), self._art, QRect(source_x, 0, source_w, height))

        painter.setFont(engraved_font(22))
        painter.setPen(QColor(IVORY))
        text_area = QRect(23, 0, width - 64, height - 3)
        text = self.currentText().removesuffix(" (Défaut)")
        painter.drawText(text_area, Qt.AlignVCenter, painter.fontMetrics().elidedText(
            text, Qt.ElideRight, text_area.width()
        ))
        if self.hasFocus():
            draw_focus(painter, QRectF(6, 5, width - 12, height - 14), 7)


class DrumFader(QSlider):
    def __init__(self, rail: str, name: str, low: int, high: int, parent=None):
        super().__init__(Qt.Horizontal, parent)
        self._rail = art(f"fader-{rail}")
        self._cap = art("fader-cap")
        self.setRange(low, high)
        self.setAccessibleName(name)
        self.setCursor(Qt.SizeHorCursor)
        self._handle_width = 0

    def resizeEvent(self, event):
        # Qt uses the same handle width for dragging and the painted hardware cap.
        width = max(1, round(self._cap.width() * self.height() / self._rail.height()))
        if width != self._handle_width:
            self._handle_width = width
            self.setStyleSheet(f"""
                QSlider::groove:horizontal {{ height: 5px; margin: 0; background: transparent; }}
                QSlider::handle:horizontal {{ width: {width}px; margin: -9px 0; background: transparent; }}
            """)
        super().resizeEvent(event)

    def paintEvent(self, event):
        option = QStyleOptionSlider()
        self.initStyleOption(option)
        handle = self.style().subControlRect(QStyle.CC_Slider, option, QStyle.SC_SliderHandle, self)
        scale = self.height() / self._rail.height()
        cap_width, cap_height = self._cap.width() * scale, self._cap.height() * scale
        cap_rect = QRectF(handle.center().x() - cap_width / 2, (self.height() - cap_height) / 2,
                          cap_width, cap_height)

        painter = scale_art(self)
        painter.drawPixmap(self.rect(), self._rail)
        shape = QPainterPath()
        shape.addRoundedRect(cap_rect, 3 * scale, 3 * scale)
        painter.setPen(Qt.NoPen)
        painter.setBrush(QColor(0, 0, 0, 145))
        painter.drawRoundedRect(cap_rect.translated(scale, 2.5 * scale), 3 * scale, 3 * scale)
        painter.save()
        painter.setClipPath(shape)
        painter.drawPixmap(cap_rect, self._cap, QRectF(self._cap.rect()))
        painter.restore()
        if self.hasFocus():
            draw_focus(painter, cap_rect.adjusted(-1, -1, 1, 1), 3 * scale)


class DrumReverbSwitch(QCheckBox):
    def __init__(self, parent=None):
        super().__init__("Activer", parent)
        self._on = art("reverb-on")
        self._off = art("reverb-off")
        self.setAccessibleName("Activer la réverbération stéréo")
        self.setCursor(Qt.PointingHandCursor)

    def hitButton(self, point):
        return self.rect().contains(point)

    def paintEvent(self, event):
        painter = scale_art(self)
        painter.drawPixmap(self.rect(), self._on if self.isChecked() else self._off)
        if self.hasFocus():
            draw_focus(painter, QRectF(self.rect()).adjusted(2, 2, -2, -3), 4)


class RamDisplay(QLabel):
    def __init__(self, parent=None):
        super().__init__(parent)
        self._leds = art("ram")
        self._counts = None

    def set_status(self, ready: int, total: int):
        counts = (ready, total)
        if counts != self._counts:
            self._counts = counts
            self.setText(f"RAM {ready}/{total}")
            self.setToolTip(f"Cache RAM : {ready}/{total} échantillons prêts")
            self.update()

    def paintEvent(self, event):
        painter = scale_art(self)
        painter.setWindow(0, 0, 104, 55)
        painter.setFont(engraved_font(19))
        painter.setPen(QColor(IVORY))
        painter.drawText(QRect(0, 0, 104, 23), Qt.AlignCenter, self.text())
        painter.drawPixmap(0, 21, self._leds)
        if self._counts:
            ready, total = self._counts
            if total and ready < total:
                x = 10 + round(83 * ready / total)
                painter.fillRect(QRect(x, 27, 93 - x, 21), QColor(17, 14, 12, 222))


class WaveformDisplay(QWidget):
    def __init__(self, parent=None):
        super().__init__(parent)
        self._screen = art("waveform")
        self.audio_data = None
        self._peaks = None
        self.setAccessibleName("Forme d’onde de l’échantillon")

    def set_audio_data(self, data: np.ndarray | None):
        self.audio_data = data
        self._peaks = None
        if data is not None and len(data):
            mono = data[:, 0] if data.ndim > 1 else data
            starts = np.linspace(0, len(mono), min(len(mono), 401) + 1, dtype=np.intp)[:-1]
            self._peaks = (np.minimum.reduceat(mono, starts), np.maximum.reduceat(mono, starts))
        self.update()

    def paintEvent(self, event):
        painter = scale_art(self)
        painter.setWindow(self._screen.rect())
        painter.drawPixmap(0, 0, self._screen)
        if self._peaks is None:
            painter.setPen(QColor("#96b5b9"))
            painter.setFont(engraved_font(18))
            painter.drawText(self._screen.rect(), Qt.AlignCenter, "Aucun échantillon audio")
            return

        low, high = self._peaks
        middle = 72.5
        path = QPainterPath()
        painter.setPen(QPen(QColor(71, 192, 214, 93), 1))
        painter.drawLine(QPointF(11, middle), QPointF(414, middle))
        for index, (bottom, top) in enumerate(zip(low, high)):
            x = 11 + index * 403 / max(1, len(low) - 1)
            path.moveTo(x, middle - 59 * top)
            path.lineTo(x, middle - 59 * bottom + 0.3)
        painter.setClipRect(QRectF(10, 9, 406, 127))
        painter.strokePath(path, QPen(QColor(36, 192, 228, 55), 4))
        painter.strokePath(path, QPen(QColor(CYAN), 1.25))
