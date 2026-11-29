"""
ui/virtual_keyboard.py - Clavier Musical Virtuel (Musical Typing) type Logic Pro / GarageBand / Ableton
Permet de jouer des notes MIDI en temps réel directement avec les touches du clavier d'ordinateur
(lettres A-K, W-O, etc.) avec visualisation en direct, réglage d'octave et de vélocité.
Activé et désactivé par le raccourci global Ctrl+K.
"""
import sys
import threading
from typing import Optional, Dict, Set
from PySide6.QtWidgets import (
    QDialog, QWidget, QVBoxLayout, QHBoxLayout, QLabel, QMenu,
    QLineEdit, QTextEdit, QPlainTextEdit, QSpinBox, QDoubleSpinBox
)
from PySide6.QtCore import Qt, Signal, QObject, QEvent, QRectF
from PySide6.QtGui import QPainter, QColor, QEventPoint, QFont, QKeySequence, QShortcut

from core.audio_engine import AudioEngine
from core.project import Track
from ui.virtual_keyboard_skin import KeyboardButton, KeyboardMaterials, KeyboardWheel, TrackLabel, shade


# Noms des notes pour affichage
NOTE_NAMES = ["C", "C#", "D", "D#", "E", "F", "F#", "G", "G#", "A", "A#", "B"]


