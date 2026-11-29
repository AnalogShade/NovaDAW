"""
plugins/synth/synth_gui.py - Éditeur graphique de NovaSynth.

Caractéristiques visuelles :
- Habillages Noyer et Aluminium avec potentiomètres et clavier d'écoute.
- Oscilloscope temps réel avec analyseur spectral réactif.
- Visualisateur interactif de courbe d'enveloppe ADSR (Attack, Decay, Sustain, Release).
- Visualisateur de courbe de réponse en fréquence de filtre (Bode plot).
- Gestionnaire d'empilement de couches sonores (Sound Stacking) avec Mute/Solo et couleur personnalisée.
- Sélecteur de matrice de routage pour les 10 sorties stéréo indépendantes.
- Clavier d'écoute temps réel ultra-faible latence (<8ms).
"""
import math
import threading
from typing import Optional, List, Dict, Any
import numpy as np

from PySide6.QtWidgets import (
    QWidget, QVBoxLayout, QHBoxLayout, QLabel,
    QPushButton, QComboBox, QFrame, QSizePolicy,
    QGroupBox, QScrollArea, QTabWidget,
    QInputDialog, QMessageBox, QMenu
)
from PySide6.QtCore import Qt, QSignalBlocker, QTimer, QRectF, QPointF, Signal
from PySide6.QtGui import (
    QPainter, QColor, QPen, QBrush, QFont, QLinearGradient,
    QPainterPath
)

from plugins.synth.synth_plugin import NovaSynthPlugin, SynthLayer
from plugins.synth.synth_dsp import pitch_to_freq, generate_oscillator
from plugins.synth.synth_fx_gui import SynthEffectsPanel
from plugins.synth.synth_skin import SKINS, SKIN_SETTING, SynthFaceplate, SynthKnob, skin_settings


# Définition universelle des formes d'onde supportées par NovaSynth
WAVEFORM_ITEMS_SHORT = [
    ("saw", "Saw", "⊿"),
    ("square", "Square", "⎍"),
    ("sine", "Sine", "∿"),
    ("triangle", "Tri", "⋀"),
    ("supersaw", "Super", "⚡"),
    ("fm", "FM", "📻"),
    ("noise", "Noise", "💨"),
]

WAVEFORM_ITEMS_FULL = [
    ("saw", "Saw (Dents de scie)", "⊿"),
    ("square", "Square (Carrée / Pulse)", "⎍"),
    ("sine", "Sine (Sinusoïde pure)", "∿"),
    ("triangle", "Triangle", "⋀"),
    ("supersaw", "SuperSaw (7 Voix JP-8000)", "⚡"),
    ("fm", "FM (Modulation Fréquence)", "📻"),
    ("noise", "Noise (Bruit Blanc Analogique)", "💨"),
]


class LowLatencySynthAudition:
    """Lecteur audio temps réel persistant ultra-faible latence pour l'écoute interactive dans l'interface"""
    _instance: Optional['LowLatencySynthAudition'] = None

    @classmethod
    def get_instance(cls) -> 'LowLatencySynthAudition':
        if cls._instance is None:
            cls._instance = cls()
        return cls._instance

    def __init__(self, sample_rate: int = 44100, block_size: int = 256):
        self.sample_rate = sample_rate
        self.block_size = block_size
        self._lock = threading.Lock()
        self._voices: List[Dict[str, Any]] = []
        self._stream: Optional[Any] = None
        self._stream_failed = False

    def _ensure_stream(self) -> bool:
        if self._stream is not None and getattr(self._stream, "active", False):
            return True
        if self._stream_failed:
            return False
        try:
            import sounddevice as sd
            self._stream = sd.OutputStream(
                samplerate=self.sample_rate,
                blocksize=self.block_size,
                channels=2,
                dtype="float32",
                latency="low",
                callback=self._audio_callback
            )
            self._stream.start()
            return True
        except Exception:
            self._stream = None
            self._stream_failed = True
            return False

    def play(self, buffer: np.ndarray):
        if buffer is None or len(buffer) == 0:
            return
        if self._ensure_stream():
            with self._lock:
                self._voices.append({
                    "buffer": np.ascontiguousarray(buffer, dtype=np.float32),
                    "cursor": 0
                })
            return

        if not self._stream_failed:
            try:
                import sounddevice as sd
                sd.play(buffer, self.sample_rate)
            except Exception:
                self._stream_failed = True

    def _audio_callback(self, outdata, frames, time_info, status):
        outdata.fill(0.0)
        with self._lock:
            if not self._voices:
                return
            surviving = []
            for v in self._voices:
                buf = v["buffer"]
                cur = v["cursor"]
                rem = len(buf) - cur
                if rem <= 0:
                    continue
                chunk_len = min(frames, rem)
                outdata[:chunk_len] += buf[cur:cur + chunk_len]
                v["cursor"] += chunk_len
                if v["cursor"] < len(buf):
                    surviving.append(v)
            self._voices = surviving
            # Soft limiting
            np.clip(outdata, -1.0, 1.0, out=outdata)


class CyberOscilloscope(QWidget):
    """Oscilloscope temps réel et visualisateur d'ondes avec effet de néon réactif"""
    def __init__(self, parent=None):
        super().__init__(parent)
        self.setFixedHeight(80)
        self.setMinimumWidth(260)
        self._samples: np.ndarray = np.zeros(256, dtype=np.float32)
        self._pending_audio: Optional[np.ndarray] = None
        self._pending_lock = threading.Lock()
        self._phase = 0.0
        self._glow_intensity = 0.5

        # Animation à 30 FPS pour un mouvement continu fluide
        self._timer = QTimer(self)
        self._timer.timeout.connect(self._on_timer)
        self._timer.start(33)

    def set_audio_data(self, audio: np.ndarray):
        """Reçoit les blocs audio du moteur. Non-bloquant pour le thread audio temps réel (aucun appel Qt update direct)."""
        if audio is None or len(audio) == 0:
            return
        if audio.ndim == 2:
            mono = (audio[:, 0] + audio[:, 1]) * 0.5
        else:
            mono = audio

        # Extraction et synchronisation rapide
        sliced = mono
        limit = min(120, len(mono) - 1)
        for z_i in range(limit):
            if mono[z_i] <= 0.0 and mono[z_i + 1] > 0.0:
                sliced = mono[z_i:]
                break

        step = max(1, len(sliced) // 256)
        sub = sliced[::step][:256]
        padded = np.zeros(256, dtype=np.float32)
        take = min(256, len(sub))
        padded[:take] = sub[:take]
        self._samples = padded
        self._glow_intensity = 1.0

    def _on_timer(self):
        self._phase = (self._phase + 0.08) % (2.0 * math.pi)
        self._glow_intensity = max(0.3, self._glow_intensity * 0.94)
        # Décroissance douce des échantillons réels pour éviter tout gel statique
        if np.max(np.abs(self._samples)) > 0.005:
            self._samples *= 0.90
            if np.max(np.abs(self._samples)) <= 0.005:
                self._samples.fill(0.0)
        self.update()

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing)

        w = self.width()
        h = self.height()

        # Fond d'écran de l'oscilloscope
        bg_grad = QLinearGradient(0, 0, 0, h)
        bg_grad.setColorAt(0.0, QColor("#080d1a"))
        bg_grad.setColorAt(1.0, QColor("#03060c"))
        painter.fillRect(0, 0, w, h, bg_grad)

        # Lignes de grille
        pen_grid = QPen(QColor(0, 240, 255, 25))
        pen_grid.setWidthF(0.8)
        painter.setPen(pen_grid)
        mid_y = h * 0.5
        painter.drawLine(0, int(mid_y), w, int(mid_y))
        for x_g in range(0, w, 40):
            painter.drawLine(x_g, 0, x_g, h)

        # Tracé de la forme d'onde
        has_real_audio = np.max(np.abs(self._samples)) > 0.01

        path = QPainterPath()
        points = 128
        dx = w / (points - 1)

        for i in range(points):
            x = i * dx
            if has_real_audio:
                s_idx = int((i / points) * len(self._samples))
                val = float(self._samples[s_idx])
            else:
                # Onde d'ambiance cosmique animée en veille
                val = 0.15 * math.sin(i * 0.15 + self._phase) + 0.08 * math.cos(i * 0.35 - self._phase * 1.5)

            y = mid_y - (val * (h * 0.42))
            y = max(4.0, min(h - 4.0, y))
            if i == 0:
                path.moveTo(x, y)
            else:
                path.lineTo(x, y)

        # Halo néon
        pen_glow = QPen(QColor(0, 240, 255, int(70 * self._glow_intensity)))
        pen_glow.setWidthF(5.0)
        painter.setPen(pen_glow)
        painter.drawPath(path)

        # Tracé principal brillant (cyan vers magenta)
        grad_line = QLinearGradient(0, 0, w, 0)
        grad_line.setColorAt(0.0, QColor("#00f0ff"))
        grad_line.setColorAt(0.5, QColor("#7000ff"))
        grad_line.setColorAt(1.0, QColor("#ff007f"))
        pen_line = QPen(QBrush(grad_line), 2.0)
        painter.setPen(pen_line)
        painter.drawPath(path)

        # Bordure de l'écran avec reflets
        painter.setPen(QPen(QColor(0, 240, 255, 60), 1.0))
        painter.setBrush(Qt.NoBrush)
        painter.drawRoundedRect(0.5, 0.5, w - 1, h - 1, 4, 4)

        # Badge d'état
        painter.setFont(QFont("Segoe UI", 8, QFont.Bold))
        painter.setPen(QColor(0, 240, 255, 180))
        painter.drawText(8, 14, "OSCILLOSCOPE FP32 // DSP LIVE")


