"""Visual materials and controls shared by the NovaSynth editor pages."""

from dataclasses import dataclass
from math import cos, radians, sin
from pathlib import Path

from PySide6.QtCore import QPointF, QRectF, QSettings, QSize, Qt
from PySide6.QtGui import QColor, QIcon, QPainter, QPen, QPixmap
from PySide6.QtWidgets import QDial, QWidget

from core.paths import get_resource_path

_MATERIALS = get_resource_path("assets", "novasynth")
SKIN_SETTING = "NovaSynth/appearance"


@dataclass(frozen=True)
class SynthSkin:
    name: str
    folder: str
    base: str
    panel: str
    inset: str
    border: str
    text: str
    muted: str
    accent: str
    lit_text: str
    cabinet: str
    heading_font: str

    def asset(self, name: str) -> Path:
        return _MATERIALS / self.folder / f"{name}.png"

    def pixmap(self, name: str) -> QPixmap:
        return QPixmap(str(self.asset(name)))

    def image_rule(self, name: str) -> str:
        return f'image: url("{self.asset(name).as_posix()}");'

    def surface(self, name: str, edge: int = 5, cut: int = 17) -> str:
        return (
            f'border: {edge}px solid transparent; '
            f'border-image: url("{self.asset(name).as_posix()}") {cut} {cut} {cut} {cut} stretch stretch;'
        )

    def apply_icons(self, buttons) -> None:
        for button in buttons:
            glyph = button.property("synthGlyph")
            if glyph:
                button.setIcon(QIcon(str(self.asset(f"glyph-{glyph}"))))
                button.setIconSize(QSize(13, 13))

    def stylesheet(self) -> str:
        artwork_by_role = (
            "preset-save", "preset-import", "preset-export", "theme", "mute", "solo",
            "delete", "add", "duplicate", "fx-bypass",
        )
        compact_roles = {"mute", "solo", "delete", "fx-bypass"}
        button_art = "\n".join(
            f'QPushButton[synthArt="{name}"] {{ {self.surface(name, 5 if name in compact_roles else 7)} }}'
            for name in artwork_by_role
        )
        compact_checked = ', '.join(f'QPushButton[synthArt="{role}"]:checked' for role in ("mute", "solo"))
        pressable = ', '.join(
            f'QPushButton[synthArt="{role}"]:pressed'
            for role in ("add", "duplicate", "preset-import", "preset-export", "theme", "fx-bypass")
        )
        textured_panel = (
            f'{self.surface("panel-rim", 6, 23)} background-color: {self.panel}; '
            f'background-image: url("{self.asset("plate-grain").as_posix()}"); '
            'background-repeat: repeat; background-clip: padding;'
        )
        return f"""
            QLabel {{ color: {self.text}; background: transparent; }}
            QLabel#synth_title {{ font-family: '{self.heading_font}'; font-size: 30px; font-weight: 700; }}
            QLabel#synth_brand {{ color: {self.accent}; font-family: '{self.heading_font}';
                                  font-size: 13px; font-weight: 700; }}
            QLabel#synth_caption {{ color: {self.muted}; font-size: 11px; }}
            QLabel#synth_label {{ color: {self.muted}; font-size: 10px; font-weight: 700; }}
            QLabel#synth_readout, QLabel#fx_title {{ font-size: 12px; font-weight: 700; }}
            QLabel#synth_number {{ {self.surface("readout", 4)} font-size: 11px; font-weight: 700; padding: 0px 3px; }}
            QLabel#fx_value {{ color: {self.accent}; font-size: 11px; font-weight: 700; }}
            QFrame#synth_header, QFrame#synth_output, QFrame#native_plugin_preset_bar {{ {self.surface("action", 6)} }}
            QFrame#synth_fx_card {{ {textured_panel} }}
            QFrame#header_layer_bar, QFrame#synth_layer_card {{ {self.surface("readout", 5)} }}
            QFrame#synth_layer_card[selected="true"] {{ {self.surface("route", 5)} }}
            QFrame#synth_screen_bezel {{ {self.surface("bezel", 8, 23)} }}
            QFrame#synth_graph_bezel, QFrame#synth_keybed {{ {self.surface("bezel", 5, 23)} }}
            QGroupBox#synth_layers, QGroupBox#synth_controls {{
                {textured_panel} margin-top: 16px;
                color: {self.text}; font-family: '{self.heading_font}'; font-size: 12px; font-weight: 700;
            }}
            QGroupBox::title {{ subcontrol-origin: margin; left: 10px; padding: 0 5px; color: {self.text}; }}
            QScrollArea#synth_layer_scroll, QWidget#synth_layer_list {{ background-color: transparent; border: none; }}
            QWidget#synth_layer_scroll_viewport {{ background-color: transparent; }}
            QPushButton {{ {self.surface("action")} color: {self.text}; padding: 1px 5px;
                           font-size: 12px; font-weight: 700; }}
            {button_art}
            QPushButton[synthCompact="true"] {{ padding: 0; font-size: 11px; }}
            QPushButton::menu-indicator {{ image: none; }}
            QPushButton:hover, QPushButton:focus, QComboBox:hover, QComboBox:focus {{ color: {self.accent}; }}
            QPushButton:focus, QComboBox:focus, QCheckBox:focus {{ text-decoration: underline; }}
            QPushButton:pressed, {pressable} {{ {self.surface("action-down")} }}
            QPushButton[synthArt="preset-save"]:pressed {{ {self.surface("preset-save-down", 7)} }}
            {compact_checked} {{ {self.surface("switch-active")} color: {self.lit_text}; }}
            QPushButton[synthArt="fx-bypass"]:checked {{ {self.surface("fx-active")} color: {self.lit_text}; }}
            QPushButton:disabled, QComboBox:disabled {{ color: {self.muted}; }}
            QComboBox {{ {self.surface("dropdown")} color: {self.text}; padding: 1px 13px 1px 3px;
                         font-size: 11px; font-weight: 600; }}
            QComboBox[synthCompact="true"] {{ padding-right: 4px; }}
            QComboBox[synthArt="route"], QComboBox:on {{ {self.surface("route")} }}
            QComboBox::drop-down {{ subcontrol-origin: padding; subcontrol-position: right;
                                    width: 14px; border: 0; background: transparent; }}
            QComboBox::down-arrow {{ {self.image_rule("glyph-down")} width: 11px; height: 11px; }}
            QComboBox QAbstractItemView, QMenu {{ color: {self.text}; background-color: {self.inset};
                                                  selection-color: {self.text}; selection-background-color: {self.panel}; }}
            QMenu::item {{ padding: 4px 20px; }}
            QMenu::item:selected {{ color: {self.accent}; background: {self.panel}; }}
            QCheckBox {{ color: {self.text}; font-size: 11px; spacing: 6px; }}
            QCheckBox::indicator {{ {self.surface("mute", 3, 13)} width: 13px; height: 13px; }}
            QCheckBox::indicator:checked {{ {self.surface("switch-active", 3, 13)} {self.image_rule("glyph-check")} }}
            QTabWidget::pane {{ border: 0; background: transparent; }}
            QTabBar::tab {{ {self.surface("tab-idle", 7)} color: {self.text}; padding: 2px 12px;
                            margin-right: 3px; min-width: 54px; font-size: 13px;
                            font-family: '{self.heading_font}'; font-weight: 700; }}
            QTabBar::tab:selected {{ {self.surface("tab-selected", 7)} color: {self.lit_text}; }}
            QTabBar::tab:hover:!selected {{ color: {self.accent}; }}
            QTabBar::tab:focus {{ text-decoration: underline; }}
        """