def pitch_to_name(pitch: int) -> str:
    octave = (pitch // 12) - 1
    name = NOTE_NAMES[pitch % 12]
    return f"{name}{octave}"


def win_vk_to_qt_key(vk: int) -> int:
    """Convertit un code de touche virtuelle Windows (VK_*) en code Qt.Key équivalent."""
    # Lettres A-Z
    if 0x41 <= vk <= 0x5A:
        return vk
    # Chiffres 0-9
    if 0x30 <= vk <= 0x39:
        return vk
    vk_map = {
        0xBA: Qt.Key_Semicolon,    # VK_OEM_1 (;:)
        0xDE: Qt.Key_Apostrophe,   # VK_OEM_7 ('")
        0xDB: Qt.Key_BracketLeft,  # VK_OEM_4 ([{)
        0xDD: Qt.Key_BracketRight, # VK_OEM_6 (]})
        0xBC: Qt.Key_Comma,        # VK_OEM_COMMA (<,)
        0xBE: Qt.Key_Period,       # VK_OEM_PERIOD (>.)
        0xBF: Qt.Key_Slash,        # VK_OEM_2 (?/)
        0x26: Qt.Key_Up,           # VK_UP
        0x28: Qt.Key_Down,         # VK_DOWN
        0x25: Qt.Key_Left,         # VK_LEFT
        0x27: Qt.Key_Right,        # VK_RIGHT
        0x20: Qt.Key_Space,        # VK_SPACE
    }
    return vk_map.get(vk, vk)


def is_text_editing_widget(widget) -> bool:
    """Détecte si un widget est un champ de saisie de texte actif."""
    if widget is None:
        return False
    if isinstance(widget, (QLineEdit, QTextEdit, QPlainTextEdit, QSpinBox, QDoubleSpinBox)):
        return True
    if hasattr(widget, "isEditable") and callable(widget.isEditable) and widget.isEditable():
        return True
    return False


# Mappage des touches du clavier d'ordinateur vers l'offset en demi-tons par rapport à la note de base (C)
# Supporte à la fois les claviers QWERTY et AZERTY (ex: A/Q, W/Z)
KEY_NOTE_MAP: Dict[int, tuple[int, str]] = {
    # Octave inférieure (Home row)
    Qt.Key_A: (0, "A"),          # Do / C
    Qt.Key_Q: (0, "Q/A"),        # Do / C (AZERTY)
    Qt.Key_W: (1, "W"),          # Do# / C#
    Qt.Key_Z: (1, "Z/W"),        # Do# / C# (AZERTY)
    Qt.Key_S: (2, "S"),          # Ré / D
    Qt.Key_E: (3, "E"),          # Ré# / D#
    Qt.Key_D: (4, "D"),          # Mi / E
    Qt.Key_F: (5, "F"),          # Fa / F
    Qt.Key_T: (6, "T"),          # Fa# / F#
    Qt.Key_G: (7, "G"),          # Sol / G
    Qt.Key_Y: (8, "Y"),          # Sol# / G#
    Qt.Key_H: (9, "H"),          # La / A
    Qt.Key_U: (10, "U"),         # La# / A#
    Qt.Key_J: (11, "J"),         # Si / B
    # Octave supérieure
    Qt.Key_K: (12, "K"),         # Do / C (+1 oct)
    Qt.Key_O: (13, "O"),         # Do# / C# (+1 oct)
    Qt.Key_L: (14, "L"),         # Ré / D (+1 oct)
    Qt.Key_P: (15, "P"),         # Ré# / D# (+1 oct)
    Qt.Key_Semicolon: (16, ";"), # Mi / E (+1 oct)
    Qt.Key_M: (16, "M"),         # Mi / E (+1 oct AZERTY)
    Qt.Key_Colon: (16, ":"),
    Qt.Key_Apostrophe: (17, "'"),# Fa / F (+1 oct)
}


class VirtualPianoVisualWidget(QWidget):
    """
    Widget visuel interactif affichant le clavier de piano avec les lettres du clavier d'ordinateur.
    S'illumine en direct lorsqu'une touche est pressée et permet également de cliquer à la souris.
    """
    note_pressed = Signal(int)   # pitch
    note_released = Signal(int)  # pitch

    # Définition des touches affichées (17 touches : 10 blanches, 7 noires)
    # [(semitone_offset, is_black, key_label)]
    WHITE_KEYS_DEF = [
        (0, "A"),   # C
        (2, "S"),   # D
        (4, "D"),   # E
        (5, "F"),   # F
        (7, "G"),   # G
        (9, "H"),   # A
        (11, "J"),  # B
        (12, "K"),  # C+1
        (14, "L"),  # D+1
        (16, ";/M"),# E+1
    ]

    BLACK_KEYS_DEF = [
        (1, "W", 0),    # C# (après touche blanche index 0)
        (3, "E", 1),    # D# (après touche blanche index 1)
        (6, "T", 3),    # F# (après touche blanche index 3)
        (8, "Y", 4),    # G# (après touche blanche index 4)
        (10, "U", 5),   # A# (après touche blanche index 5)
        (13, "O", 7),   # C#+1 (après touche blanche index 7)
        (15, "P", 8),   # D#+1 (après touche blanche index 8)
    ]

    def __init__(self, parent=None, materials=None):
        super().__init__(parent)
        self.materials = materials or KeyboardMaterials()
        self.base_pitch = 48  # C3 par défaut
        self.active_pitches: Set[int] = set()
        self.mouse_active_pitch: Optional[int] = None
        self.touch_pitches: Dict[int, int] = {}
        self.setFixedHeight(140)
        self.setMinimumWidth(560)
        self.setMouseTracking(True)
        self.setAttribute(Qt.WA_AcceptTouchEvents)

    def set_base_pitch(self, pitch: int):
        self.base_pitch = int(pitch)
        self.update()

    def set_pitch_active(self, pitch: int, is_active: bool):
        if is_active:
            self.active_pitches.add(pitch)
        else:
            self.active_pitches.discard(pitch)
        self.update()

    def clear_active_pitches(self):
        self.active_pitches.clear()
        self.update()

    def _pointer_pitches(self):
        pitches = set(self.touch_pitches.values())
        if self.mouse_active_pitch is not None:
            pitches.add(self.mouse_active_pitch)
        return pitches

    def _sync_pointer_pitches(self, previous):
        current = self._pointer_pitches()
        if previous != current:
            self.update()
        for pitch in previous - current:
            self.note_released.emit(pitch)
        for pitch in current - previous:
            self.note_pressed.emit(pitch)

    def release_pointers(self):
        previous = self._pointer_pitches()
        self.mouse_active_pitch = None
        self.touch_pitches.clear()
        self._sync_pointer_pitches(previous)

    def event(self, event):
        kind = event.type()
        if kind in (QEvent.Type.TouchBegin, QEvent.Type.TouchUpdate, QEvent.Type.TouchEnd, QEvent.Type.TouchCancel):
            previous = self._pointer_pitches()
            if kind in (QEvent.Type.TouchEnd, QEvent.Type.TouchCancel):
                self.touch_pitches.clear()
            else:
                for point in event.points():
                    pitch = self._pitch_at_pos(point.position().x(), point.position().y())
                    if pitch is None or point.state() == QEventPoint.State.Released:
                        self.touch_pitches.pop(point.id(), None)
                    else:
                        self.touch_pitches[point.id()] = pitch
            self._sync_pointer_pitches(previous)
            return True
        if kind == QEvent.Type.UngrabMouse and self.mouse_active_pitch is not None:
            previous = self._pointer_pitches()
            self.mouse_active_pitch = None
            self._sync_pointer_pitches(previous)
        return super().event(event)

    def _get_key_geometries(self):
        w = self.width()
        h = self.height()
        num_white = len(self.WHITE_KEYS_DEF)
        white_w = w / num_white
        black_w = white_w * 0.62
        black_h = h * 0.60

        white_geoms = []
        for i, (offset, key_lbl) in enumerate(self.WHITE_KEYS_DEF):
            rx = i * white_w
            rect = QRectF(rx, 0, white_w, h)
            white_geoms.append((self.base_pitch + offset, key_lbl, rect))

        black_geoms = []
        for offset, key_lbl, w_idx in self.BLACK_KEYS_DEF:
            center_x = (w_idx + 1) * white_w
            rx = center_x - (black_w / 2.0)
            rect = QRectF(rx, 0, black_w, black_h)
            black_geoms.append((self.base_pitch + offset, key_lbl, rect))

        return white_geoms, black_geoms

    def _pitch_at_pos(self, x: float, y: float) -> Optional[int]:
        white_geoms, black_geoms = self._get_key_geometries()
        # Vérifier d'abord les touches noires (qui sont au premier plan)
        for pitch, _, rect in black_geoms:
            if rect.contains(x, y):
                return pitch
        for pitch, _, rect in white_geoms:
            if rect.contains(x, y):
                return pitch
        return None

    def mousePressEvent(self, event):
        if event.button() == Qt.LeftButton:
            previous = self._pointer_pitches()
            self.mouse_active_pitch = self._pitch_at_pos(event.position().x(), event.position().y())
            self._sync_pointer_pitches(previous)

    def mouseMoveEvent(self, event):
        if event.buttons() & Qt.LeftButton:
            previous = self._pointer_pitches()
            self.mouse_active_pitch = self._pitch_at_pos(event.position().x(), event.position().y())
            self._sync_pointer_pitches(previous)

    def mouseReleaseEvent(self, event):
        if event.button() == Qt.LeftButton:
            previous = self._pointer_pitches()
            self.mouse_active_pitch = None
            self._sync_pointer_pitches(previous)

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.setRenderHints(QPainter.Antialiasing | QPainter.SmoothPixmapTransform)
        painter.fillRect(self.rect(), QColor("#19110d"))
        white_geoms, black_geoms = self._get_key_geometries()
        active = self.active_pitches | self._pointer_pitches()
        for i, (pitch, label, rect) in enumerate(white_geoms):
            outer = rect.adjusted(0.6, 0, -0.6, -1)
            face = outer.adjusted(1, 2 if pitch in active else 0, -1, -6)
            painter.setPen(Qt.NoPen)
            painter.setBrush(QColor("#a78c63"))
            painter.drawRoundedRect(outer, 3, 3)
            self.materials.paint(painter, face, 0, 3, crop=(0.02 + (i * 0.13) % 0.62, 0.03, 0.31, 0.94))
            shade(painter, face, 3, ((0, "#9a312011"), (0.35, "#0b512900"), (0.92, "#30fff5d3"), (1, "#7afff5d3")))
            if pitch in active:
                shade(painter, face, 3, ((0.48, "#32d57d32"), (1, "#b6f79539")))
            self._draw_key_label(painter, face, label, pitch, black=False, active=pitch in active)

        painter.fillRect(QRectF(0, 0, self.width(), 4), QColor("#61292b"))
        for i, (pitch, label, rect) in enumerate(black_geoms):
            drop = 2 if pitch in active else 0
            outer = rect.adjusted(0, 0, 0, drop)
            painter.setPen(Qt.NoPen)
            painter.setBrush(QColor("#15100e"))
            painter.drawRoundedRect(outer.adjusted(-1, 0, 2, 4), 4, 4)
            painter.setBrush(QColor("#4a3930"))
            painter.drawRoundedRect(outer, 4, 4)
            face = outer.adjusted(3, 0, -3, -6)
            self.materials.paint(painter, face, 1, 3, crop=(0.04 + (i * 0.15) % 0.58, 0.02, 0.34, 0.94))
            shade(painter, face, 3, ((0, "#c419110b"), (0.42, "#20ac8965"), (1, "#362a1b10")))
            if pitch in active:
                shade(painter, face, 3, ((0.40, "#36c96826"), (1, "#a29c4825")))
            self._draw_key_label(painter, face, label, pitch, black=True, active=pitch in active)

    @staticmethod
    def _draw_key_label(painter, face, label, pitch, black, active):
        painter.setFont(QFont("Segoe UI", 10 if black else 12, QFont.Bold))
        painter.setPen(QColor(("#ffdb9d" if active else "#fff0d9") if black else "#322619"))
        painter.drawText(QRectF(face.x(), face.bottom() - 36, face.width(), 20), Qt.AlignCenter, label)
        painter.setFont(QFont("Segoe UI", 8, QFont.DemiBold))
        painter.setPen(QColor("#e3bf94" if black else "#65513a"))
        painter.drawText(QRectF(face.x(), face.bottom() - 16, face.width(), 14), Qt.AlignCenter, pitch_to_name(pitch))


class MusicalTypingEventFilter(QObject):
    """
    Filtre d'événements global pour capturer les frappes du clavier d'ordinateur
    lorsque le Clavier Musical Virtuel est actif, tout en laissant passer les saisies
    dans les champs texte (QLineEdit, etc.) et les raccourcis système (Ctrl+K).
    Fonctionne même lorsque la fenêtre du clavier virtuel n'a pas le focus (ex: focus sur un plugin).
    """
    def __init__(self, dialog: 'VirtualKeyboardDialog'):
        super().__init__()
        self.dialog = dialog
        self.active = False

    def is_musical_typing_key(self, key_code: int) -> bool:
        """Indique si la touche est une touche de note musicale ou de contrôle (octave, vélocité)."""
        if key_code in KEY_NOTE_MAP:
            return True
        if key_code in (
            Qt.Key_Z, Qt.Key_X, Qt.Key_C, Qt.Key_V,
            Qt.Key_BracketLeft, Qt.Key_BracketRight,
            Qt.Key_Up, Qt.Key_Down
        ):
            return True
        return False

    def eventFilter(self, watched, event):
        try:
            if not self.active or self.dialog is None or not getattr(self.dialog, "is_active", False):
                return False
        except (RuntimeError, ReferenceError):
            return False

        # Ne pas intercepter la saisie si l'utilisateur est dans un champ texte éditable
        from PySide6.QtWidgets import QApplication
        focus_w = QApplication.focusWidget()
        if is_text_editing_widget(watched) or is_text_editing_widget(focus_w):
            return False

        evt_type = event.type()
        if evt_type == QEvent.ShortcutOverride:
            # Laisser passer les combinaisons avec Ctrl ou Alt (ex: Ctrl+K pour basculer le mode)
            if event.modifiers() & (Qt.ControlModifier | Qt.AltModifier):
                return False
            # Si c'est une touche de note ou de contrôle musical, intercepter l'override pour que Qt
            # n'exécute pas les raccourcis d'action (comme 'J' pour Snap, 'F' pour Follow, etc.)
            if self.is_musical_typing_key(event.key()):
                event.accept()
                return True
            return False

        elif evt_type == QEvent.KeyPress:
            # Laisser passer les combinaisons avec Ctrl ou Alt (ex: Ctrl+K pour désactiver)
            if event.modifiers() & (Qt.ControlModifier | Qt.AltModifier):
                return False
            # Ignorer la répétition automatique des touches sous Windows
            if event.isAutoRepeat():
                return True
            handled = self.dialog.handle_key_press(event.key())
            if handled:
                event.accept()
                return True
            return False

        elif evt_type == QEvent.KeyRelease:
            if event.modifiers() & (Qt.ControlModifier | Qt.AltModifier):
                return False
            if event.isAutoRepeat():
                return True
            handled = self.dialog.handle_key_release(event.key())
            if handled:
                event.accept()
                return True
            return False

        return False


class VirtualKeyboardDialog(QDialog):
    """
    Fenêtre flottante non-bloquante du Clavier Musical Virtuel (Musical Typing).
    Reste au premier plan, affiche la correspondance exacte des touches et permet
    de jouer en direct avec le clavier de l'ordinateur, même si le focus se trouve
    sur une fenêtre d'éditeur de plugin ou une autre zone de l'application.
    """
    visibility_toggled = Signal(bool)
    remote_key_event = Signal(int, bool)  # (key_code, is_press)
    remote_visual_event = Signal(int, bool, int)  # (key_code, is_press, pitch)

    _CONTROL_KEYS = {
        Qt.Key_Z, Qt.Key_X, Qt.Key_C, Qt.Key_V,
        Qt.Key_BracketLeft, Qt.Key_BracketRight,
        Qt.Key_Up, Qt.Key_Down,
    }

    def __init__(self, audio_engine: AudioEngine, parent=None):
        super().__init__(parent)
        self.audio_engine = audio_engine
        self.current_track: Optional[Track] = None

        self._is_active = False
        self.base_pitch = 48  # C3 par défaut
        self.velocity = 100   # Vélocité par défaut
        self.mod_destination = "auto"
        self.held_keys_pitches: Dict[int, int] = {}  # key_code -> pitch
        self._fast_key_lock = threading.Lock()
        self._fast_held_pitches: Dict[int, int] = {}

        self.materials = KeyboardMaterials()
        self.setWindowTitle("Clavier musical virtuel — Ctrl+K")
        self.setWindowFlags(Qt.Tool | Qt.WindowStaysOnTopHint | Qt.WindowTitleHint | Qt.WindowCloseButtonHint)
        self.setAttribute(Qt.WA_ShowWithoutActivating)
        self.setStyleSheet("""
            QLabel {
                background: transparent;
                color: #ead6b8;
                font-family: 'Segoe UI';
                font-size: 11px;
            }
            QLabel[readout="true"] {
                background-color: #19130e;
                border: 1px solid #634b36;
                border-radius: 4px;
                color: #ffc184;
                font-family: Consolas;
                font-size: 12px;
                font-weight: bold;
            }
        """)
        self._init_ui()
        self.setMinimumSize(800, 236)
        self.resize(854, 238)

        # Filtre d'événement global (activé dynamiquement lors de l'activation)
        self.event_filter = MusicalTypingEventFilter(self)
        self._filter_installed = False

        # Connexion pour les événements distants (threads externes, éditeurs VST Win32)
        self.remote_key_event.connect(self._on_remote_key_event)
        self.remote_visual_event.connect(self._on_remote_visual_event)

        # Démarrage du hook bas niveau Windows global (WH_KEYBOARD_LL)
        try:
            from core.keyboard_hook import (
                start_global_keyboard_hook,
                set_global_hook_active,
                set_text_editing_focused,
            )
            start_global_keyboard_hook(
                key_callback=self._dispatch_remote_key,
                toggle_callback=lambda: self.remote_key_event.emit(-1, True),
                window_focus_callback=self._on_win32_window_focused,
            )
            from PySide6.QtWidgets import QApplication
            app = QApplication.instance()
            if app:
                app.focusChanged.connect(lambda old, new: set_text_editing_focused(is_text_editing_widget(new)))
        except Exception as e:
            print(f"[VirtualKeyboard] Avertissement hook clavier : {e}")

        try:
            from core.vst_host import register_vst_key_callback
            register_vst_key_callback(self._vst_raw_key_callback)
        except Exception:
            pass

    def _on_win32_window_focused(self, hwnd: int):
        """Appelé lorsqu'une fenêtre Win32 externe (ex: Omnisphere) prend le focus."""
        if not hwnd or sys.platform != "win32":
            return
        try:
            from ctypes import wintypes
            import ctypes
            user32 = ctypes.windll.user32
            pid = wintypes.DWORD()
            user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
            from core.plugin_manager import global_plugin_manager
            track_id = getattr(global_plugin_manager, "track_id_by_pid", {}).get(pid.value)
            if track_id:
                global_plugin_manager.track_focus_requested.emit(track_id)
        except Exception:
            pass

    @property
    def is_active(self) -> bool:
        """Indique si la saisie musicale avec les touches de l'ordinateur est actuellement active."""
        return self._is_active

    def _dispatch_remote_key(self, qt_key: int, is_down: bool):
        """
        Chemin rapide direct (thread hook / VST -> AudioEngine) :
        Déclenche immédiatement la note audio sans attendre la file d'événements GUI Qt,
        puis notifie l'UI de manière asynchrone pour l'affichage visuel des touches.
        """
        if not self._is_active:
            return
        if qt_key not in self._CONTROL_KEYS and qt_key in KEY_NOTE_MAP:
            if is_down:
                pitch = None
                with self._fast_key_lock:
                    if qt_key not in self._fast_held_pitches:
                        offset, _ = KEY_NOTE_MAP[qt_key]
                        pitch = self.base_pitch + offset
                        self._fast_held_pitches[qt_key] = pitch
                if pitch is not None:
                    self._play_note(pitch)
                    self.remote_visual_event.emit(qt_key, True, pitch)
            else:
                with self._fast_key_lock:
                    pitch = self._fast_held_pitches.pop(qt_key, None)
                if pitch is not None:
                    self._stop_note(pitch, min_gate_sec=0.0)
                    self.remote_visual_event.emit(qt_key, False, pitch)
            return
        self.remote_key_event.emit(qt_key, is_down)

    def _vst_raw_key_callback(self, vk_code: int, is_down: bool):
        """Callback invoqué depuis le thread de messagerie de l'éditeur VST Win32."""
        if not self._is_active:
            # Permettre quand même d'activer/désactiver avec Ctrl+K depuis une fenêtre VST
            import ctypes
            if vk_code == 0x4B and (ctypes.windll.user32.GetKeyState(0x11) & 0x8000):
                if is_down:
                    self.remote_key_event.emit(-1, True)  # -1 = toggle Ctrl+K
            return
        # Vérifier Ctrl+K
        import ctypes
        if vk_code == 0x4B and (ctypes.windll.user32.GetKeyState(0x11) & 0x8000):
            if is_down:
                self.remote_key_event.emit(-1, True)
            return
        qt_key = win_vk_to_qt_key(vk_code)
        self._dispatch_remote_key(qt_key, is_down)

    def _on_remote_visual_event(self, key_code: int, is_down: bool, pitch: int):
        """Met à jour uniquement l'état visuel du clavier après déclenchement audio direct."""
        if not self._is_active and is_down:
            return
        if is_down:
            self.held_keys_pitches[key_code] = pitch
            self.piano_widget.set_pitch_active(pitch, True)
        else:
            old_pitch = self.held_keys_pitches.pop(key_code, pitch)
            self.piano_widget.set_pitch_active(old_pitch, False)

    def _on_remote_key_event(self, key_code: int, is_down: bool):
        """Gère un événement de touche distant sur le thread UI principal."""
        if key_code == -1:
            self.set_musical_typing_active(not self._is_active)
            return
        if not self._is_active:
            return
        if is_down:
            self.handle_key_press(key_code)
        else:
            self.handle_key_release(key_code)

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.setRenderHints(QPainter.Antialiasing | QPainter.SmoothPixmapTransform)
        rect = QRectF(self.rect())
        self.materials.paint(painter, rect, 2)
        shade(painter, rect, 0, ((0.0, "#60160d08"), (0.5, "#8c130d09"), (1.0, "#99190d08")))
        self.materials.paint(painter, QRectF(0, 0, 8, rect.height()), 3, crop=(0.1, 0.02, 0.15, 0.96))
        self.materials.paint(painter, QRectF(rect.width() - 8, 0, 8, rect.height()), 3, crop=(0.6, 0.02, 0.15, 0.96))
        painter.fillRect(QRectF(8, 0, rect.width() - 16, 1), QColor("#84644b"))

    def _init_ui(self):
        layout = QVBoxLayout(self)
        layout.setContentsMargins(19, 11, 19, 10)
        layout.setSpacing(8)

        top_bar = QHBoxLayout()
        top_bar.setSpacing(15)
        self.lbl_title = QLabel("CLAVIER VIRTUEL")
        self.lbl_title.setStyleSheet("font-size: 15px; font-weight: bold; color: #ffdfb3; letter-spacing: 1px;")
        top_bar.addWidget(self.lbl_title)
        self.lbl_track = TrackLabel()
        self.lbl_track.setStyleSheet("color: #e1ba88;")
        top_bar.addWidget(self.lbl_track, 1)
        self.lbl_hint = QLabel("Ctrl+K")
        self.lbl_hint.setStyleSheet("color: #d5bca2; font-family: Consolas;")
        self.lbl_hint.setToolTip("Afficher ou masquer le clavier virtuel")
        top_bar.addWidget(self.lbl_hint)
        layout.addLayout(top_bar)

        keys_row = QHBoxLayout()
        keys_row.setSpacing(0)
        self.pitch_wheel = KeyboardWheel(self.materials, spring=True, parent=self)
        self.mod_wheel = KeyboardWheel(self.materials, spring=False, parent=self)
        self.pitch_wheel.valueChanged.connect(self._set_pitch_bend)
        self.mod_wheel.valueChanged.connect(self._set_modulation)
        self.mod_wheel.setContextMenuPolicy(Qt.CustomContextMenu)
        self.mod_wheel.customContextMenuRequested.connect(self._show_modulation_menu)
        keys_row.addWidget(self.pitch_wheel)
        keys_row.addWidget(self.mod_wheel)
        keys_row.addSpacing(8)
        self.piano_widget = VirtualPianoVisualWidget(self, self.materials)
        self.piano_widget.set_base_pitch(self.base_pitch)
        self.piano_widget.note_pressed.connect(self._play_note)
        self.piano_widget.note_released.connect(self._stop_note)
        keys_row.addWidget(self.piano_widget, 1)
        layout.addLayout(keys_row)

        bottom_bar = QHBoxLayout()
        bottom_bar.setSpacing(7)
        self.btn_oct_down, self.lbl_oct_val, self.btn_oct_up = self._add_stepper(
            bottom_bar, "Octave", f"{pitch_to_name(self.base_pitch)} · {self.base_pitch}",
            "Z", self.octave_down, "X", self.octave_up,
        )
        bottom_bar.addSpacing(14)
        self.btn_vel_down, self.lbl_vel_val, self.btn_vel_up = self._add_stepper(
            bottom_bar, "Vélocité", str(self.velocity), "C", self.velocity_down, "V", self.velocity_up,
        )
        bottom_bar.addStretch()
        self.btn_close = KeyboardButton("Fermer", self.materials, self)
        self.btn_close.setFixedWidth(82)
        self.btn_close.setToolTip("Masquer le clavier virtuel (Ctrl+K)")
        self.btn_close.clicked.connect(lambda: self.set_musical_typing_active(False))
        bottom_bar.addWidget(self.btn_close)
        layout.addLayout(bottom_bar)

        self._sc_toggle = QShortcut(QKeySequence("Ctrl+K"), self)
        self._sc_toggle.activated.connect(lambda: self.set_musical_typing_active(False))
        self.set_active_track(None)

    def _add_stepper(self, layout, label, value, down_key, down, up_key, up):
        layout.addWidget(QLabel(label))
        decrease = KeyboardButton(f"−  {down_key}", self.materials, self)
        decrease.setAccessibleName(f"Diminuer : {label}")
        decrease.setToolTip(f"Diminuer : {label} ({down_key})")
        decrease.clicked.connect(down)
        layout.addWidget(decrease)
        display = QLabel(value)
        display.setProperty("readout", True)
        display.setAlignment(Qt.AlignCenter)
        display.setFixedSize(68, 25)
        layout.addWidget(display)
        increase = KeyboardButton(f"+  {up_key}", self.materials, self)
        increase.setAccessibleName(f"Augmenter : {label}")
        increase.setToolTip(f"Augmenter : {label} ({up_key})")
        increase.clicked.connect(up)
        layout.addWidget(increase)
        return decrease, display, increase

    def set_active_track(self, track: Optional[Track]):
        if self.current_track is not track:
            self._release_all_held_notes()
            self._reset_wheels()
            self.current_track = track
        if track:
            instrument_track = self._instrument_track()
            plugin_name = instrument_track.plugin_name or ("Synthé interne" if track.track_type == "midi" else "Piste audio")
            description = f"Piste · {track.name}  →  {plugin_name}"
        else:
            description = "Aucune piste sélectionnée"
        self.lbl_track.setToolTip(description)
        self.lbl_track.setText(description)

    def _instrument_track(self):
        track = self.current_track
        project = getattr(self.audio_engine, "project", None)
        route = getattr(track, "synth_route_track_id", None)
        return (project.get_track(route) or track) if project and route else track

    def _set_pitch_bend(self, value):
        if self.audio_engine:
            self.audio_engine.set_live_pitch_bend(value, track=self.current_track)

    def _set_modulation(self, value):
        if self.audio_engine:
            self.audio_engine.set_live_modulation(value, track=self.current_track, destination=self.mod_destination)

    def _show_modulation_menu(self, point):
        menu = QMenu(self)
        menu.addAction("Remettre la modulation à zéro", lambda: self.mod_wheel.setValue(0))
        target = self._instrument_track()
        if getattr(target, "plugin_path", None) == "novadaw.synth" or any(
            getattr(plugin, "plugin_type_id", None) == "novadaw.synth" for plugin in getattr(target, "plugins", ())
        ):
            destinations = menu.addMenu("Destination dans NovaSynth")
            for name, label in (("auto", "Automatique (LFO du preset)"), ("pitch", "Vibrato"),
                                ("cutoff", "Filtre"), ("amp", "Trémolo")):
                action = destinations.addAction(label)
                action.setCheckable(True)
                action.setChecked(self.mod_destination == name)
                action.triggered.connect(lambda checked=False, key=name: self._set_mod_destination(key))
        menu.exec(self.mod_wheel.mapToGlobal(point))

    def _set_mod_destination(self, destination):
        self.mod_destination = destination
        self._set_modulation(self.mod_wheel.value())

    def _reset_wheels(self):
        self.pitch_wheel.cancel_drag()
        self.mod_wheel.cancel_drag()
        self.mod_wheel.setValue(0)

    def octave_down(self):
        if self.base_pitch > 12:
            self._release_all_held_notes()
            self.base_pitch -= 12
            self.piano_widget.set_base_pitch(self.base_pitch)
            self.lbl_oct_val.setText(f"{pitch_to_name(self.base_pitch)} · {self.base_pitch}")

    def octave_up(self):
        if self.base_pitch < 96:
            self._release_all_held_notes()
            self.base_pitch += 12
            self.piano_widget.set_base_pitch(self.base_pitch)
            self.lbl_oct_val.setText(f"{pitch_to_name(self.base_pitch)} · {self.base_pitch}")

    def velocity_down(self):
        self.velocity = max(20, self.velocity - 15)
        self.lbl_vel_val.setText(str(self.velocity))

    def velocity_up(self):
        self.velocity = min(127, self.velocity + 15)
        self.lbl_vel_val.setText(str(self.velocity))

    def _play_note(self, pitch: int):
        if self.audio_engine:
            self.audio_engine.start_live_note(pitch, velocity=self.velocity, track=self.current_track)

    def _stop_note(self, pitch: int, min_gate_sec: Optional[float] = None):
        if self.audio_engine:
            try:
                self.audio_engine.stop_live_note(pitch, track=self.current_track, min_gate_sec=min_gate_sec)
            except TypeError:
                self.audio_engine.stop_live_note(pitch, track=self.current_track)

    def _release_all_held_notes(self):
        with self._fast_key_lock:
            fast_copy = dict(self._fast_held_pitches)
            self._fast_held_pitches.clear()
        released_pitches = set()
        for key, pitch in list(self.held_keys_pitches.items()):
            self._stop_note(pitch, min_gate_sec=0.0)
            self.piano_widget.set_pitch_active(pitch, False)
            released_pitches.add((key, pitch))
        for key, pitch in fast_copy.items():
            if (key, pitch) not in released_pitches:
                self._stop_note(pitch, min_gate_sec=0.0)
                self.piano_widget.set_pitch_active(pitch, False)
        self.held_keys_pitches.clear()
        self.piano_widget.release_pointers()
        self.piano_widget.clear_active_pitches()

    def handle_key_press(self, key_code: int) -> bool:
        # Contrôle d'octave
        if key_code == Qt.Key_Z or key_code == Qt.Key_BracketLeft or key_code == Qt.Key_Down:
            self.octave_down()
            return True
        elif key_code == Qt.Key_X or key_code == Qt.Key_BracketRight or key_code == Qt.Key_Up:
            self.octave_up()
            return True
        # Contrôle de vélocité
        elif key_code == Qt.Key_C:
            self.velocity_down()
            return True
        elif key_code == Qt.Key_V:
            self.velocity_up()
            return True

        # Notes musicales
        if key_code in KEY_NOTE_MAP:
            offset, _ = KEY_NOTE_MAP[key_code]
            pitch = None
            with self._fast_key_lock:
                if key_code not in self._fast_held_pitches and key_code not in self.held_keys_pitches:
                    pitch = self.base_pitch + offset
                    self._fast_held_pitches[key_code] = pitch
            if pitch is not None:
                self.held_keys_pitches[key_code] = pitch
                self.piano_widget.set_pitch_active(pitch, True)
                self._play_note(pitch)
            return True

        return False

    def handle_key_release(self, key_code: int) -> bool:
        with self._fast_key_lock:
            fast_pitch = self._fast_held_pitches.pop(key_code, None)
        ui_pitch = self.held_keys_pitches.pop(key_code, None)
        pitch = ui_pitch if ui_pitch is not None else fast_pitch
        if pitch is not None:
            self.piano_widget.set_pitch_active(pitch, False)
            self._stop_note(pitch, min_gate_sec=0.0)
            return True
        return False

    def set_musical_typing_active(self, active: bool):
        """Active ou désactive la saisie musicale de manière globale."""
        self._is_active = bool(active)
        self.event_filter.active = self._is_active
        try:
            from core.keyboard_hook import set_global_hook_active
            set_global_hook_active(self._is_active)
        except Exception:
            pass
        from PySide6.QtWidgets import QApplication
        app = QApplication.instance()
        if self._is_active:
            if app and not self._filter_installed:
                app.installEventFilter(self.event_filter)
                self._filter_installed = True
            if not self.isVisible():
                self.show()
            self.raise_()
            self.visibility_toggled.emit(True)
        else:
            self._release_all_held_notes()
            self._reset_wheels()
            if app and self._filter_installed:
                try:
                    app.removeEventFilter(self.event_filter)
                except Exception:
                    pass
                self._filter_installed = False
            if self.isVisible():
                self.hide()
            self.visibility_toggled.emit(False)

    def showEvent(self, event):
        super().showEvent(event)
        if not self._is_active:
            self.set_musical_typing_active(True)

    def hideEvent(self, event):
        if not self.isVisible():
            self._release_all_held_notes()
            self._reset_wheels()
        super().hideEvent(event)

    def closeEvent(self, event):
        self.set_musical_typing_active(False)
        super().closeEvent(event)