class InteractiveADSRWidget(QWidget):
    """
    Visualisateur et éditeur 2D interactif de la courbe d'enveloppe ADSR.
    Permet de saisir directement à la souris et déplacer les points de contrôle dans l'espace 2D.
    """
    adsr_changed = Signal(float, float, float, float)  # attack (s), decay (s), sustain (0-1), release (s)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setMinimumHeight(105)
        self.setMinimumWidth(220)
        self.setSizePolicy(QSizePolicy.Preferred, QSizePolicy.Expanding)
        self.attack = 0.010
        self.decay = 0.250
        self.sustain = 0.70
        self.release = 0.350

        self.setMouseTracking(True)
        self.active_node: Optional[int] = None
        self.hover_node: Optional[int] = None

    def set_adsr(self, a: float, d: float, s: float, r: float):
        self.attack = max(0.001, min(2.0, float(a)))
        self.decay = max(0.005, min(3.0, float(d)))
        self.sustain = max(0.0, min(1.0, float(s)))
        self.release = max(0.005, min(4.0, float(r)))
        self.update()

    def _get_geometry(self):
        w = self.width()
        h = self.height()
        pad_x = 16
        pad_y = 16
        draw_w = w - 2 * pad_x
        draw_h = h - 2 * pad_y
        baseline_y = h - pad_y

        total_time = self.attack + self.decay + 0.35 + self.release
        x_att = pad_x + draw_w * (self.attack / total_time)
        x_dec = x_att + draw_w * (self.decay / total_time)
        x_sus = x_dec + draw_w * (0.35 / total_time)
        x_rel = pad_x + draw_w

        y_top = pad_y
        y_sus = baseline_y - draw_h * self.sustain

        p0 = QPointF(x_att, y_top)       # Sommet Attack
        p1 = QPointF(x_dec, y_sus)       # Point Decay / début Sustain
        p2 = QPointF(x_sus, y_sus)       # Fin Sustain / début Release
        p3 = QPointF(x_rel, baseline_y)  # Fin Release

        return (pad_x, pad_y, draw_w, draw_h, baseline_y, [p0, p1, p2, p3])

    def mousePressEvent(self, event):
        if event.button() == Qt.LeftButton:
            pos = event.position()
            _, _, _, _, _, nodes = self._get_geometry()
            closest = None
            min_dist = 16.0
            for i, p in enumerate(nodes):
                dist = math.hypot(pos.x() - p.x(), pos.y() - p.y())
                if dist < min_dist:
                    min_dist = dist
                    closest = i

            if closest is not None:
                self.active_node = closest
                self.setCursor(Qt.ClosedHandCursor)
                self.update()
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event):
        pos = event.position()
        pad_x, pad_y, draw_w, draw_h, baseline_y, nodes = self._get_geometry()

        if self.active_node is not None:
            x = pos.x()
            y = pos.y()

            if self.active_node == 0:
                rel_x = max(0.005, min(0.65, (x - pad_x) / draw_w))
                self.attack = max(0.001, min(2.0, rel_x * 2.5))
            elif self.active_node == 1:
                x_att = nodes[0].x()
                rel_x = max(0.005, min(0.70, (x - x_att) / draw_w))
                self.decay = max(0.005, min(3.0, rel_x * 3.5))
                self.sustain = max(0.0, min(1.0, (baseline_y - y) / draw_h))
            elif self.active_node == 2:
                self.sustain = max(0.0, min(1.0, (baseline_y - y) / draw_h))
            elif self.active_node == 3:
                x_sus = nodes[2].x()
                rel_x = max(0.005, min(0.85, (x - x_sus) / draw_w))
                self.release = max(0.005, min(4.0, rel_x * 4.5))

            self.adsr_changed.emit(self.attack, self.decay, self.sustain, self.release)
            self.update()
        else:
            closest = None
            min_dist = 16.0
            for i, p in enumerate(nodes):
                dist = math.hypot(pos.x() - p.x(), pos.y() - p.y())
                if dist < min_dist:
                    min_dist = dist
                    closest = i

            if closest != self.hover_node:
                self.hover_node = closest
                self.setCursor(Qt.PointingHandCursor if closest is not None else Qt.ArrowCursor)
                self.update()

        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event):
        if self.active_node is not None:
            self.active_node = None
            self.setCursor(Qt.PointingHandCursor if self.hover_node is not None else Qt.ArrowCursor)
            self.update()
        super().mouseReleaseEvent(event)

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing)

        w = self.width()
        h = self.height()
        pad_x, pad_y, draw_w, draw_h, baseline_y, nodes = self._get_geometry()
        p0, p1, p2, p3 = nodes

        painter.fillRect(0, 0, w, h, QColor("#0a0f1d"))
        painter.setPen(QPen(QColor("#1e293b"), 1.0))
        painter.drawRoundedRect(0.5, 0.5, w - 1, h - 1, 4, 4)

        pen_grid = QPen(QColor(0, 240, 255, 15), 0.8, Qt.DotLine)
        painter.setPen(pen_grid)
        for pct in [0.25, 0.50, 0.75]:
            gy = baseline_y - draw_h * pct
            painter.drawLine(pad_x, int(gy), w - pad_x, int(gy))

        path = QPainterPath()
        path.moveTo(pad_x, baseline_y)
        path.lineTo(p0)
        path.lineTo(p1)
        path.lineTo(p2)
        path.lineTo(p3)

        fill_path = QPainterPath(path)
        fill_path.lineTo(pad_x, baseline_y)
        fill_path.closeSubpath()

        grad_fill = QLinearGradient(0, pad_y, 0, baseline_y)
        grad_fill.setColorAt(0.0, QColor(0, 240, 255, 95))
        grad_fill.setColorAt(1.0, QColor(0, 240, 255, 5))
        painter.fillPath(fill_path, grad_fill)

        pen_curve = QPen(QColor("#00f0ff"), 2.2)
        painter.setPen(pen_curve)
        painter.drawPath(path)

        for i, pt in enumerate(nodes):
            is_active = (i == self.active_node)
            is_hover = (i == self.hover_node)

            if is_active or is_hover:
                painter.setBrush(QBrush(QColor(0, 240, 255, 80)))
                painter.setPen(QPen(QColor("#00f0ff"), 1.5))
                painter.drawEllipse(pt, 8.0, 8.0)

            painter.setBrush(QBrush(QColor("#ffffff") if (is_active or is_hover) else QColor("#f8fafc")))
            painter.setPen(QPen(QColor("#ff007f") if i in (0, 3) else QColor("#0284c7"), 2.0))
            painter.drawEllipse(pt, 4.2 if (is_active or is_hover) else 3.5, 4.2 if (is_active or is_hover) else 3.5)

        painter.setFont(QFont("Segoe UI", 7, QFont.Bold))
        painter.setPen(QColor("#94a3b8"))
        painter.drawText(pad_x, pad_y - 2, "ADSR")

        painter.setPen(QColor("#38bdf8"))
        vals_txt = f"{int(self.attack * 1000)} ms / {int(self.decay * 1000)} ms / {int(self.sustain * 100)} % / {int(self.release * 1000)} ms"
        painter.drawText(QRectF(pad_x, 0, draw_w, pad_y), Qt.AlignRight | Qt.AlignVCenter, vals_txt)


