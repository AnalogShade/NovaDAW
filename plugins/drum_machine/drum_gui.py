"""Nova Drums editor and its pad audition player."""
import threading
from pathlib import Path
from typing import Any, Dict, List, Optional

import numpy as np
from PySide6.QtCore import QRect, QSize, QSignalBlocker, QTimer, Qt
from PySide6.QtGui import QColor, QTransform
from PySide6.QtWidgets import QFileDialog, QLabel, QMenu, QWidget

from plugins.drum_machine.drum_plugin import DrumMachinePlugin, DrumPad
from plugins.drum_machine.drum_skin import (
    FACE_SIZE, IVORY, KIT_RECT, DrumButton, DrumCombo, DrumFader, DrumKit, DrumReverbSwitch,
    PadButton, RamDisplay, WaveformDisplay, art, scale_art,
)


class LowLatencySoundPlayer:
    """
    Lecteur audio temps réel persistant ultra-faible latence (< 8ms) avec polyphonie complète.
    Maintient un flux de sortie actif permanent, éliminant le délai de 200ms de sd.play().
    Prend en charge le mélange simultané de plusieurs pads (cymbales + caisse claire) et le choke group.
    """
    _instance: Optional['LowLatencySoundPlayer'] = None

    @classmethod
    def get_instance(cls) -> 'LowLatencySoundPlayer':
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

    def play(self, buffer: np.ndarray, choke_group: int = 0):
        if buffer is None or len(buffer) == 0:
            return

        if self._ensure_stream():
            with self._lock:
                if choke_group > 0:
                    for v in self._voices:
                        if v.get("choke_group") == choke_group:
                            buf = v["buffer"]
                            cur = v["cursor"]
                            rem = len(buf) - cur
                            if rem > 0:
                                fade_len = min(rem, int(0.005 * self.sample_rate))
                                buf[cur:cur + fade_len] *= np.linspace(1.0, 0.0, fade_len)[:, None]
                                v["buffer"] = buf[:cur + fade_len]

                self._voices.append({
                    "buffer": np.ascontiguousarray(buffer, dtype=np.float32),
                    "cursor": 0,
                    "choke_group": choke_group
                })
            return

        # Secours
        try:
            import sounddevice as sd
            sd.play(buffer, self.sample_rate)
        except Exception:
            pass

    def _audio_callback(self, outdata, frames, time_info, status):
        outdata.fill(0.0)
        with self._lock:
            if not self._voices:
                return
            surviving = []
            for v in self._voices:
                buf = v["buffer"]
                cur = v["cursor"]
                avail = len(buf) - cur
                to_copy = min(frames, avail)
                if to_copy > 0:
                    outdata[:to_copy] += buf[cur:cur + to_copy]
                    v["cursor"] += to_copy
                if v["cursor"] < len(buf):
                    surviving.append(v)
            self._voices = surviving

    def close(self):
        with self._lock:
            self._voices.clear()
        if self._stream:
            try:
                self._stream.stop()
                self._stream.close()
            except Exception:
                pass
            self._stream = None