SKINS = {
    "walnut": SynthSkin("Noyer", "noyer", "#1c1410", "#392b1d", "#1a130e", "#836344",
                        "#ffedcb", "#d3c3aa", "#ffc174", "#2c1807", "cabinet", "Georgia"),
    "aluminum": SynthSkin("Aluminium", "aluminium", "#161719", "#32383e", "#101518", "#929ca4",
                          "#eef5f9", "#c1d0da", "#92eff0", "#effeff", "rail", "Segoe UI"),
}


def skin_settings():
    return QSettings("NovaDAW", "NovaDAW")


class SynthFaceplate(QWidget):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.setAttribute(Qt.WA_StyledBackground, False)
        self.set_skin(SKINS["walnut"])

    def set_skin(self, skin):
        self._skin = skin
        self._cabinet = skin.pixmap(skin.cabinet)
        self._grain = skin.pixmap("plate-grain")
        self._screw = skin.pixmap("screw")
        self.update()

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.SmoothPixmapTransform)
        w, h = self.width(), self.height()
        painter.fillRect(self.rect(), QColor(self._skin.base))
        painter.drawTiledPixmap(self.rect(), self._grain)
        if not self._cabinet.isNull():
            self._draw_cabinet(painter, w, h)

        for index, y in enumerate((12, 132, h - 86, h - 12)):
            for side, x in enumerate((12, w - 12)):
                painter.save()
                painter.translate(x, y)
                painter.rotate((index * 37 + side * 61) % 180)
                painter.drawPixmap(QRectF(-7, -7, 14, 14), self._screw, QRectF(self._screw.rect()))
                painter.restore()

    def _draw_cabinet(self, painter, width, height):
        # Fit the rim around the tiled photograph without stretching its grain or corners.
        image = self._cabinet
        side = 34 if self._skin.folder == "noyer" else 24
        source_x = (0, side, image.width() - side, image.width())
        source_y = (0, 20, image.height() - 20, image.height())
        target_x = (0, 20, width - 20, width)
        target_y = (0, 9, height - 9, height)
        for row in range(3):
            for col in range(3):
                if row == col == 1:
                    continue
                source = QRectF(source_x[col], source_y[row], source_x[col + 1] - source_x[col], source_y[row + 1] - source_y[row])
                target = QRectF(target_x[col], target_y[row], target_x[col + 1] - target_x[col], target_y[row + 1] - target_y[row])
                painter.drawPixmap(target, image, source)