class FilterCurveWidget(QWidget):
    """
    Visualisateur et contrôleur 2D interactif de la réponse fréquentielle du filtre (Bode Plot).
    Permet de déplacer le point de coupure (Cutoff horizontal) et la résonance (Resonance vertical) à la souris.
    """
    filter_changed = Signal(float, float)  # cutoff (Hz), resonance (Q)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setMinimumHeight(105)
        self.setMinimumWidth(220)
        self.setSizePolicy(QSizePolicy.Preferred, QSizePolicy.Expanding)
        self.filter_type = "lowpass"
        self.cutoff = 3500.0
        self.resonance = 1.2

        self.setMouseTracking(True)
        self.is_dragging = False
        self.is_hovered = False

    def set_filter(self, ftype: str, cutoff: float, res: float):
        self.filter_type = ftype
        self.cutoff = max(20.0, min(20000.0, float(cutoff)))
        self.resonance = max(0.2, min(10.0, float(res)))
        self.update()

    def _get_node_pos(self):
        w = self.width()
        h = self.height()
        pad_x = 14
        pad_y = 16
        draw_w = w - 2 * pad_x
        draw_h = h - 2 * pad_y
        mid_y = pad_y + draw_h * 0.55

        log_min = math.log10(20.0)
        log_max = math.log10(20000.0)
        c_log = (math.log10(self.cutoff) - log_min) / (log_max - log_min)
        x_node = pad_x + draw_w * max(0.0, min(1.0, c_log))

        res_bump = min(1.8, (self.resonance - 0.5) * 0.35)
        y_node = mid_y - res_bump * (draw_h * 0.4)
        return (pad_x, pad_y, draw_w, draw_h, mid_y, x_node, y_node, log_min, log_max)

    def mousePressEvent(self, event):
        if event.button() == Qt.LeftButton:
            pad_x, pad_y, draw_w, draw_h, mid_y, x_node, y_node, _, _ = self._get_node_pos()
            pos = event.position()
            dist = math.hypot(pos.x() - x_node, pos.y() - y_node)
            if dist <= 24.0 or pad_x <= pos.x() <= pad_x + draw_w:
                self.is_dragging = True
                self.setCursor(Qt.ClosedHandCursor)
                self._update_from_mouse(pos)
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event):
        pos = event.position()
        pad_x, pad_y, draw_w, draw_h, mid_y, x_node, y_node, _, _ = self._get_node_pos()

        if self.is_dragging:
            self._update_from_mouse(pos)
        else:
            dist = math.hypot(pos.x() - x_node, pos.y() - y_node)
            hover = (dist <= 16.0)
            if hover != self.is_hovered:
                self.is_hovered = hover
                self.setCursor(Qt.PointingHandCursor if hover else Qt.ArrowCursor)
                self.update()
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event):
        if self.is_dragging:
            self.is_dragging = False
            self.setCursor(Qt.PointingHandCursor if self.is_hovered else Qt.ArrowCursor)
            self.update()
        super().mouseReleaseEvent(event)

    def _update_from_mouse(self, pos):
        pad_x, pad_y, draw_w, draw_h, mid_y, _, _, log_min, log_max = self._get_node_pos()

        norm_x = max(0.0, min(1.0, (pos.x() - pad_x) / draw_w))
        self.cutoff = 10.0 ** (log_min + norm_x * (log_max - log_min))
        self.cutoff = max(20.0, min(20000.0, self.cutoff))

        norm_y = (mid_y - pos.y()) / (draw_h * 0.4)
        self.resonance = max(0.2, min(10.0, 0.5 + (norm_y * 1.5)))

        self.filter_changed.emit(self.cutoff, self.resonance)
        self.update()

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing)

        w = self.width()
        h = self.height()
        pad_x, pad_y, draw_w, draw_h, mid_y, x_node, y_node, log_min, log_max = self._get_node_pos()

        painter.fillRect(0, 0, w, h, QColor("#0a0f1d"))
        painter.setPen(QPen(QColor("#1e293b"), 1.0))
        painter.drawRoundedRect(0.5, 0.5, w - 1, h - 1, 4, 4)

        pen_grid = QPen(QColor(255, 0, 127, 20), 0.8, Qt.DotLine)
        painter.setPen(pen_grid)
        for f_grid in [100.0, 1000.0, 10000.0]:
            x_g = pad_x + draw_w * ((math.log10(f_grid) - log_min) / (log_max - log_min))
            painter.drawLine(int(x_g), pad_y, int(x_g), h - pad_y)

        path = QPainterPath()
        points = 80
        ftype = self.filter_type.lower()
        res_bump = min(1.8, (self.resonance - 0.5) * 0.35)
        c_log = (math.log10(self.cutoff) - log_min) / (log_max - log_min)

        for i in range(points):
            f_norm = i / (points - 1)
            x = pad_x + draw_w * f_norm
            dist = f_norm - c_log

            if ftype in ("lowpass", "lp"):
                if dist < 0:
                    resp = math.exp(dist * 2.0) * res_bump
                else:
                    resp = res_bump * math.exp(-dist * 12.0) - (dist * 4.0)
            elif ftype in ("highpass", "hp"):
                if dist > 0:
                    resp = math.exp(-dist * 2.0) * res_bump
                else:
                    resp = res_bump * math.exp(dist * 12.0) + (dist * 4.0)
            elif ftype in ("bandpass", "bp"):
                resp = math.exp(-abs(dist) * 10.0) * (1.0 + res_bump) - 1.0
            else:  # notch
                resp = -math.exp(-abs(dist) * 16.0) * 1.5

            y = mid_y - resp * (draw_h * 0.4)
            y = max(pad_y + 2.0, min(h - pad_y - 2.0, y))
            if i == 0:
                path.moveTo(x, y)
            else:
                path.lineTo(x, y)

        fill_path = QPainterPath(path)
        fill_path.lineTo(w - pad_x, h - pad_y)
        fill_path.lineTo(pad_x, h - pad_y)
        fill_path.closeSubpath()

        grad = QLinearGradient(0, pad_y, 0, h - pad_y)
        grad.setColorAt(0.0, QColor(255, 0, 127, 85))
        grad.setColorAt(1.0, QColor(255, 0, 127, 5))
        painter.fillPath(fill_path, grad)

        pen = QPen(QColor("#ff007f"), 2.2)
        painter.setPen(pen)
        painter.drawPath(path)

        painter.setPen(QPen(QColor(0, 240, 255, 130), 1.0, Qt.DashLine))
        painter.drawLine(int(x_node), pad_y, int(x_node), h - pad_y)

        pt_node = QPointF(x_node, y_node)
        if self.is_dragging or self.is_hovered:
            painter.setBrush(QBrush(QColor(255, 0, 127, 80)))
            painter.setPen(QPen(QColor("#ff007f"), 1.5))
            painter.drawEllipse(pt_node, 9.0, 9.0)

        painter.setBrush(QBrush(QColor("#ffffff") if (self.is_dragging or self.is_hovered) else QColor("#00f0ff")))
        painter.setPen(QPen(QColor("#ff007f"), 2.0))
        painter.drawEllipse(pt_node, 4.5 if (self.is_dragging or self.is_hovered) else 3.5, 4.5 if (self.is_dragging or self.is_hovered) else 3.5)

        painter.setFont(QFont("Segoe UI", 7, QFont.Bold))
        painter.setPen(QColor("#94a3b8"))
        painter.drawText(pad_x, pad_y - 2, "FILTRE")

        painter.setPen(QColor("#f43f5e"))
        painter.drawText(QRectF(pad_x, 0, draw_w, pad_y), Qt.AlignRight | Qt.AlignVCenter,
                         f"{int(self.cutoff)} Hz / Q {self.resonance:.2f}")


class LayerCardWidget(QFrame):
    """Carte graphique représentant une couche sonore empilée dans la liste des layers"""
    def __init__(self, layer: SynthLayer, on_select, on_mute, on_solo, on_delete, on_bus_change=None, on_wave_change=None, parent=None):
        super().__init__(parent)
        self.layer = layer
        self.on_select = on_select
        self.on_mute = on_mute
        self.on_solo = on_solo
        self.on_delete = on_delete
        self.on_bus_change = on_bus_change
        self.on_wave_change = on_wave_change
        self.is_selected = False

        self.setObjectName("synth_layer_card")
        self.setFixedHeight(45)
        self.setCursor(Qt.PointingHandCursor)
        self._init_ui()
        self.update_style()

    def _init_ui(self):
        layout = QHBoxLayout(self)
        layout.setContentsMargins(6, 3, 6, 3)
        layout.setSpacing(4)

        # Pastille couleur
        self.lbl_color = QLabel("●")
        self.lbl_color.setStyleSheet(f"color: {self.layer.color}; font-size: 14px;")
        layout.addWidget(self.lbl_color)

        # Nom de la couche
        self.lbl_info = QLabel(self.layer.name)
        self.lbl_info.setObjectName("synth_readout")
        self.lbl_info.setToolTip(self.layer.name)
        self.lbl_info.setWordWrap(True)
        self.lbl_info.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
        layout.addWidget(self.lbl_info, stretch=1)

        # Sélecteur interactif de forme d'onde directement sur la couche
        self.combo_wave = QComboBox()
        self.combo_wave.setProperty("synthCompact", True)
        self.combo_wave.setFixedSize(83, 25)
        for wave_id, wave_name, wave_icon in WAVEFORM_ITEMS_SHORT:
            self.combo_wave.addItem(f"{wave_icon} {wave_name}", userData=wave_id)

        self._sync_combo_wave()
        self.combo_wave.setToolTip("Forme d'onde de l'oscillateur pour cette couche sonore")
        self.combo_wave.currentIndexChanged.connect(self._on_wave_combo_changed)
        layout.addWidget(self.combo_wave)

        # Sélecteur de Sortie Stéréo (OUT 1 à OUT 10)
        self.combo_bus = QComboBox()
        self.combo_bus.setProperty("synthCompact", True)
        self.combo_bus.setProperty("synthArt", "route")
        self.combo_bus.setFixedSize(65, 25)
        for b_i in range(10):
            self.combo_bus.addItem(f"OUT {b_i + 1}", userData=b_i)
        self.combo_bus.setCurrentIndex(self.layer.output_bus)
        self.combo_bus.setToolTip("Routage vers l'une des 10 sorties stéréo indépendantes (Bus 1 à 10)")
        self.combo_bus.currentIndexChanged.connect(self._on_bus_combo_changed)
        layout.addWidget(self.combo_bus)

        # Bouton Mute
        self.btn_m = QPushButton("M")
        self.btn_m.setProperty("synthArt", "mute")
        self.btn_m.setProperty("synthCompact", True)
        self.btn_m.setFixedSize(23, 24)
        self.btn_m.setCheckable(True)
        self.btn_m.setChecked(self.layer.muted)
        self.btn_m.setToolTip("MUTE : Couper temporairement le son de cette couche")
        self.btn_m.clicked.connect(lambda: self.on_mute(self.layer))
        layout.addWidget(self.btn_m)

        # Bouton Solo
        self.btn_s = QPushButton("S")
        self.btn_s.setProperty("synthArt", "solo")
        self.btn_s.setProperty("synthCompact", True)
        self.btn_s.setFixedSize(23, 24)
        self.btn_s.setCheckable(True)
        self.btn_s.setChecked(self.layer.soloed)
        self.btn_s.setToolTip("SOLO : Écouter exclusivement cette couche sonore")
        self.btn_s.clicked.connect(lambda: self.on_solo(self.layer))
        layout.addWidget(self.btn_s)

        # Bouton Supprimer
        self.btn_del = QPushButton("×")
        self.btn_del.setObjectName("synth_delete_layer")
        self.btn_del.setProperty("synthArt", "delete")
        self.btn_del.setProperty("synthCompact", True)
        self.btn_del.setFixedSize(23, 24)
        self.btn_del.setToolTip("SUPPRIMER : Retirer cette couche de l'empilement (Sound Stacking)")
        self.btn_del.clicked.connect(lambda: self.on_delete(self.layer))
        layout.addWidget(self.btn_del)

    def _sync_combo_wave(self):
        self.combo_wave.blockSignals(True)
        cur_w = (self.layer.waveform or "saw").lower()
        for i in range(self.combo_wave.count()):
            if self.combo_wave.itemData(i) == cur_w:
                self.combo_wave.setCurrentIndex(i)
                break
        self.combo_wave.blockSignals(False)

    def _on_wave_combo_changed(self, idx: int):
        new_wave = self.combo_wave.itemData(idx)
        if new_wave and self.layer.waveform != new_wave:
            self.layer.waveform = new_wave
            if self.on_wave_change:
                self.on_wave_change(self.layer, new_wave)

    def _on_bus_combo_changed(self, idx: int):
        self.layer.output_bus = idx
        if self.on_bus_change:
            self.on_bus_change(self.layer, idx)

    def mousePressEvent(self, event):
        self.on_select(self.layer)
        super().mousePressEvent(event)

    def set_selected(self, sel: bool):
        self.is_selected = sel
        self.update_style()

    def update_style(self):
        if self.property("selected") != self.is_selected:
            self.setProperty("selected", self.is_selected)
            self.style().unpolish(self)
            self.style().polish(self)
            self.update()
        self._sync_combo_wave()
        self.combo_bus.blockSignals(True)
        self.combo_bus.setCurrentIndex(self.layer.output_bus)
        self.combo_bus.blockSignals(False)
        self.lbl_info.setText(self.layer.name)
        self.btn_m.setChecked(self.layer.muted)
        self.btn_s.setChecked(self.layer.soloed)