class DrumMachineWidget(QWidget):
    """The hardware faceplate and the instrument’s existing sound controls."""

    def __init__(self, plugin: DrumMachinePlugin, parent=None):
        super().__init__(parent)
        self.plugin = plugin
        self.selected_pad = self.plugin.pads[0] if self.plugin.pads else None
        self.setWindowTitle(f"{self.plugin.name} - Studio Drum Sampler")
        self.setFocusPolicy(Qt.StrongFocus)
        self.setMinimumSize(840, 560)
        self.setStyleSheet("""
            QMenu, QComboBox QAbstractItemView {
                background-color: #272320;
                color: #f1e5ce;
                border: 1px solid #776754;
                selection-background-color: #3b5257;
                selection-color: #fff1db;
                font-family: Georgia;
                font-size: 13px;
            }
            QMenu::item { padding: 6px 20px; }
            QMenu::item:selected { background-color: #3b5257; }
            QMenu::item:disabled { color: #c0ab8b; }
            QMenu::separator { height: 1px; background: #675849; margin: 3px 7px; }
            QComboBox QAbstractItemView::item { min-height: 26px; }
        """)
        self._face = art("faceplate")
        self._face_rect = QRect()
        self._parts = []
        self._build_header()
        self._build_kit()
        self._build_pad_panel()
        self._build_reverb()
        self.resize(self.sizeHint())
        self._fit_faceplate()
        self._sync_all_controls()

        self.cache_timer = QTimer(self, interval=200)
        self.cache_timer.timeout.connect(self._update_cache_badge)
        self.cache_timer.start()

    def sizeHint(self):
        return QSize(1152, 768)

    def _place(self, widget, area, typography=None):
        if widget.parentWidget() is None:
            widget.setParent(self)
        self._parts.append((widget, area, typography))
        return widget

    def _label(self, text, area, size, *, color=IVORY, bold=False, alignment=Qt.AlignVCenter):
        label = QLabel(text, self)
        label.setAlignment(alignment)
        return self._place(label, area, (size, color, bold))

    def _fit_faceplate(self):
        scale = min(self.width() / FACE_SIZE.width(), self.height() / FACE_SIZE.height())
        dx = (self.width() - FACE_SIZE.width() * scale) / 2
        dy = (self.height() - FACE_SIZE.height() * scale) / 2
        transform = QTransform(scale, 0, 0, scale, dx, dy)
        self._face_rect = transform.mapRect(QRect(0, 0, FACE_SIZE.width(), FACE_SIZE.height()))
        for widget, area, typography in self._parts:
            geometry = transform.mapRect(area)
            if widget.parentWidget() is self.preset_container:
                geometry.translate(-self.preset_container.pos())
            widget.setGeometry(geometry)
            if typography:
                size, color, bold = typography
                style = (
                    f"background: transparent; color: {color}; font-family: Georgia;"
                    f"font-size: {round(size * scale)}px; font-weight: {'bold' if bold else 'normal'};"
                )
                if widget.styleSheet() != style:
                    widget.setStyleSheet(style)
        self.update()

    def resizeEvent(self, event):
        self._fit_faceplate()
        super().resizeEvent(event)

    def paintEvent(self, event):
        painter = scale_art(self)
        painter.fillRect(self.rect(), QColor("#15120f"))
        painter.drawPixmap(self._face_rect, self._face)

    def _build_header(self):
        # NativePluginDialog uses these same widgets and supplies the preset actions.
        self.preset_container = self._place(QWidget(self), QRect(399, 13, 721, 59))
        self.preset_container.setObjectName("native_plugin_preset_bar")
        self.combo_preset = self._place(
            DrumCombo("preset-select", "Preset Nova Drums", self.preset_container),
            QRect(399, 13, 273, 56),
        )
        self.combo_preset.addItems(list(self.plugin.get_factory_presets()))
        self.combo_preset.setCurrentText(self.plugin.preset_name)
        self.combo_preset.setToolTip(self.combo_preset.currentText())
        self.combo_preset.currentTextChanged.connect(self._on_preset_changed)
        self.preset_buttons = tuple(
            self._place(DrumButton(text, sprite, parent=self.preset_container), area)
            for text, sprite, area in (
                ("Enregistrer", "preset-save", QRect(704, 14, 120, 58)),
                ("Importer", "preset-import", QRect(824, 14, 116, 58)),
                ("Exporter", "preset-export", QRect(940, 14, 113, 58)),
                ("Supprimer le preset", "preset-delete", QRect(1054, 14, 66, 58)),
            )
        )
        for button in self.preset_buttons:
            button.setEnabled(False)

        self.lbl_cache_badge = self._place(RamDisplay(), QRect(1155, 13, 104, 55))
        self.slider_master = self._place(
            DrumFader("master", "Volume Master", 0, 150), QRect(1294, 24, 204, 42)
        )
        self.slider_master.valueChanged.connect(self._on_master_vol_changed)
        self._label("Master", QRect(1298, 8, 110, 26), 21)
        self.lbl_master_val = self._label(
            "", QRect(1428, 6, 66, 23), 17, color="#d2bd9e", alignment=Qt.AlignRight | Qt.AlignVCenter
        )

    def connect_host_preset_bar(self):
        self.combo_preset.currentTextChanged.disconnect(self._on_preset_changed)
        for button in self.preset_buttons[:3]:
            button.setEnabled(True)

    def _build_kit(self):
        self.drum_kit = self._place(DrumKit(self.plugin.pads), KIT_RECT)
        self.pad_buttons = self.drum_kit.pad_buttons
        for button in self.pad_buttons.values():
            button.clicked.connect(lambda _, b=button: self._on_pad_clicked(b.pad, b))
            button.menu_requested.connect(self._show_pad_sample_menu)

    def _build_pad_panel(self):
        self.lbl_sel_name = self._label("", QRect(1110, 115, 393, 52), 33, color="#e0ceb5", bold=True)
        self.combo_pad_sample = self._place(
            DrumCombo("sample-select", "Échantillon du pad sélectionné"), QRect(1091, 176, 363, 57)
        )
        self.combo_pad_sample.currentIndexChanged.connect(self._on_combo_sample_changed)
        self.btn_browse_sample = self._place(
            DrumButton("Choisir un fichier WAV", "sample-browse"), QRect(1456, 176, 54, 57)
        )
        self.btn_browse_sample.setToolTip("Charger un fichier audio WAV personnalisé…")
        self.btn_browse_sample.clicked.connect(self._on_browse_selected_pad_sample)

        self.waveform_view = self._place(WaveformDisplay(), QRect(1087, 245, 426, 145))
        self.slider_pad_vol, self.lbl_pad_vol = self._pad_fader("Volume", 407, 0, 200, self._on_pad_vol_changed)
        self.slider_pad_pan, self.lbl_pad_pan = self._pad_fader("Pan", 472, -100, 100, self._on_pad_pan_changed)
        self.slider_pad_tune, self.lbl_pad_tune = self._pad_fader("Accordage", 537, -12, 12, self._on_pad_tune_changed)
        self.slider_pad_rev, self.lbl_pad_rev = self._pad_fader("Envoi réverb", 602, 0, 100, self._on_pad_rev_changed)

        self.btn_mute = self._place(DrumButton("Mute", "mute", lamp="#f27f51"), QRect(1091, 695, 136, 89))
        self.btn_mute.setCheckable(True)
        self.btn_mute.setToolTip("Couper le son du pad sélectionné")
        self.btn_mute.toggled.connect(self._on_pad_mute_toggled)
        self.btn_solo = self._place(DrumButton("Solo", "solo", lamp="#ffd27b"), QRect(1232, 695, 137, 89))
        self.btn_solo.setCheckable(True)
        self.btn_solo.setToolTip("Écouter le pad sélectionné en solo")
        self.btn_solo.toggled.connect(self._on_pad_solo_toggled)
        self.btn_test_pad = self._place(DrumButton("Écouter", "audition"), QRect(1375, 695, 139, 89))
        self.btn_test_pad.clicked.connect(self._on_test_pad_clicked)

    def _pad_fader(self, name, y, low, high, callback):
        self._label(name, QRect(1097, y, 141, 46), 23)
        slider = self._place(DrumFader("pad", name, low, high), QRect(1238, y, 218, 51))
        slider.valueChanged.connect(callback)
        value = self._label(
            "", QRect(1456, y + 1, 49, 45), 17, color="#d2bd9e", alignment=Qt.AlignVCenter | Qt.AlignRight
        )
        return slider, value

    def _build_reverb(self):
        self.chk_reverb = self._place(DrumReverbSwitch(), QRect(461, 905, 146, 51))
        self.chk_reverb.toggled.connect(self._on_reverb_toggled)
        self.slider_room, self.lbl_room = self._reverb_fader("Taille de pièce", 644, self._on_room_changed)
        self.slider_damp, self.lbl_damp = self._reverb_fader("Amortissement", 869, self._on_damp_changed)
        self.slider_width, self.lbl_width = self._reverb_fader("Largeur stéréo", 1094, self._on_width_changed)
        self.slider_wet, self.lbl_wet = self._reverb_fader("Mix réverb", 1321, self._on_wet_changed)

        credit = self._label(
            'Kit d’usine · <a href="https://github.com/Stability-AI/stable-audio-3" style="color:#c1aa8d">Stable Audio 3</a> · '
            '<a href="https://stability.ai/license" style="color:#c1aa8d">Stability AI Community License</a>',
            QRect(650, 980, 835, 20), 13, color="#c1aa8d", alignment=Qt.AlignRight | Qt.AlignVCenter,
        )
        credit.setOpenExternalLinks(True)

    def _reverb_fader(self, name, x, callback):
        self._label(name, QRect(x, 882, 189, 34), 21, alignment=Qt.AlignCenter)
        slider = self._place(DrumFader("reverb", name, 0, 100), QRect(x, 921, 189, 47))
        slider.valueChanged.connect(callback)
        value = self._label(
            "", QRect(x, 962, 189, 19), 15, color="#d2bd9e", alignment=Qt.AlignCenter
        )
        return slider, value

    def _sync_all_controls(self):
        reverb = self.plugin.reverb
        master = round(self.plugin.master_volume * 100)
        self._sync_fader(self.slider_master, self.lbl_master_val, master, f"{master}%")
        with QSignalBlocker(self.chk_reverb):
            self.chk_reverb.setChecked(reverb.enabled)
        for slider, label, value in (
            (self.slider_room, self.lbl_room, reverb.room_size),
            (self.slider_damp, self.lbl_damp, reverb.damping),
            (self.slider_width, self.lbl_width, reverb.width),
            (self.slider_wet, self.lbl_wet, reverb.wet_mix),
        ):
            percent = round(value * 100)
            self._sync_fader(slider, label, percent, f"{percent}%")

        for button in self.pad_buttons.values():
            button.refresh()
        self._sync_selected_pad()
        self._update_cache_badge()

    @staticmethod
    def _sync_fader(slider, label, value, text):
        with QSignalBlocker(slider):
            slider.setValue(value)
        label.setText(text)

    def _sync_selected_pad(self):
        pad = self.selected_pad
        if pad is None:
            return
        self.drum_kit.select_pad(pad.pad_id)
        button = self.pad_buttons[pad.pad_id]
        button.refresh()
        self.lbl_sel_name.setText(button.name_with_note.upper())
        self.waveform_view.set_audio_data(pad.get_audio_data())

        combo = self.combo_pad_sample
        samples, active = self._sample_choices(pad)
        with QSignalBlocker(combo):
            combo.clear()
            for sample in samples:
                combo.addItem(sample["label"], sample["filename"])
            combo.setCurrentIndex(active)
        combo.setToolTip(combo.currentText())

        volume, pan, tune, send = (
            int(pad.volume * 100), int(pad.pan * 100), int(pad.tune), int(pad.reverb_send * 100)
        )
        self._sync_fader(self.slider_pad_vol, self.lbl_pad_vol, volume, f"{volume}%")
        self._sync_fader(self.slider_pad_pan, self.lbl_pad_pan, pan, self._pan_label(pan))
        self._sync_fader(self.slider_pad_tune, self.lbl_pad_tune, tune, f"{tune:+d} st")
        self._sync_fader(self.slider_pad_rev, self.lbl_pad_rev, send, f"{send}%")
        with QSignalBlocker(self.btn_mute):
            self.btn_mute.setChecked(pad.muted)
        with QSignalBlocker(self.btn_solo):
            self.btn_solo.setChecked(pad.soloed)

    def _sample_choices(self, pad: DrumPad):
        samples = self.plugin.get_available_samples_for_pad(pad.pad_id)
        filename = pad.sample_filename or ""
        for index, sample in enumerate(samples):
            if filename == sample["filename"]:
                return samples, index
        path = Path(filename)
        if path.is_absolute():
            return [*samples, {"filename": filename, "label": f"Fichier externe ({path.name})"}], len(samples)
        for index, sample in enumerate(samples):
            if path.stem.lower() == Path(sample["filename"]).stem.lower():
                return samples, index
        return samples, 0 if samples else -1

    @staticmethod
    def _pan_label(value: int) -> str:
        if value == 0:
            return "C"
        return f"G{-value}" if value < 0 else f"D{value}"

    def _on_pad_clicked(self, pad: DrumPad, button: PadButton):
        if self.selected_pad is not pad:
            self.selected_pad = pad
            self._sync_selected_pad()
        button.flash()
        self._play_pad(pad)

    def _play_pad(self, pad: DrumPad):
        """
        Déclenche immédiatement l'échantillon pré-mis en tampon en RAM (< 5ms de latence globale)
        via la tranche de mixeur de la piste (volume, pan, mute/solo, effets et VU-mètre).
        """
        wave = self.plugin.get_cached_pad_audio(pad.pad_id, velocity=115)

        from plugins.base import play_plugin_audition

        def _fallback_play(buf: np.ndarray):
            try:
                player = LowLatencySoundPlayer.get_instance()
                player.play(buf, choke_group=pad.choke_group)
            except Exception:
                try:
                    import sounddevice as sd
                    sd.play(buf, 44100)
                except Exception:
                    pass

        play_plugin_audition(
            self.plugin,
            wave,
            widget=self,
            choke_group=pad.choke_group,
            fallback_player=_fallback_play,
        )

    def _update_cache_badge(self):
        self.lbl_cache_badge.set_status(*self.plugin.cache_status)

    def _on_test_pad_clicked(self):
        if self.selected_pad:
            self.pad_buttons[self.selected_pad.pad_id].flash()
            self._play_pad(self.selected_pad)

    def _on_preset_changed(self, name: str):
        if self.plugin.apply_preset(name):
            self._sync_all_controls()

    def _on_master_vol_changed(self, val: int):
        self.plugin.master_volume = val / 100.0
        self.lbl_master_val.setText(f"{val}%")
        self.plugin.invalidate_cache()
        self._update_cache_badge()

    def _on_pad_vol_changed(self, val: int):
        if self.selected_pad:
            self.selected_pad.volume = val / 100.0
            self.lbl_pad_vol.setText(f"{val}%")
            self.plugin.invalidate_cache(self.selected_pad.pad_id)
            self._update_cache_badge()

    def _on_pad_pan_changed(self, val: int):
        if self.selected_pad:
            self.selected_pad.pan = val / 100.0
            self.lbl_pad_pan.setText(self._pan_label(val))
            self.plugin.invalidate_cache(self.selected_pad.pad_id)
            self._update_cache_badge()

    def _on_pad_tune_changed(self, val: int):
        if self.selected_pad:
            self.selected_pad.tune = float(val)
            self.lbl_pad_tune.setText(f"{val:+d} st")
            self.waveform_view.set_audio_data(self.selected_pad.get_audio_data())
            self.plugin.invalidate_cache(self.selected_pad.pad_id)
            self._update_cache_badge()

    def _on_pad_rev_changed(self, val: int):
        if self.selected_pad:
            self.selected_pad.reverb_send = val / 100.0
            self.lbl_pad_rev.setText(f"{val}%")
            self.plugin.invalidate_cache(self.selected_pad.pad_id)
            self._update_cache_badge()

    def _on_pad_mute_toggled(self, checked: bool):
        if self.selected_pad:
            self.selected_pad.muted = checked
            self.plugin.invalidate_cache(self.selected_pad.pad_id)
            self._update_cache_badge()
            btn = self.pad_buttons.get(self.selected_pad.pad_id)
            if btn:
                btn.refresh()

    def _on_pad_solo_toggled(self, checked: bool):
        if self.selected_pad:
            self.selected_pad.soloed = checked
            self.plugin.invalidate_cache()
            self._update_cache_badge()
            btn = self.pad_buttons.get(self.selected_pad.pad_id)
            if btn:
                btn.refresh()

    def _on_reverb_toggled(self, checked: bool):
        self.plugin.reverb.enabled = checked
        self.plugin.invalidate_cache()
        self._update_cache_badge()

    def _on_room_changed(self, val: int):
        self.plugin.reverb.room_size = val / 100.0
        self.lbl_room.setText(f"{val}%")
        self.plugin.invalidate_cache()
        self._update_cache_badge()

    def _on_damp_changed(self, val: int):
        self.plugin.reverb.damping = val / 100.0
        self.lbl_damp.setText(f"{val}%")
        self.plugin.invalidate_cache()
        self._update_cache_badge()

    def _on_width_changed(self, val: int):
        self.plugin.reverb.width = val / 100.0
        self.lbl_width.setText(f"{val}%")
        self.plugin.invalidate_cache()
        self._update_cache_badge()

    def _on_wet_changed(self, val: int):
        self.plugin.reverb.wet_mix = val / 100.0
        self.lbl_wet.setText(f"{val}%")
        self.plugin.invalidate_cache()
        self._update_cache_badge()

    def _show_pad_sample_menu(self, pad: DrumPad, anchor_btn: QWidget):
        menu = QMenu(self)
        title = menu.addAction(f"Échantillons · {self.pad_buttons[pad.pad_id].text()}")
        title.setEnabled(False)
        menu.addSeparator()

        samples, active = self._sample_choices(pad)
        for index, sample in enumerate(samples):
            action = menu.addAction(sample["label"])
            action.setCheckable(True)
            action.setChecked(index == active)
            action.triggered.connect(
                lambda _checked, filename=sample["filename"]: self._apply_pad_sample(pad, filename)
            )

        menu.addSeparator()
        browse = menu.addAction("Choisir un fichier WAV personnalisé…")
        browse.triggered.connect(lambda: self._browse_and_set_sample(pad))
        menu.aboutToHide.connect(menu.deleteLater)
        menu.popup(anchor_btn.mapToGlobal(anchor_btn.rect().bottomLeft()))

    def _apply_pad_sample(self, pad: DrumPad, sample_filename_or_path: str):
        if self.plugin.set_pad_sample(pad.pad_id, sample_filename_or_path):
            self.selected_pad = pad
            self._sync_selected_pad()
            self.pad_buttons[pad.pad_id].flash()
            self._update_cache_badge()
            self._play_pad(pad)

    def _browse_and_set_sample(self, pad: DrumPad):
        """Ouvre un sélecteur de fichier WAV pour charger un sample externe"""
        file_path, _ = QFileDialog.getOpenFileName(
            self,
            f"Choisir un échantillon audio pour {pad.name}",
            str(self.plugin.get_sample_dirs()[0]),
            "Fichiers Audio (*.wav)"
        )
        if file_path:
            self._apply_pad_sample(pad, file_path)

    def _on_combo_sample_changed(self, idx: int):
        """Appelé lors du changement de sélection dans la combobox de l'échantillon"""
        if idx < 0 or not self.selected_pad:
            return
        filename = self.combo_pad_sample.itemData(idx)
        if filename and filename != self.selected_pad.sample_filename:
            self._apply_pad_sample(self.selected_pad, filename)

    def _on_browse_selected_pad_sample(self):
        """Ouvre l'explorateur pour le pad actuellement sélectionné"""
        if self.selected_pad:
            self._browse_and_set_sample(self.selected_pad)

    def keyPressEvent(self, event):
        key = event.key()
        # Mapping clavier ergonomique pour jouer les 9 pads (Pave numerique ou lettres)
        key_pad_map = {
            Qt.Key_7: "tom_h", Qt.Key_8: "crash", Qt.Key_9: "ride",
            Qt.Key_4: "tom_l", Qt.Key_5: "tom_m", Qt.Key_6: "hihat_o",
            Qt.Key_1: "kick",  Qt.Key_2: "snare",  Qt.Key_3: "hihat_c",
            Qt.Key_A: "tom_h", Qt.Key_Z: "crash", Qt.Key_E: "ride",
            Qt.Key_Q: "tom_l", Qt.Key_S: "tom_m", Qt.Key_D: "hihat_o",
            Qt.Key_W: "kick",  Qt.Key_X: "snare",  Qt.Key_C: "hihat_c",
            Qt.Key_Space: getattr(self.selected_pad, "pad_id", None)
        }
        button = self.pad_buttons.get(key_pad_map.get(key))
        if button:
            button.click()
            event.accept()
            return
        super().keyPressEvent(event)