class SynthKnob(QDial):
    """A rotary readout with a vertical drag and Qt's standard keyboard steps."""

    def __init__(self, label, size=40, parent=None):
        super().__init__(parent)
        self.setFixedSize(size, size)
        self.setFocusPolicy(Qt.StrongFocus)
        self.setAccessibleName(label)
        self.setToolTip(f"{label} · Glisser verticalement. Maj pour un réglage fin.")
        self.set_skin(SKINS["walnut"])
        self._drag_y = 0.0
        self._drag_value = 0.0
        self.setCursor(Qt.SizeVerCursor)

    def set_skin(self, skin):
        self._skin = skin
        self._knob_base = skin.pixmap("knob-base")
        self._knob_cap = skin.pixmap("knob-cap")
        self.update()

    def mousePressEvent(self, event):
        if event.button() == Qt.LeftButton:
            self.setFocus(Qt.MouseFocusReason)
            self._drag_y = event.position().y()
            self._drag_value = self.value()
            self.setSliderDown(True)
            event.accept()
        else:
            event.ignore()

    def mouseMoveEvent(self, event):
        if not self.isSliderDown():
            event.ignore()
            return
        y = event.position().y()
        span = self.maximum() - self.minimum()
        speed = 760 if event.modifiers() & Qt.ShiftModifier else 150
        self._drag_value += (self._drag_y - y) * span / speed
        self._drag_value = min(self.maximum(), max(self.minimum(), self._drag_value))
        self._drag_y = y
        self.setValue(round(self._drag_value))
        event.accept()

    def mouseReleaseEvent(self, event):
        if event.button() == Qt.LeftButton:
            self.setSliderDown(False)
            event.accept()
        else:
            event.ignore()

    def wheelEvent(self, event):
        if self.hasFocus():
            super().wheelEvent(event)
        else:
            event.ignore()

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing)
        painter.setRenderHint(QPainter.SmoothPixmapTransform)
        skin = self._skin
        center = QPointF(self.width() * 0.5, self.height() * 0.5)
        radius = self.width() * 0.385
        position = (self.value() - self.minimum()) / max(1, self.maximum() - self.minimum())
        accent = QColor(skin.accent if self.isEnabled() else skin.border)

        def point(angle, distance):
            return center + QPointF(distance * cos(radians(angle)), distance * sin(radians(angle)))

        for tick in range(11):
            angle = 135 + 27 * tick
            color = accent if tick / 10 <= position else QColor(skin.muted).darker(150)
            painter.setPen(QPen(color, 1.1))
            painter.drawLine(point(angle, radius + self.width() * 0.045),
                             point(angle, radius + self.width() * (0.10 if tick % 5 == 0 else 0.079)))

        painter.save()
        painter.translate(center)
        if not self.isEnabled():
            painter.setOpacity(0.45)
        base_rect = QRectF(-radius, -radius, 2 * radius, 2 * radius)
        painter.setPen(Qt.NoPen)
        painter.setBrush(QColor(0, 0, 0, 155))
        painter.drawEllipse(base_rect.translated(0, 1.5))
        painter.drawPixmap(base_rect, self._knob_base, QRectF(self._knob_base.rect()))
        painter.rotate(-135 + 270 * position)
        cap_radius = radius * 0.76
        cap_rect = QRectF(-cap_radius, -cap_radius, 2 * cap_radius, 2 * cap_radius)
        painter.drawPixmap(cap_rect, self._knob_cap, QRectF(self._knob_cap.rect()))
        painter.restore()
        if self.hasFocus():
            painter.setPen(QPen(accent, 1, Qt.DotLine))
            painter.setBrush(Qt.NoBrush)
            painter.drawEllipse(center, radius + 2.5, radius + 2.5)