class MiniAuditionKeyboard(QWidget):
    """Touches d'écoute dont les images et les zones de jeu partagent la même géométrie."""
    def __init__(self, on_note_trigger, parent=None):
        super().__init__(parent)
        self.on_note_trigger = on_note_trigger
        self.setFixedHeight(74)
        self.setMinimumWidth(380)
        self.set_skin(SKINS["walnut"])

        # Notes de C3 (48) à B4 (71) -> 24 touches
        self.base_pitch = 48
        self.num_keys = 24
        self.active_pitch: Optional[int] = None

    def set_skin(self, skin):
        self.skin = skin
        self.white_cap = skin.pixmap("key-white")
        self.black_cap = skin.pixmap("key-black")
        self.update()

    def _key_rects(self):
        black_steps = (1, 3, 6, 8, 10)
        white_count = sum(i % 12 not in black_steps for i in range(self.num_keys))
        width = self.width() / max(1, white_count)
        height = self.height()
        whites, blacks = [], []
        for offset in range(self.num_keys):
            pitch = self.base_pitch + offset
            x = len(whites) * width
            if offset % 12 in black_steps:
                blacks.append((pitch, QRectF(x - width * 0.32, 0, width * 0.65, height * 0.60)))
            else:
                whites.append((pitch, QRectF(x, 0, width, height)))
        return whites, blacks

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing)
        painter.setRenderHint(QPainter.SmoothPixmapTransform)
        painter.fillRect(self.rect(), QColor(self.skin.inset))
        whites, blacks = self._key_rects()
        for keys, cap in ((whites, self.white_cap), (blacks, self.black_cap)):
            source = QRectF(cap.rect())
            for pitch, bounds in keys:
                active = pitch == self.active_pitch
                drawn = bounds.adjusted(0.45, 1.0, -0.45, -1.5)
                if cap is self.black_cap:
                    painter.setPen(Qt.NoPen)
                    painter.setBrush(QColor(0, 0, 0, 105))
                    painter.drawRoundedRect(drawn.translated(1, 2), 3, 3)
                if active:
                    drawn.adjust(0, 2.5, 0, 0)
                    painter.setOpacity(0.72)
                painter.drawPixmap(drawn, cap, source)
                if active:
                    painter.setOpacity(1)
                    painter.setPen(QPen(QColor(self.skin.accent), 1.8))
                    painter.drawLine(drawn.bottomLeft() + QPointF(3, -2), drawn.bottomRight() + QPointF(-3, -2))

    def mousePressEvent(self, event):
        whites, blacks = self._key_rects()
        for pitch, bounds in blacks + whites:
            if bounds.contains(event.position()):
                self.active_pitch = pitch
                self.update()
                self.on_note_trigger(pitch)
                QTimer.singleShot(200, self._release_note)
                return

    def _release_note(self):
        self.active_pitch = None
        self.update()


def _with_bezel(widget, name, inset):
    frame = QFrame()
    frame.setObjectName(name)
    layout = QVBoxLayout(frame)
    layout.setContentsMargins(inset, inset, inset, inset)
    layout.addWidget(widget)
    return frame


def _knob_column(title, knob, readout):
    column = QVBoxLayout()
    column.setSpacing(1)
    heading = QLabel(title)
    heading.setObjectName("synth_label")
    column.addWidget(heading, alignment=Qt.AlignHCenter)
    row = QHBoxLayout()
    row.setAlignment(Qt.AlignHCenter)
    row.setSpacing(3)
    row.addWidget(knob)
    row.addWidget(readout, alignment=Qt.AlignVCenter)
    column.addLayout(row)
    return column


class NovaSynthGUI(QWidget):
    """
    Interface Graphique Principale de NovaSynth.
    Regroupe le visualiseur cybernétique, la gestion de l'empilement de couches,
    la matrice des 10 sorties stéréo, le sound sculpting et le clavier d'écoute.
    """
    def __init__(self, plugin: NovaSynthPlugin, parent=None):
        super().__init__(parent)
        self.plugin = plugin
        self._settings = skin_settings()
        self._preset_bar = None
        self._skin_id = self._settings.value(SKIN_SETTING, "walnut", type=str)
        if self._skin_id not in SKINS:
            self._skin_id = "walnut"
        self.layer_cards = []
        self.selected_layer: Optional[SynthLayer] = self.plugin.layers[0] if self.plugin.layers else None

        self.setWindowTitle(f"NovaSynth — {self.plugin.preset_name}")
        self.resize(1080, 720)
        self.setMinimumSize(960, 600)

        # Cache d'audition ultra-rapide (<1ms) pour une réactivité clavier instantanée
        self._note_cache: Dict[int, np.ndarray] = {}
        self._note_cache_settings = (44100, 120.0)
        self._cache_lock = threading.Lock()
        self._cache_generation = 0
        self._prewarm_timer = QTimer(self)
        self._prewarm_timer.setSingleShot(True)
        self._prewarm_timer.setInterval(200)
        self._prewarm_timer.timeout.connect(self._do_prewarm_worker)
        self._is_prewarming = False

        self._init_layout()
        self._apply_skin()
        self._sync_all()

        # Connecter l'oscilloscope au flux audio temps réel du synthétiseur
        self.plugin.live_audio_callback = self.scope.set_audio_data

        # Démarrer le préchauffage en arrière-plan du cache pour les notes du clavier
        self._trigger_cache_prewarm()

    def _init_layout(self):
        self.faceplate = SynthFaceplate(self)
        root_layout = QVBoxLayout(self)
        root_layout.setContentsMargins(0, 0, 0, 0)
        root_layout.addWidget(self.faceplate)

        main_layout = QVBoxLayout(self.faceplate)
        main_layout.setContentsMargins(25, 9, 25, 9)
        main_layout.setSpacing(6)

        # -------------------------------------------------------------
        # 1. TOP HEADER : Titre Néon, Presets & Oscilloscope
        # -------------------------------------------------------------
        header_frame = QFrame()
        header_frame.setObjectName("synth_header")
        h_layout = QHBoxLayout(header_frame)
        h_layout.setContentsMargins(9, 1, 8, 1)
        h_layout.setSpacing(12)

        # Logo & Titre
        v_title = QVBoxLayout()
        v_title.setSpacing(2)
        lbl_title = QLabel("NovaSynth")
        lbl_title.setObjectName("synth_title")
        lbl_sub = QLabel("Polyphonique · 10 sorties stéréo")
        lbl_sub.setObjectName("synth_caption")
        v_title.addWidget(lbl_title)
        v_title.addWidget(lbl_sub)
        h_layout.addLayout(v_title)

        # Sélecteur de Presets (intégré dans un conteneur dédié)
        self.preset_container = QWidget()
        v_preset = QVBoxLayout(self.preset_container)
        v_preset.setContentsMargins(0, 0, 0, 0)
        v_preset.setSpacing(2)
        v_preset.addWidget(QLabel("Preset Sonore :"))
        h_preset_bar = QHBoxLayout()
        h_preset_bar.setSpacing(4)

        self.combo_presets = QComboBox()
        self.btn_save_preset = QPushButton()
        self.btn_save_preset.setProperty("synthArt", "preset-save")
        self.btn_save_preset.setProperty("synthGlyph", "save")
        self.btn_save_preset.setAccessibleName("Enregistrer le preset")
        self.btn_save_preset.setToolTip("Enregistrer le timbre actuel sous forme de preset")
        self.btn_save_preset.setFixedWidth(32)
        self.btn_save_preset.clicked.connect(self._save_current_preset)

        h_preset_bar.addWidget(self.combo_presets, stretch=1)
        h_preset_bar.addWidget(self.btn_save_preset)
        v_preset.addLayout(h_preset_bar)
        h_layout.addWidget(self.preset_container)

        self._populate_presets_combo()
        self.combo_presets.currentIndexChanged.connect(self._on_preset_selected)

        # Oscilloscope cybernétique
        self.scope = CyberOscilloscope()
        h_layout.addWidget(_with_bezel(self.scope, "synth_screen_bezel", 2), stretch=1)
        self.appearance_button = QPushButton()
        self.appearance_button.setObjectName("synth_appearance")
        self.appearance_button.setProperty("synthArt", "theme")
        self.appearance_button.setProperty("synthGlyph", "switch")
        self.appearance_button.setFixedWidth(112)
        self.appearance_button.clicked.connect(self._toggle_skin)
        h_layout.addWidget(self.appearance_button, alignment=Qt.AlignTop)

        main_layout.addWidget(header_frame)

        self.pages = QTabWidget()
        self.pages.tabBar().setDrawBase(False)
        self.vent = QLabel()
        self.vent.setFixedSize(196, 26)
        self.vent.setAlignment(Qt.AlignRight | Qt.AlignVCenter)
        self.pages.setCornerWidget(self.vent, Qt.TopRightCorner)
        synth_page = QWidget()
        center_row = QHBoxLayout(synth_page)
        center_row.setContentsMargins(0, 3, 0, 0)
        center_row.setSpacing(10)
        self.pages.addTab(synth_page, "Synthèse")
        self.fx_panel = SynthEffectsPanel(self.plugin, self._on_effects_changed)
        self.pages.addTab(self.fx_panel, "Effets")

        # --- Colonne Gauche : Stacking de Couches Sonores (Layers) ---
        group_layers = QGroupBox("COUCHES SONORES")
        group_layers.setObjectName("synth_layers")
        group_layers.setMinimumWidth(365)
        v_layers = QVBoxLayout(group_layers)
        v_layers.setContentsMargins(8, 7, 8, 8)
        v_layers.setSpacing(5)

        # En-tête des colonnes du tableau des couches
        hdr_widget = QWidget()
        h_hdr = QHBoxLayout(hdr_widget)
        h_hdr.setContentsMargins(9, 2, 5, 2)
        h_hdr.setSpacing(4)
        lbl_h1 = QLabel("COUCHE / TIMBRE")
        lbl_h1.setObjectName("synth_caption")
        lbl_h1.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
        lbl_h_wave = QLabel("ONDE")
        lbl_h_wave.setObjectName("synth_caption")
        lbl_h_wave.setFixedWidth(83)
        lbl_h2 = QLabel("SORTIE")
        lbl_h2.setObjectName("synth_caption")
        lbl_h2.setFixedWidth(65)
        lbl_h3 = QLabel("M")
        lbl_h3.setToolTip("Mute : Couper le son de cette couche")
        lbl_h3.setObjectName("synth_caption")
        lbl_h3.setFixedWidth(23)
        lbl_h3.setAlignment(Qt.AlignCenter)
        lbl_h4 = QLabel("S")
        lbl_h4.setToolTip("Solo : Écouter uniquement cette couche")
        lbl_h4.setObjectName("synth_caption")
        lbl_h4.setFixedWidth(23)
        lbl_h4.setAlignment(Qt.AlignCenter)
        self.delete_header = QLabel()
        self.delete_header.setToolTip("Supprimer cette couche sonore")
        self.delete_header.setAlignment(Qt.AlignCenter)
        self.delete_header.setFixedWidth(23)
        h_hdr.addWidget(lbl_h1, stretch=1)
        h_hdr.addWidget(lbl_h_wave)
        h_hdr.addWidget(lbl_h2)
        h_hdr.addWidget(lbl_h3)
        h_hdr.addWidget(lbl_h4)
        h_hdr.addWidget(self.delete_header)
        v_layers.addWidget(hdr_widget)

        self.scroll_layers = QScrollArea()
        self.scroll_layers.setObjectName("synth_layer_scroll")
        self.scroll_layers.viewport().setObjectName("synth_layer_scroll_viewport")
        self.scroll_layers.setWidgetResizable(True)
        self.scroll_layers.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.layer_container = QWidget()
        self.layer_container.setObjectName("synth_layer_list")
        self.layer_vbox = QVBoxLayout(self.layer_container)
        self.layer_vbox.setContentsMargins(0, 0, 0, 0)
        self.layer_vbox.setSpacing(4)
        self.scroll_layers.setWidget(self.layer_container)
        v_layers.addWidget(self.scroll_layers, stretch=1)

        # Boutons d'action Couches
        h_layer_btns = QHBoxLayout()
        self.btn_add_layer = QPushButton("+ Ajouter")
        self.btn_add_layer.setProperty("synthArt", "add")
        self.btn_add_layer.setMinimumHeight(28)
        self.btn_add_layer.setToolTip("Ajouter une couche sonore")
        self.btn_add_layer.clicked.connect(self._on_add_layer_clicked)

        # Menu déroulant rapide pour choisir directement la forme d'onde à l'ajout
        self.btn_add_wave = QPushButton()
        self.btn_add_wave.setProperty("synthArt", "mute")
        self.btn_add_wave.setProperty("synthGlyph", "down")
        self.btn_add_wave.setAccessibleName("Ajouter une couche avec une forme d’onde")
        self.btn_add_wave.setProperty("synthCompact", True)
        self.btn_add_wave.setFixedWidth(30)
        self.btn_add_wave.setMinimumHeight(28)
        self.btn_add_wave.setToolTip("Ajouter une couche sonore avec une forme d'onde spécifique...")
        self.menu_add_wave = QMenu(self)
        for w_id, w_name, w_ico in WAVEFORM_ITEMS_FULL:
            act = self.menu_add_wave.addAction(f"{w_ico}  Ajouter Couche {w_name}")
            act.triggered.connect(lambda checked=False, wid=w_id: self._on_add_layer_with_waveform(wid))
        self.btn_add_wave.setMenu(self.menu_add_wave)

        self.btn_dup_layer = QPushButton("Dupliquer")
        self.btn_dup_layer.setProperty("synthArt", "duplicate")
        self.btn_dup_layer.setMinimumHeight(28)
        self.btn_dup_layer.clicked.connect(self._on_dup_layer_clicked)
        h_layer_btns.addWidget(self.btn_add_layer)
        h_layer_btns.addWidget(self.btn_add_wave)
        h_layer_btns.addWidget(self.btn_dup_layer)
        v_layers.addLayout(h_layer_btns)

        center_row.addWidget(group_layers, stretch=4)

        # --- Colonne Droite : Sound Sculpting de la couche sélectionnée ---
        group_sculpt = QGroupBox("COUCHE SÉLECTIONNÉE")
        group_sculpt.setObjectName("synth_controls")
        v_sculpt = QVBoxLayout(group_sculpt)
        v_sculpt.setContentsMargins(9, 7, 9, 8)
        v_sculpt.setSpacing(5)

        # -------------------------------------------------------------
        # En-tête Couche Active & Sélecteur Forme d'Onde en haut à droite
        # -------------------------------------------------------------
        header_layer_bar = QFrame()
        header_layer_bar.setObjectName("header_layer_bar")
        header_layer_bar.setFixedHeight(34)
        h_layer_bar = QHBoxLayout(header_layer_bar)
        h_layer_bar.setContentsMargins(10, 4, 10, 4)
        h_layer_bar.setSpacing(10)

        self.lbl_selected_layer_badge = QLabel("●")
        self.lbl_selected_layer_badge.setStyleSheet("color: #00f0ff; font-weight: bold; font-size: 11px; border: none; background: transparent;")
        self.lbl_selected_layer_name = QLabel("Layer 1")
        self.lbl_selected_layer_name.setObjectName("synth_readout")
        h_layer_bar.addWidget(self.lbl_selected_layer_badge)
        self.lbl_selected_layer_name.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
        h_layer_bar.addWidget(self.lbl_selected_layer_name, 1)

        # En haut à droite : Sélecteur de Forme d'Onde
        lbl_wave_prompt = QLabel("Forme d’onde")
        lbl_wave_prompt.setObjectName("synth_label")
        h_layer_bar.addWidget(lbl_wave_prompt)

        self.combo_wave = QComboBox()
        self.combo_wave.setFixedSize(210, 27)
        for wave_id, wave_name, wave_icon in WAVEFORM_ITEMS_FULL:
            self.combo_wave.addItem(f"{wave_icon} {wave_name}", userData=wave_id)

        self.combo_wave.setToolTip("Choisir la forme d'onde sonore de l'oscillateur pour cette couche")
        self.combo_wave.currentIndexChanged.connect(self._on_wave_combo_changed)
        h_layer_bar.addWidget(self.combo_wave)

        v_sculpt.addWidget(header_layer_bar)

        # -------------------------------------------------------------
        # Ligne Paramètres Oscillateur : Octave, Demi-tons, Volume, Pan, Sortie
        # -------------------------------------------------------------
        row_osc = QHBoxLayout()
        row_osc.setSpacing(5)

        # Octave
        self.slider_octave = SynthKnob("Octave", 44)
        self.slider_octave.setRange(-3, 3)
        self.combo_oct = QComboBox()
        self.combo_oct.setProperty("synthCompact", True)
        self.combo_oct.setAccessibleName("Sélection d’octave")
        self.combo_oct.setFixedSize(45, 25)
        for octave in range(-3, 4):
            self.combo_oct.addItem(f"{octave:+d}" if octave else "0", userData=octave)
        self.slider_octave.valueChanged.connect(lambda value: self.combo_oct.setCurrentIndex(self.combo_oct.findData(value)))
        self.combo_oct.currentIndexChanged.connect(self._on_oct_changed)
        row_osc.addLayout(_knob_column("OCTAVE", self.slider_octave, self.combo_oct))

        # Demi-tons
        self.slider_semi = SynthKnob("Demi-tons", 44)
        self.slider_semi.setRange(-12, 12)
        self.slider_semi.valueChanged.connect(self._on_semi_changed)
        self.lbl_semi_val = QLabel("0 st")
        self.lbl_semi_val.setObjectName("synth_number")
        self.lbl_semi_val.setMinimumWidth(42)
        self.lbl_semi_val.setAlignment(Qt.AlignCenter)
        row_osc.addLayout(_knob_column("DEMI-TONS", self.slider_semi, self.lbl_semi_val))

        # Volume Couche
        self.slider_lvol = SynthKnob("Volume de la couche", 44)
        self.slider_lvol.setRange(0, 150)
        self.slider_lvol.valueChanged.connect(self._on_lvol_changed)
        self.lbl_lvol_val = QLabel("80%")
        self.lbl_lvol_val.setObjectName("synth_number")
        self.lbl_lvol_val.setMinimumWidth(42)
        self.lbl_lvol_val.setAlignment(Qt.AlignCenter)
        row_osc.addLayout(_knob_column("VOLUME", self.slider_lvol, self.lbl_lvol_val))

        # Panoramique
        self.slider_lpan = SynthKnob("Panoramique", 44)
        self.slider_lpan.setRange(-100, 100)
        self.slider_lpan.valueChanged.connect(self._on_lpan_changed)
        self.lbl_lpan_val = QLabel("C")
        self.lbl_lpan_val.setObjectName("synth_number")
        self.lbl_lpan_val.setMinimumWidth(42)
        self.lbl_lpan_val.setAlignment(Qt.AlignCenter)
        row_osc.addLayout(_knob_column("PANORAMIQUE", self.slider_lpan, self.lbl_lpan_val))

        # Sortie Stéréo (1 à 10)
        v_bus = QVBoxLayout()
        v_bus.setSpacing(1)
        lbl_bus = QLabel("SORTIE STÉRÉO")
        lbl_bus.setObjectName("synth_label")
        v_bus.addWidget(lbl_bus, alignment=Qt.AlignHCenter)
        self.combo_bus = QComboBox()
        self.combo_bus.setFixedHeight(26)
        for b_i in range(10):
            self.combo_bus.addItem(f"Sortie {b_i + 1} (Bus {b_i})", userData=b_i)
        self.combo_bus.currentIndexChanged.connect(self._on_bus_changed)
        v_bus.addStretch(1)
        v_bus.addWidget(self.combo_bus)
        v_bus.addStretch(1)
        row_osc.addLayout(v_bus)

        v_sculpt.addLayout(row_osc)

        # Ligne 2 : Filtre et Enveloppe ADSR (Visualisateurs & Sliders)
        row_dsp = QHBoxLayout()
        row_dsp.setSpacing(10)

        # Section Filtre
        v_filt_col = QVBoxLayout()
        self.filter_view = FilterCurveWidget()
        self.filter_view.setMinimumHeight(62)
        self.filter_view.filter_changed.connect(self._on_filter_view_dragged)
        v_filt_col.addWidget(_with_bezel(self.filter_view, "synth_graph_bezel", 1), 1)

        h_filt_ctrls = QHBoxLayout()
        self.combo_ftype = QComboBox()
        self.combo_ftype.addItems(["Lowpass", "Highpass", "Bandpass", "Notch"])
        self.combo_ftype.currentTextChanged.connect(self._on_filter_type_changed)
        h_filt_ctrls.addWidget(self.combo_ftype)

        # Cutoff
        self.slider_cutoff = SynthKnob("Fréquence de coupure", 35)
        self.slider_cutoff.setRange(20, 15000)
        self.slider_cutoff.valueChanged.connect(self._on_cutoff_changed)
        h_filt_ctrls.addWidget(QLabel("Cutoff:"))
        h_filt_ctrls.addWidget(self.slider_cutoff)

        # Resonance
        self.slider_res = SynthKnob("Résonance", 35)
        self.slider_res.setRange(2, 50)
        self.slider_res.valueChanged.connect(self._on_res_changed)
        h_filt_ctrls.addWidget(QLabel("Res:"))
        h_filt_ctrls.addWidget(self.slider_res)

        v_filt_col.addLayout(h_filt_ctrls)
        row_dsp.addLayout(v_filt_col, stretch=1)

        # Section ADSR
        v_adsr_col = QVBoxLayout()
        self.adsr_view = InteractiveADSRWidget()
        self.adsr_view.setMinimumHeight(62)
        self.adsr_view.adsr_changed.connect(self._on_adsr_view_dragged)
        v_adsr_col.addWidget(_with_bezel(self.adsr_view, "synth_graph_bezel", 1), 1)

        h_adsr_ctrls = QHBoxLayout()
        # Attack
        self.slider_att = SynthKnob("Attaque", 35)
        self.slider_att.setRange(1, 2000)  # ms
        self.slider_att.valueChanged.connect(self._on_adsr_changed)
        h_adsr_ctrls.addWidget(QLabel("A:"))
        h_adsr_ctrls.addWidget(self.slider_att)

        # Decay
        self.slider_dec = SynthKnob("Déclin", 35)
        self.slider_dec.setRange(5, 3000)
        self.slider_dec.valueChanged.connect(self._on_adsr_changed)
        h_adsr_ctrls.addWidget(QLabel("D:"))
        h_adsr_ctrls.addWidget(self.slider_dec)

        # Sustain
        self.slider_sus = SynthKnob("Sustain", 35)
        self.slider_sus.setRange(0, 100)
        self.slider_sus.valueChanged.connect(self._on_adsr_changed)
        h_adsr_ctrls.addWidget(QLabel("S:"))
        h_adsr_ctrls.addWidget(self.slider_sus)

        # Release
        self.slider_rel = SynthKnob("Relâchement", 35)
        self.slider_rel.setRange(5, 4000)
        self.slider_rel.valueChanged.connect(self._on_adsr_changed)
        h_adsr_ctrls.addWidget(QLabel("R:"))
        h_adsr_ctrls.addWidget(self.slider_rel)

        v_adsr_col.addLayout(h_adsr_ctrls)
        row_dsp.addLayout(v_adsr_col, stretch=1)

        v_sculpt.addLayout(row_dsp, 1)
        center_row.addWidget(group_sculpt, stretch=6)

        main_layout.addWidget(self.pages, stretch=1)

        # -------------------------------------------------------------
        # 3. Sortie et clavier d'écoute communs aux deux onglets
        # -------------------------------------------------------------
        bottom_frame = QFrame()
        bottom_frame.setObjectName("synth_output")
        bot_layout = QHBoxLayout(bottom_frame)
        bot_layout.setContentsMargins(9, 2, 9, 2)
        bot_layout.setSpacing(12)

        bot_layout.addWidget(QLabel("Niveau de sortie"))
        self.slider_master = SynthKnob("Niveau de sortie", 40)
        self.slider_master.setRange(0, 200)
        self.slider_master.setAccessibleName("Niveau de sortie")
        self.slider_master.valueChanged.connect(self._on_master_vol_changed)
        bot_layout.addWidget(self.slider_master)
        self.lbl_master_value = QLabel()
        self.lbl_master_value.setObjectName("synth_number")
        self.lbl_master_value.setMinimumWidth(54)
        self.lbl_master_value.setAlignment(Qt.AlignCenter)
        bot_layout.addWidget(self.lbl_master_value)
        bot_layout.addStretch(3)

        main_layout.addWidget(bottom_frame)

        # Clavier d'écoute temps réel
        self.audition_keys = MiniAuditionKeyboard(self._on_audition_note)
        main_layout.addWidget(_with_bezel(self.audition_keys, "synth_keybed", 1))

    def _toggle_skin(self):
        self._skin_id = "aluminum" if self._skin_id == "walnut" else "walnut"
        self._settings.setValue(SKIN_SETTING, self._skin_id)
        self._apply_skin()

    def _apply_skin(self):
        skin = SKINS[self._skin_id]
        self.setStyleSheet(skin.stylesheet())
        self.faceplate.set_skin(skin)
        self.audition_keys.set_skin(skin)
        self.vent.setPixmap(skin.pixmap("vent").scaled(184, 24, Qt.IgnoreAspectRatio, Qt.SmoothTransformation))
        self.delete_header.setPixmap(skin.pixmap("glyph-delete").scaled(11, 11, Qt.KeepAspectRatio, Qt.SmoothTransformation))
        for knob in self.findChildren(SynthKnob):
            knob.set_skin(skin)
        next_skin = SKINS["aluminum" if self._skin_id == "walnut" else "walnut"]
        self.appearance_button.setText(skin.name)
        self.appearance_button.setAccessibleName(f"Habillage {skin.name}")
        self.appearance_button.setToolTip(f"Passer à l’habillage {next_skin.name}")
        skin.apply_icons(self.findChildren(QPushButton))
        self._apply_preset_bar_skin(skin)

    def set_preset_bar(self, bar):
        self._preset_bar = bar
        self._apply_preset_bar_skin(SKINS[self._skin_id])

    def _apply_preset_bar_skin(self, skin):
        if self._preset_bar is not None:
            self._preset_bar.setStyleSheet(skin.stylesheet())
            skin.apply_icons(self._preset_bar.findChildren(QPushButton))

    def _sync_all(self):
        if self.plugin.layers and self.selected_layer not in self.plugin.layers:
            self.selected_layer = self.plugin.layers[0]
        elif not self.plugin.layers:
            self.selected_layer = None

        # 1. Mettre à jour la liste des couches sonores
        while self.layer_vbox.count():
            item = self.layer_vbox.takeAt(0)
            if item.widget():
                item.widget().deleteLater()

        self.layer_cards = []
        for l in self.plugin.layers:
            card = LayerCardWidget(
                layer=l,
                on_select=self._select_layer,
                on_mute=self._toggle_mute,
                on_solo=self._toggle_solo,
                on_delete=self._delete_layer,
                on_bus_change=self._on_layer_bus_card_changed,
                on_wave_change=self._on_layer_wave_card_changed,
                parent=self.layer_container
            )
            card.set_selected(l == self.selected_layer)
            self.layer_cards.append(card)
            self.layer_vbox.addWidget(card)

        self.layer_vbox.addStretch(1)

        # 2. Synchroniser les contrôles de la couche sélectionnée
        if self.selected_layer:
            l = self.selected_layer
            self.lbl_selected_layer_badge.setStyleSheet(f"color: {l.color}; font-weight: bold; font-size: 11px;")
            self.lbl_selected_layer_name.setText(l.name)
            self.lbl_selected_layer_name.setToolTip(l.name)

            self.combo_wave.blockSignals(True)
            cur_w = (l.waveform or "saw").lower()
            for idx in range(self.combo_wave.count()):
                if self.combo_wave.itemData(idx) == cur_w:
                    self.combo_wave.setCurrentIndex(idx)
                    break
            self.combo_wave.blockSignals(False)

            with QSignalBlocker(self.combo_oct), QSignalBlocker(self.slider_octave):
                self.combo_oct.setCurrentIndex(self.combo_oct.findData(l.octave))
                self.slider_octave.setValue(l.octave)

            self.slider_semi.blockSignals(True)
            self.slider_semi.setValue(l.semitone)
            self.lbl_semi_val.setText(f"{l.semitone:+d} st")
            self.slider_semi.blockSignals(False)

            self.slider_lvol.blockSignals(True)
            self.slider_lvol.setValue(int(l.volume * 100))
            self.lbl_lvol_val.setText(f"{int(l.volume * 100)}%")
            self.slider_lvol.blockSignals(False)

            self.slider_lpan.blockSignals(True)
            self.slider_lpan.setValue(int(l.pan * 100))
            self.lbl_lpan_val.setText("C" if l.pan == 0 else (f"G{abs(int(l.pan * 100))}" if l.pan < 0 else f"D{int(l.pan * 100)}"))
            self.slider_lpan.blockSignals(False)

            self.combo_bus.blockSignals(True)
            self.combo_bus.setCurrentIndex(l.output_bus)
            self.combo_bus.blockSignals(False)

            # Filtre
            self.combo_ftype.blockSignals(True)
            self.combo_ftype.setCurrentText(l.filter_type.capitalize())
            self.combo_ftype.blockSignals(False)

            self.slider_cutoff.blockSignals(True)
            self.slider_cutoff.setValue(int(l.cutoff))
            self.slider_cutoff.blockSignals(False)

            self.slider_res.blockSignals(True)
            self.slider_res.setValue(int(l.resonance * 10))
            self.slider_res.blockSignals(False)

            self.filter_view.set_filter(l.filter_type, l.cutoff, l.resonance)

            # ADSR
            self.slider_att.blockSignals(True)
            self.slider_att.setValue(int(l.attack * 1000))
            self.slider_att.blockSignals(False)

            self.slider_dec.blockSignals(True)
            self.slider_dec.setValue(int(l.decay * 1000))
            self.slider_dec.blockSignals(False)

            self.slider_sus.blockSignals(True)
            self.slider_sus.setValue(int(l.sustain * 100))
            self.slider_sus.blockSignals(False)

            self.slider_rel.blockSignals(True)
            self.slider_rel.setValue(int(l.release * 1000))
            self.slider_rel.blockSignals(False)

            self.adsr_view.set_adsr(l.attack, l.decay, l.sustain, l.release)

        self.fx_panel.sync()
        master_percent = round(self.plugin.master_volume * 100)
        self.slider_master.blockSignals(True)
        self.slider_master.setValue(master_percent)
        self.slider_master.blockSignals(False)
        self.lbl_master_value.setText(f"{master_percent} %")

        # 4. Synchroniser la sélection du combo des presets
        self.combo_presets.blockSignals(True)
        cur_name = self.plugin.preset_name
        for i in range(self.combo_presets.count()):
            if self.combo_presets.itemData(i) == cur_name:
                self.combo_presets.setCurrentIndex(i)
                break
        self.combo_presets.blockSignals(False)

    def _invalidate_note_cache(self):
        """Invalide le cache des notes pré-calculées quand un paramètre est modifié et notifie le moteur audio temps réel."""
        self._cache_generation += 1
        with self._cache_lock:
            self._note_cache.clear()
        if hasattr(self, "plugin") and hasattr(self.plugin, "notify_modified"):
            self.plugin.notify_modified()
        # Debounce : évite de recalculer des notes lourdes pendant que l'utilisateur déplace un curseur ou un point 2D
        self._prewarm_timer.start(180)

    def _trigger_cache_prewarm(self):
        """Déclenche la pré-génération debouncée des notes de pré-écoute."""
        self._prewarm_timer.start(60)

    def _do_prewarm_worker(self):
        """Pré-génère en tâche de fond les notes principales sans monopoliser le processeur."""
        if self._is_prewarming:
            return

        # Si le moteur audio est en cours de lecture, ne pas exécuter de pré-rendu en tâche de fond
        try:
            from core.audio_engine import get_global_audio_engine
            engine = get_global_audio_engine()
            if engine and getattr(engine, "is_playing", False):
                return
        except Exception:
            pass

        self._is_prewarming = True
        gen = self._cache_generation
        sample_rate, bpm = settings = self._audition_settings()
        with self._cache_lock:
            if self._note_cache_settings != settings:
                self._note_cache.clear()
                self._note_cache_settings = settings

        def worker():
            try:
                # Octave centrale C4-C5 en priorité
                key_notes = [60, 64, 67, 72, 62, 65, 69, 71]
                for p in key_notes:
                    if gen != self._cache_generation:
                        return
                    with self._cache_lock:
                        already = p in self._note_cache
                    if not already:
                        w = self.plugin.render_note(p, duration_sec=0.35, sample_rate=sample_rate, velocity=105, bpm=bpm)
                        with self._cache_lock:
                            if gen == self._cache_generation and settings == self._note_cache_settings:
                                self._note_cache[p] = w
                    # Pause pour laisser respirer le processeur
                    time.sleep(0.01)
            except Exception:
                pass
            finally:
                self._is_prewarming = False

        t = threading.Thread(target=worker, daemon=True)
        t.start()

    def _select_layer(self, layer: SynthLayer):
        self.selected_layer = layer
        self._sync_all()

    def _on_layer_bus_card_changed(self, layer: SynthLayer, bus_idx: int):
        layer.output_bus = bus_idx
        if self.selected_layer == layer:
            self.combo_bus.blockSignals(True)
            self.combo_bus.setCurrentIndex(bus_idx)
            self.combo_bus.blockSignals(False)
        self._invalidate_note_cache()

    def _toggle_mute(self, layer: SynthLayer):
        layer.muted = not layer.muted
        self._invalidate_note_cache()
        self._sync_all()

    def _toggle_solo(self, layer: SynthLayer):
        layer.soloed = not layer.soloed
        self._invalidate_note_cache()
        self._sync_all()

    def _delete_layer(self, layer: SynthLayer):
        if len(self.plugin.layers) <= 1:
            from PySide6.QtWidgets import QMessageBox
            QMessageBox.information(
                self,
                "Empilement de couches",
                "Le synthétiseur doit conserver au moins 1 couche d'oscillateur active."
            )
            return
        self.plugin.remove_layer(layer.layer_id)
        if self.selected_layer == layer:
            self.selected_layer = self.plugin.layers[0]
        self._invalidate_note_cache()
        self._sync_all()

    def _on_add_layer_clicked(self):
        next_bus = min(9, len(self.plugin.layers))
        wave = self.selected_layer.waveform if self.selected_layer else "saw"
        new_l = self.plugin.add_layer(name=f"Layer {len(self.plugin.layers) + 1}", waveform=wave, output_bus=next_bus)
        self.selected_layer = new_l
        self._invalidate_note_cache()
        self._sync_all()

    def _on_add_layer_with_waveform(self, waveform: str):
        next_bus = min(9, len(self.plugin.layers))
        wave_clean = waveform.capitalize()
        new_l = self.plugin.add_layer(name=f"Layer {len(self.plugin.layers) + 1} ({wave_clean})", waveform=waveform, output_bus=next_bus)
        self.selected_layer = new_l
        self._invalidate_note_cache()
        self._sync_all()

    def _on_dup_layer_clicked(self):
        if self.selected_layer:
            dup = self.plugin.duplicate_layer(self.selected_layer.layer_id)
            if dup:
                self.selected_layer = dup
                self._invalidate_note_cache()
                self._sync_all()

    def _on_wave_combo_changed(self, idx: int):
        if self.selected_layer:
            wave = self.combo_wave.itemData(idx)
            if wave and self.selected_layer.waveform != wave:
                self.selected_layer.waveform = wave
                self._invalidate_note_cache()
                for card in self.layer_cards:
                    if card.layer == self.selected_layer:
                        card._sync_combo_wave()
                        break

    def _on_layer_wave_card_changed(self, layer: SynthLayer, wave: str):
        layer.waveform = wave
        if self.selected_layer != layer:
            self._select_layer(layer)
        else:
            self.combo_wave.blockSignals(True)
            for idx in range(self.combo_wave.count()):
                if self.combo_wave.itemData(idx) == wave.lower():
                    self.combo_wave.setCurrentIndex(idx)
                    break
            self.combo_wave.blockSignals(False)
            self._invalidate_note_cache()

    def _on_wave_changed(self, text: str):
        if self.selected_layer:
            w = text.lower().strip()
            for token in ["supersaw", "saw", "square", "sine", "triangle", "noise", "fm"]:
                if token in w:
                    w = token
                    break
            self.selected_layer.waveform = w
            self._invalidate_note_cache()
            self._sync_all()

    def _on_oct_changed(self, index: int):
        if self.selected_layer and index >= 0:
            self.selected_layer.octave = int(self.combo_oct.itemData(index))
            self._invalidate_note_cache()
            self._sync_all()

    def _on_semi_changed(self, val: int):
        if self.selected_layer:
            self.selected_layer.semitone = val
            self.lbl_semi_val.setText(f"{val:+d} st")
            self._invalidate_note_cache()

    def _on_lvol_changed(self, val: int):
        if self.selected_layer:
            self.selected_layer.volume = val / 100.0
            self.lbl_lvol_val.setText(f"{val}%")
            self._invalidate_note_cache()

    def _on_lpan_changed(self, val: int):
        if self.selected_layer:
            self.selected_layer.pan = val / 100.0
            self.lbl_lpan_val.setText("C" if val == 0 else (f"G{abs(val)}" if val < 0 else f"D{val}"))
            self._invalidate_note_cache()

    def _on_bus_changed(self, index: int):
        if self.selected_layer:
            self.selected_layer.output_bus = index
            self._invalidate_note_cache()
            self._sync_all()

    def _on_filter_type_changed(self, text: str):
        if self.selected_layer:
            self.selected_layer.filter_type = text.lower()
            self.filter_view.set_filter(self.selected_layer.filter_type, self.selected_layer.cutoff, self.selected_layer.resonance)
            self._invalidate_note_cache()

    def _on_cutoff_changed(self, val: int):
        if self.selected_layer:
            self.selected_layer.cutoff = float(val)
            self.filter_view.set_filter(self.selected_layer.filter_type, self.selected_layer.cutoff, self.selected_layer.resonance)
            self._invalidate_note_cache()

    def _on_res_changed(self, val: int):
        if self.selected_layer:
            self.selected_layer.resonance = val / 10.0
            self.filter_view.set_filter(self.selected_layer.filter_type, self.selected_layer.cutoff, self.selected_layer.resonance)
            self._invalidate_note_cache()

    def _on_filter_view_dragged(self, cutoff: float, res: float):
        """Mise à jour en temps réel bidirectionnelle lors du glisser-déplacer 2D sur le filtre."""
        if self.selected_layer:
            self.selected_layer.cutoff = cutoff
            self.selected_layer.resonance = res
            self.slider_cutoff.blockSignals(True)
            self.slider_cutoff.setValue(int(cutoff))
            self.slider_cutoff.blockSignals(False)

            self.slider_res.blockSignals(True)
            self.slider_res.setValue(int(res * 10))
            self.slider_res.blockSignals(False)
            self._invalidate_note_cache()

    def _on_adsr_changed(self):
        if self.selected_layer:
            self.selected_layer.attack = self.slider_att.value() / 1000.0
            self.selected_layer.decay = self.slider_dec.value() / 1000.0
            self.selected_layer.sustain = self.slider_sus.value() / 100.0
            self.selected_layer.release = self.slider_rel.value() / 1000.0
            self.adsr_view.set_adsr(
                self.selected_layer.attack,
                self.selected_layer.decay,
                self.selected_layer.sustain,
                self.selected_layer.release
            )
            self._invalidate_note_cache()

    def _on_adsr_view_dragged(self, a: float, d: float, s: float, r: float):
        """Mise à jour en temps réel bidirectionnelle lors du glisser-déplacer 2D sur l'enveloppe ADSR."""
        if self.selected_layer:
            self.selected_layer.attack = a
            self.selected_layer.decay = d
            self.selected_layer.sustain = s
            self.selected_layer.release = r

            self.slider_att.blockSignals(True)
            self.slider_att.setValue(int(a * 1000))
            self.slider_att.blockSignals(False)

            self.slider_dec.blockSignals(True)
            self.slider_dec.setValue(int(d * 1000))
            self.slider_dec.blockSignals(False)

            self.slider_sus.blockSignals(True)
            self.slider_sus.setValue(int(s * 100))
            self.slider_sus.blockSignals(False)

            self.slider_rel.blockSignals(True)
            self.slider_rel.setValue(int(r * 1000))
            self.slider_rel.blockSignals(False)

            self._invalidate_note_cache()

    def _populate_presets_combo(self):
        self.combo_presets.blockSignals(True)
        self.combo_presets.clear()
        try:
            from core.preset_manager import global_preset_manager
            presets = global_preset_manager.list_presets(self.plugin.plugin_type_id, self.plugin)
            for p in presets:
                prefix = "⚡ " if p.is_factory else "💾 "
                self.combo_presets.addItem(f"{prefix}{p.name}", p.name)
        except Exception:
            for pname in self.plugin.get_factory_presets().keys():
                self.combo_presets.addItem(f"⚡ {pname}", pname)

        cur_name = self.plugin.preset_name
        for i in range(self.combo_presets.count()):
            if self.combo_presets.itemData(i) == cur_name:
                self.combo_presets.setCurrentIndex(i)
                break
        self.combo_presets.blockSignals(False)

    def _save_current_preset(self):
        from core.preset_manager import global_preset_manager
        cur_name = getattr(self.plugin, "preset_name", "Mon Preset")
        default_name = f"{cur_name} (User)" if global_preset_manager.is_factory_preset(self.plugin, cur_name) else cur_name

        name, ok = QInputDialog.getText(self, "Enregistrer Preset", "Nom du preset synthétiseur :", text=default_name)
        if ok and name.strip():
            pname = name.strip()
            # 1. Vérification stricte anti-écrasement des presets d'origine (usine)
            if global_preset_manager.is_factory_preset(self.plugin, pname):
                QMessageBox.warning(
                    self,
                    "Preset d'usine protégé",
                    f"Le preset '{pname}' est un preset d'origine (usine) protégé et ne peut pas être écrasé.\n\n"
                    f"Veuillez choisir un nom de preset utilisateur distinct (ex: '{pname} (User)' ou '{pname} Custom')."
                )
                return

            # 2. Confirmation si un preset utilisateur existe déjà
            p_id = getattr(self.plugin, "plugin_type_id", "novadaw.synth")
            if global_preset_manager.preset_exists(p_id, pname):
                reply = QMessageBox.question(
                    self,
                    "Remplacer le preset",
                    f"Un preset utilisateur nommé '{pname}' existe déjà.\nVoulez-vous le remplacer ?",
                    QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                    QMessageBox.StandardButton.No
                )
                if reply != QMessageBox.StandardButton.Yes:
                    return

            try:
                global_preset_manager.save_preset(p_id, pname, self.plugin.to_dict())
                self.plugin.preset_name = pname
                self._populate_presets_combo()

                # Notifier la fenêtre parente NativePluginDialog si intégrée
                p = self.parent()
                while p and not hasattr(p, "_populate_presets"):
                    p = p.parent() if hasattr(p, "parent") else None
                if p and hasattr(p, "_populate_presets"):
                    p._populate_presets(select_name=pname)

                QMessageBox.information(
                    self,
                    "Preset Enregistré",
                    f"Le preset utilisateur '{pname}' a été enregistré avec succès."
                )
            except Exception as e:
                QMessageBox.warning(self, "Erreur", f"Impossible d'enregistrer le preset : {e}")

    def _on_preset_selected(self, index_or_name: Any):
        if isinstance(index_or_name, int):
            if index_or_name < 0:
                return
            pname = self.combo_presets.itemData(index_or_name)
            if not pname:
                pname = self.combo_presets.currentText()
        else:
            pname = str(index_or_name)

        if pname and (pname.startswith("⚡ ") or pname.startswith("💾 ")):
            pname = pname[2:]

        if not pname:
            return

        self.plugin.apply_preset(pname)
        if self.plugin.layers:
            self.selected_layer = self.plugin.layers[0]
        self._invalidate_note_cache()
        self._sync_all()

        # Synchroniser la fenêtre hôte NativePluginDialog si présente
        p = self.parent()
        while p and not hasattr(p, "combo_presets"):
            p = p.parent() if hasattr(p, "parent") else None
        if p and hasattr(p, "combo_presets") and hasattr(p, "_populate_presets"):
            for idx in range(p.combo_presets.count()):
                d = p.combo_presets.itemData(idx)
                if d and d.get("name", "").lower() == pname.lower():
                    if p.combo_presets.currentIndex() != idx:
                        p.combo_presets.blockSignals(True)
                        p.combo_presets.setCurrentIndex(idx)
                        p.combo_presets.blockSignals(False)
                    break

    def _on_effects_changed(self):
        self._invalidate_note_cache()
        parent = self.parentWidget()
        while parent is not None:
            set_dirty = getattr(parent, "set_dirty", None)
            if callable(set_dirty):
                set_dirty(True)
                break
            parent = parent.parentWidget()

    def _on_master_vol_changed(self, val: int):
        with self.plugin._dsp_lock:
            self.plugin.master_volume = val / 100.0
        self.lbl_master_value.setText(f"{val} %")
        self._on_effects_changed()

    def _audition_settings(self) -> tuple[int, float]:
        from core.audio_engine import get_global_audio_engine
        engine = get_global_audio_engine()
        bpm = 120.0
        sample_rate = 44100
        if engine is not None:
            if engine.project is not None and self.plugin.delay.enabled and self.plugin.delay_division != "free":
                bpm = max(20.0, engine.project.bpm)
            if getattr(engine._stream, "active", False):
                sample_rate = engine.sample_rate
        return sample_rate, bpm

    def _on_audition_note(self, pitch: int):
        """Déclenche immédiatement l'audio d'une note (réponse instantanée < 1ms via cache) et anime l'oscilloscope."""
        sample_rate, bpm = settings = self._audition_settings()
        with self._cache_lock:
            if self._note_cache_settings != settings:
                self._note_cache.clear()
                self._note_cache_settings = settings
            wave = self._note_cache.get(pitch)
            generation = self._cache_generation

        if wave is None:
            wave = self.plugin.render_note(pitch, duration_sec=0.35, sample_rate=sample_rate, velocity=105, bpm=bpm)
            with self._cache_lock:
                if generation == self._cache_generation and settings == self._note_cache_settings:
                    self._note_cache[pitch] = wave

        self.scope.set_audio_data(wave[:sample_rate // 20])

        from plugins.base import play_plugin_audition
        play_plugin_audition(
            self.plugin,
            wave,
            widget=self,
            choke_group=0,
            fallback_player=LowLatencySynthAudition.get_instance().play,
        )
