"""
ui/plugin_dialogs.py - Boîtes de dialogue pour la gestion des plugins VST3
Gestionnaire de plugins, scan de dossiers avec progression en direct,
sélection de répertoires personnalisés et ouverture de l'interface native du VST.
"""
import os
import sys
import time
import threading
from typing import Optional

from PySide6.QtWidgets import (
    QDialog, QVBoxLayout, QHBoxLayout, QLabel, QPushButton,
    QTableWidget, QTableWidgetItem, QHeaderView, QLineEdit,
    QProgressBar, QMessageBox, QFileDialog, QFrame, QAbstractItemView,
    QComboBox, QInputDialog
)
from PySide6.QtCore import Qt, Signal, QTimer, QThread, QEvent, QSize
from PySide6.QtGui import QColor

from core.preset_manager import global_preset_manager
from core.plugin_manager import (
    global_plugin_manager,
    PluginScanWorker,
    PluginLoadWorker,
    PluginInfo,
)


class PluginLoadingDialog(QDialog):
    """
    Dialogue moderne affiché pendant le chargement en arrière-plan d'un plugin VST3 lourd.
    Empêche le gel de l'interface et informe clairement l'utilisateur.
    """
    def __init__(self, file_path: str, plugin_name: str, parent=None, instance_key=None):
        super().__init__(parent)
        self.file_path = file_path
        self.plugin_name = plugin_name
        self.loaded_plugin = None
        self.error_message: Optional[str] = None

        self.setWindowTitle(f"Chargement : {plugin_name}")
        self.setFixedSize(460, 180)
        self.setWindowFlags(Qt.Dialog | Qt.CustomizeWindowHint | Qt.WindowTitleHint | Qt.WindowCloseButtonHint)
        self.setModal(True)

        self.setStyleSheet("""
            QDialog {
                background-color: #161822;
                border: 1px solid #2e3447;
                border-radius: 8px;
            }
            QLabel {
                color: #e2e8f0;
                font-family: 'Segoe UI', sans-serif;
            }
            QPushButton {
                background-color: #242838;
                color: #94a3b8;
                border: 1px solid #3b4259;
                border-radius: 4px;
                padding: 6px 18px;
                font-size: 12px;
            }
            QPushButton:hover {
                background-color: #2f354a;
                color: #ffffff;
                border-color: #38bdf8;
            }
            QProgressBar {
                background-color: #0f1118;
                border: 1px solid #232736;
                border-radius: 4px;
                height: 10px;
                text-align: center;
            }
            QProgressBar::chunk {
                background: qlineargradient(x1:0, y1:0, x2:1, y2:0, stop:0 #0284c7, stop:1 #38bdf8);
                border-radius: 4px;
            }
        """)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(24, 20, 24, 20)
        layout.setSpacing(14)

        # En-tête avec icône et titre stylé
        header = QHBoxLayout()
        is_inst = any(w in plugin_name.lower() for w in ["tank", "kontakt", "synth", "piano", "organ", "drum"])
        icon_lbl = QLabel("🎹" if is_inst else "🎛️")
        icon_lbl.setStyleSheet("font-size: 28px;")
        header.addWidget(icon_lbl)

        vbox = QVBoxLayout()
        title_lbl = QLabel(f"Chargement de {self.plugin_name}")
        title_lbl.setStyleSheet("font-size: 15px; font-weight: bold; color: #38bdf8;")
        sub_lbl = QLabel("Initialisation du plugin VST3 et des banques de sons...")
        sub_lbl.setStyleSheet("font-size: 12px; color: #94a3b8;")
        vbox.addWidget(title_lbl)
        vbox.addWidget(sub_lbl)
        header.addLayout(vbox, stretch=1)
        layout.addLayout(header)

        # Barre de progression indéterminée animée
        self.progress_bar = QProgressBar()
        self.progress_bar.setRange(0, 0)
        layout.addWidget(self.progress_bar)

        # Pied avec statut
        footer = QHBoxLayout()
        self.status_lbl = QLabel("Veuillez patienter quelques secondes...")
        self.status_lbl.setStyleSheet("font-size: 11px; color: #64748b; font-style: italic;")
        footer.addWidget(self.status_lbl, stretch=1)
        layout.addLayout(footer)

        # Centrer sur la fenêtre parente si disponible
        if parent:
            top_w = parent.window() if hasattr(parent, "window") else parent
            if hasattr(top_w, "geometry"):
                geo = top_w.geometry()
                self.move(geo.center().x() - self.width() // 2, geo.center().y() - self.height() // 2)

        self.worker = PluginLoadWorker(file_path, self, instance_key)
        self.worker.loaded.connect(self._loaded)
        self.worker.error.connect(self._failed)
        self.worker.start()

    def _loaded(self, path, plugin):
        self.worker.wait()
        self.loaded_plugin = plugin
        self.accept()

    def _failed(self, path, message):
        self.worker.wait()
        self.error_message = message
        self.reject()

    def reject(self):
        if self.worker.isRunning():
            return
        super().reject()


def ensure_plugin_loaded(path, parent=None, instance_key=None):
    key = instance_key or path
    plugin = global_plugin_manager.active_instances.get(key)
    if plugin is not None and not getattr(plugin, "_failure", None):
        return True
    if plugin is not None:
        plugin.dispose()
        global_plugin_manager.active_instances.pop(key, None)
    global_plugin_manager.load_errors.pop(key, None)
    dialog = PluginLoadingDialog(path, os.path.basename(path), parent, key)
    if dialog.exec() == QDialog.Accepted:
        return True
    QMessageBox.warning(parent, "Plugin indisponible", dialog.error_message or "Chargement impossible")
    return False


def analyze_plugin_file(path, parent=None):
    """Load and classify a selected file without blocking the Qt event loop."""
    path = os.path.normpath(path)
    fmt = "vst2" if path.lower().endswith(".dll") else "vst3"
    cur_mtime, cur_size = 0.0, 0
    try:
        cur_mtime = os.path.getmtime(path)
        cur_size = os.path.getsize(path)
    except OSError:
        pass
    if not ensure_plugin_loaded(path, parent):
        return PluginInfo(os.path.basename(path), path, "unknown", False,
                          global_plugin_manager.load_errors.get(path, "Chargement impossible"),
                          format=fmt, file_mtime=cur_mtime, file_size=cur_size)
    plugin = global_plugin_manager.active_instances[path]
    info = PluginInfo(plugin.name, path, "instrument" if plugin.is_instrument else "effect",
                      True, parameters_count=plugin.parameters_count,
                      format=fmt, file_mtime=cur_mtime, file_size=cur_size)
    global_plugin_manager.plugins = [p for p in global_plugin_manager.plugins if p.file_path != path] + [info]
    global_plugin_manager.save_cache()
    global_plugin_manager.scan_updated.emit()
    return info


class EditorStatusWorker(QThread):
    checked = Signal(object)

    def __init__(self, plugin, close_event, parent):
        super().__init__(parent)
        self.plugin = plugin
        self.close_event = close_event

    def run(self):
        try:
            if self.close_event.is_set():
                self.plugin.request("close_editor", timeout=15)
            result = self.plugin.request("editor_status", timeout=15)
            if not result.get("open", False):
                try:
                    result["state"] = self.plugin.raw_state
                except Exception:
                    pass
        except Exception as exc:
            result = {"open": False, "error": str(exc)}
        self.checked.emit(result)


def _find_main_window(widget=None):
    """Récupère l'instance de MainWindow associée à un widget ou à l'application."""
    p = widget
    while p:
        if hasattr(p, "virtual_keyboard_dialog"):
            return p
        p = p.parent() if hasattr(p, "parent") else None

    from PySide6.QtWidgets import QApplication
    app = QApplication.instance()
    if app:
        for w in app.topLevelWidgets():
            if hasattr(w, "virtual_keyboard_dialog") and w.isVisible():
                return w
        for w in app.topLevelWidgets():
            if hasattr(w, "virtual_keyboard_dialog"):
                return w
    return None


def sync_track_focus(track, parent=None):
    """Synchronise la piste active avec le Clavier Musical Virtuel et l'interface."""
    main_win = _find_main_window(parent)
    if track and main_win:
        if hasattr(main_win, "selected_track_id") and getattr(main_win, "selected_track_id", None) != track.id:
            main_win.selected_track_id = track.id
            if hasattr(main_win, "inspector"):
                main_win.inspector.set_track(track)
            if hasattr(main_win, "piano_roll"):
                main_win.piano_roll.set_active_track(track)
        if hasattr(main_win, "virtual_keyboard_dialog") and main_win.virtual_keyboard_dialog:
            main_win.virtual_keyboard_dialog.set_active_track(track)


_sync_track_focus = sync_track_focus


def open_plugin_editor_gui(file_path: str, parent=None, instance_key=None, track=None):
    """Open the editor in its isolated host, leaving Qt responsive."""
    if not file_path or not os.path.exists(file_path):
        QMessageBox.warning(parent, "Plugin introuvable", f"Plugin introuvable :\n{file_path}")
        return
    info = next((p for p in global_plugin_manager.plugins if p.file_path == file_path), None)
    if info and not info.is_compatible:
        QMessageBox.information(
            parent,
            f"Plugin non chargeable : {info.name}",
            f"Impossible d'ouvrir l'interface de '{info.name}' :\n\n"
            f"Format : {getattr(info, 'format', 'inconnu').upper()}\n"
            f"Diagnostic : {info.error_message or 'Format incompatible avec le moteur VST3 natif.'}"
        )
        return
    key = instance_key or file_path
    if global_plugin_manager.is_editor_open(key):
        global_plugin_manager.close_editor(key)
        return
    if not ensure_plugin_loaded(file_path, parent, key):
        return
    plugin = global_plugin_manager.active_instances[key]

    # Synchroniser la sélection de piste et le clavier musical virtuel
    resolved_track = track
    if not resolved_track and parent:
        resolved_track = getattr(parent, "track", None) or getattr(parent, "current_track", None)
    if resolved_track:
        sync_track_focus(resolved_track, parent)
        if hasattr(plugin, "_process") and getattr(plugin._process, "pid", None):
            global_plugin_manager.track_id_by_pid[plugin._process.pid] = resolved_track.id
    try:
        global_plugin_manager.saved_states[key] = plugin.request("editor")
    except Exception as exc:
        QMessageBox.warning(parent, "Erreur du plugin", str(exc))
        return
    event = threading.Event()
    global_plugin_manager.open_editors[key] = event
    global_plugin_manager.editor_opened.emit(file_path)
    timer = QTimer(global_plugin_manager)
    timer.setInterval(400)

    worker = EditorStatusWorker(plugin, event, global_plugin_manager)

    def checked(status):
        worker.wait()
        if status["open"]:
            return
        timer.stop()
        timer.deleteLater()
        worker.deleteLater()
        if status.get("state"):
            global_plugin_manager.saved_states[key] = status["state"]
            global_plugin_manager.saved_states[file_path] = status["state"]
        global_plugin_manager.open_editors.pop(key, None)
        global_plugin_manager.editor_closed.emit(file_path)
        if status["error"] and not event.is_set():
            QMessageBox.warning(parent, "Erreur du plugin", status["error"])

    worker.checked.connect(checked)
    timer.timeout.connect(lambda: worker.start() if not worker.isRunning() else None)
    timer.start()


# Fenêtres d'éditeurs natifs ouvertes (instance_id -> NativePluginDialog)
_open_native_editors: dict = {}


def _match_plugin_in_project(plugin, proj):
    """Recherche multi-passes d'un plugin dans un projet (référence, instance_id, puis plugin_path)."""
    if not proj or not hasattr(proj, "tracks"):
        return None
    all_tracks = list(proj.tracks)
    if getattr(proj, "master_track", None):
        all_tracks.append(proj.master_track)
    for trk in all_tracks:
        if any(p is plugin for p in getattr(trk, "plugins", [])):
            return trk
    inst_id = getattr(plugin, "instance_id", None)
    if inst_id:
        for trk in all_tracks:
            if any(getattr(p, "instance_id", None) == inst_id for p in getattr(trk, "plugins", [])):
                return trk
    type_id = getattr(plugin, "plugin_type_id", None)
    if type_id:
        for trk in proj.tracks:
            if getattr(trk, "plugin_path", None) == type_id:
                return trk
    return None


def find_track_for_plugin(plugin, parent=None):
    """Retrouve la piste associée à une instance de plugin natif."""
    if not plugin:
        return None
    # 1. Vérifier si parent possède une piste ou un projet
    if parent:
        t = getattr(parent, "track", None) or getattr(parent, "current_track", None)
        if t:
            return t
        proj = getattr(parent, "project", None)
        matched = _match_plugin_in_project(plugin, proj)
        if matched is not None:
            return matched
    # 2. Chercher dans les fenêtres de premier niveau
    from PySide6.QtWidgets import QApplication
    app = QApplication.instance()
    if app:
        for w in app.topLevelWidgets():
            matched = _match_plugin_in_project(plugin, getattr(w, "project", None))
            if matched is not None:
                return matched
    return None


class NativePluginDialog(QDialog):
    """Fenêtre autonome pour héberger l'interface graphique d'un plugin natif NovaDAW avec gestionnaire de presets intégré."""
    def __init__(self, plugin, parent=None, track=None):
        super().__init__(parent)
        self.plugin = plugin
        self.track = track or find_track_for_plugin(plugin, parent)
        self.setWindowTitle(f"{plugin.icon} {plugin.name} - NovaDAW")
        
        # Dimensions par défaut adaptées au type de plugin
        if getattr(plugin, "plugin_type_id", "") == "novadaw.mixer":
            self.resize(880, 520)
        elif getattr(plugin, "plugin_type_id", "") == "novadaw.equalizer":
            self.resize(760, 520)
        elif getattr(plugin, "plugin_type_id", "") == "novadaw.compressor":
            self.resize(680, 500)
        elif getattr(plugin, "plugin_type_id", "") == "novadaw.vocal_glide":
            self.resize(860, 640)
            self.setMinimumSize(800, 560)
        elif getattr(plugin, "plugin_type_id", "") == "novadaw.synth":
            self.resize(1080, 750)
            self.setMinimumSize(980, 660)
        elif getattr(plugin, "plugin_type_id", "") == "novadaw.piano":
            self.resize(795, 565)
            self.setMinimumSize(675, 445)
        else:
            self.resize(680, 480)

        self.setStyleSheet("""
            QDialog {
                background-color: #12141a;
                color: #e2e8f0;
            }
        """)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(6, 6, 6, 6)
        layout.setSpacing(4)

        is_drums = getattr(plugin, "plugin_type_id", "") == "novadaw.drum_machine"
        if is_drums:
            self.editor = plugin.create_editor(self)
            self.editor.connect_host_preset_bar()
            self.preset_bar = self.editor.preset_container
            self.combo_presets = self.editor.combo_preset
            (
                self.btn_save_preset, self.btn_import_preset,
                self.btn_export_preset, self.btn_delete_preset,
            ) = self.editor.preset_buttons
            layout.setContentsMargins(0, 0, 0, 0)
            hint = self.editor.sizeHint()
            available = self.screen().availableGeometry().size() - QSize(32, 60)
            scale = min(1.0, available.width() / hint.width(), available.height() / hint.height())
            self.resize(hint * scale)
        else:
            preset_labels = self._build_preset_bar(layout)
            self.editor = plugin.create_editor(self)
        self._bind_preset_controls()
        if self.editor:
            layout.addWidget(self.editor)
            # Masquer tout conteneur interne de presets redondant (NovaSynth, etc.)
            # pour n'avoir qu'une seule barre de presets claire, propre et officielle au sommet
            internal_bar = getattr(self.editor, "preset_container", None)
            if internal_bar is not None and internal_bar is not self.preset_bar:
                internal_bar.hide()
            appearance_button = getattr(self.editor, "appearance_button", None)
            if appearance_button is not None and not is_drums:
                lbl_badge, lbl_cat, lbl_p = preset_labels
                bar_layout = self.preset_bar.layout()
                bar_layout.setContentsMargins(10, 2, 10, 2)
                bar_layout.addWidget(appearance_button)
                appearance_button.setMinimumHeight(29)
                lbl_badge.setObjectName("synth_brand")
                for label in (lbl_badge, lbl_cat, lbl_p):
                    label.setStyleSheet("")
                lbl_cat.setObjectName("synth_caption")
                lbl_p.setObjectName("synth_caption")
                for button, role, icon, label in (
                    (self.btn_save_preset, "preset-save", "save", "Enregistrer"),
                    (self.btn_import_preset, "preset-import", "import", "Importer…"),
                    (self.btn_export_preset, "preset-export", "export", "Exporter…"),
                    (self.btn_delete_preset, "delete", "delete", ""),
                ):
                    button.setProperty("synthArt", role)
                    button.setProperty("synthGlyph", icon)
                    button.setText(label)
                    button.setMinimumHeight(29)
                self.btn_delete_preset.setAccessibleName("Supprimer le preset")
                self.btn_delete_preset.setProperty("synthCompact", True)
                self.btn_delete_preset.setFixedWidth(29)
                self.combo_presets.setMinimumWidth(195)
                self.combo_presets.setMaximumWidth(285)
                self.combo_presets.setMinimumHeight(28)
                self.editor.set_preset_bar(self.preset_bar)
            p = parent
            while p and not hasattr(p, "_on_track_mixer_changed"):
                p = p.parent() if hasattr(p, "parent") else None
            if p is None:
                p = _find_main_window(parent)
            if p and hasattr(p, "_on_track_mixer_changed") and hasattr(self.editor, "track_mixer_changed"):
                self.editor.track_mixer_changed.connect(p._on_track_mixer_changed)
            if p and hasattr(p, "_on_track_selected") and hasattr(self.editor, "track_selected"):
                self.editor.track_selected.connect(p._on_track_selected)
            if p and hasattr(p, "_on_track_deleted") and hasattr(self.editor, "track_deleted"):
                self.editor.track_deleted.connect(p._on_track_deleted)
            if p and hasattr(p, "_on_master_vol_changed") and hasattr(self.editor, "master_volume_changed"):
                self.editor.master_volume_changed.connect(lambda v: p._on_master_vol_changed(v, origin="mixer"))
            if p and hasattr(p, "show_master_fx_rack") and hasattr(self.editor, "master_fx_requested"):
                self.editor.master_fx_requested.connect(p.show_master_fx_rack)

        # Raccourci pour basculer le clavier musical virtuel même depuis la fenêtre du plugin
        from PySide6.QtGui import QShortcut, QKeySequence
        self.shortcut_musical_typing = QShortcut(QKeySequence("Ctrl+K"), self)
        self.shortcut_musical_typing.activated.connect(self._toggle_musical_typing)

        # Remplir la liste des presets
        self._populate_presets()
        if is_drums:
            self.editor.setFocus(Qt.OtherFocusReason)

    def _build_preset_bar(self, layout):
        plugin = self.plugin
        self.preset_bar = QFrame()
        self.preset_bar.setObjectName("native_plugin_preset_bar")
        self.preset_bar.setStyleSheet("""
            QFrame#native_plugin_preset_bar {
                background: qlineargradient(x1:0, y1:0, x2:1, y2:0, stop:0 #1a1d29, stop:1 #141622);
                border: 1px solid #2d3348;
                border-radius: 6px;
            }
            QLabel {
                font-family: 'Segoe UI', sans-serif;
            }
            QComboBox {
                background-color: #1e2230;
                color: #f1f5f9;
                border: 1px solid #33394d;
                border-radius: 4px;
                padding: 4px 10px;
                font-size: 11px;
                font-weight: bold;
                min-width: 175px;
            }
            QComboBox:hover {
                border-color: #38bdf8;
            }
            QComboBox QAbstractItemView {
                background-color: #161822;
                color: #e2e8f0;
                selection-background-color: #0284c7;
                selection-color: #ffffff;
                border: 1px solid #2e3447;
            }
            QPushButton {
                background-color: #222636;
                color: #e2e8f0;
                border: 1px solid #33394d;
                border-radius: 4px;
                padding: 4px 10px;
                font-size: 11px;
                font-weight: 500;
            }
            QPushButton:hover {
                background-color: #2b3145;
                border-color: #38bdf8;
                color: #ffffff;
            }
            QPushButton#btn_save {
                background-color: #0369a1;
                border-color: #0284c7;
                color: #ffffff;
                font-weight: bold;
            }
            QPushButton#btn_save:hover {
                background-color: #0284c7;
                border-color: #38bdf8;
            }
            QPushButton#btn_del {
                color: #f87171;
            }
            QPushButton#btn_del:hover {
                background-color: #7f1d1d;
                border-color: #ef4444;
                color: #ffffff;
            }
        """)

        bar_layout = QHBoxLayout(self.preset_bar)
        bar_layout.setContentsMargins(10, 5, 10, 5)
        bar_layout.setSpacing(8)

        # En-tête Plugin
        lbl_badge = QLabel(f"{plugin.icon} {plugin.name}")
        lbl_badge.setStyleSheet("font-size: 12px; font-weight: bold; color: #38bdf8;")
        bar_layout.addWidget(lbl_badge)

        lbl_cat = QLabel(f"[{getattr(plugin, 'category', 'Plugin').upper()}]")
        lbl_cat.setStyleSheet("font-size: 9px; color: #64748b; font-weight: bold;")
        bar_layout.addWidget(lbl_cat)

        bar_layout.addSpacing(10)

        # Sélecteur de Presets
        lbl_p = QLabel("Preset :")
        lbl_p.setStyleSheet("color: #94a3b8; font-size: 11px; font-weight: 600;")
        bar_layout.addWidget(lbl_p)

        self.combo_presets = QComboBox()
        bar_layout.addWidget(self.combo_presets)

        # Bouton Sauvegarder
        self.btn_save_preset = QPushButton("💾 Enregistrer")
        self.btn_save_preset.setObjectName("btn_save")
        bar_layout.addWidget(self.btn_save_preset)

        # Bouton Importer
        self.btn_import_preset = QPushButton("📂 Importer...")
        bar_layout.addWidget(self.btn_import_preset)

        # Bouton Exporter
        self.btn_export_preset = QPushButton("📤 Exporter...")
        bar_layout.addWidget(self.btn_export_preset)

        # Bouton Supprimer
        self.btn_delete_preset = QPushButton("🗑️")
        self.btn_delete_preset.setObjectName("btn_del")
        bar_layout.addWidget(self.btn_delete_preset)

        bar_layout.addStretch()
        layout.addWidget(self.preset_bar)

        return lbl_badge, lbl_cat, lbl_p

    def _bind_preset_controls(self):
        self.combo_presets.currentIndexChanged.connect(self._on_preset_changed)
        self.btn_save_preset.setToolTip("Enregistrer les réglages actuels en tant que preset")
        self.btn_save_preset.clicked.connect(self._on_save_preset_clicked)
        self.btn_import_preset.setToolTip("Importer un preset depuis un fichier .json ou .ndpreset")
        self.btn_import_preset.clicked.connect(self._on_import_preset_clicked)
        self.btn_export_preset.setToolTip("Exporter le preset actuel vers un fichier de votre choix")
        self.btn_export_preset.clicked.connect(self._on_export_preset_clicked)
        self.btn_delete_preset.setToolTip("Supprimer le preset utilisateur sélectionné")
        self.btn_delete_preset.clicked.connect(self._on_delete_preset_clicked)

        # Aliases pour la compatibilité avec les scripts et tests
        self.btn_save = self.btn_save_preset
        self.btn_delete = self.btn_delete_preset
        self.btn_import = self.btn_import_preset
        self.btn_export = self.btn_export_preset

    def set_track(self, track):
        """Met à jour la référence de piste associée au plugin."""
        self.track = track
        self._sync_track_focus()

    def _get_main_window(self):
        """Récupère l'instance de MainWindow associée à cette boîte de dialogue."""
        return _find_main_window(self.parent())

    def _sync_track_focus(self):
        """Synchronise la piste active avec le Clavier Musical Virtuel et l'interface."""
        main_win = self._get_main_window()
        if not self.track and main_win and hasattr(main_win, "project"):
            self.track = find_track_for_plugin(self.plugin, main_win)
        if self.track:
            sync_track_focus(self.track, main_win or self.parent())

    def changeEvent(self, event):
        if event.type() == QEvent.ActivationChange and self.isActiveWindow():
            self._sync_track_focus()
        super().changeEvent(event)

    def _toggle_musical_typing(self):
        main_win = self._get_main_window()
        if main_win and hasattr(main_win, "toggle_musical_typing"):
            main_win.toggle_musical_typing()

    def keyPressEvent(self, event):
        if event.modifiers() & (Qt.ControlModifier | Qt.AltModifier):
            if event.key() == Qt.Key_K and (event.modifiers() & Qt.ControlModifier):
                self._toggle_musical_typing()
                event.accept()
                return
            super().keyPressEvent(event)
            return

        from PySide6.QtWidgets import QApplication
        focus_w = self.focusWidget() or QApplication.focusWidget()
        from ui.virtual_keyboard import is_text_editing_widget
        if is_text_editing_widget(focus_w):
            super().keyPressEvent(event)
            return

        main_win = self._get_main_window()
        vk = getattr(main_win, "virtual_keyboard_dialog", None)

        if vk and getattr(vk, "is_active", False):
            if event.isAutoRepeat():
                event.accept()
                return
            if vk.handle_key_press(event.key()):
                event.accept()
                return

        super().keyPressEvent(event)

    def keyReleaseEvent(self, event):
        if event.modifiers() & (Qt.ControlModifier | Qt.AltModifier):
            super().keyReleaseEvent(event)
            return

        from PySide6.QtWidgets import QApplication
        focus_w = self.focusWidget() or QApplication.focusWidget()
        from ui.virtual_keyboard import is_text_editing_widget
        if is_text_editing_widget(focus_w):
            super().keyReleaseEvent(event)
            return

        main_win = self._get_main_window()
        vk = getattr(main_win, "virtual_keyboard_dialog", None)

        if vk and getattr(vk, "is_active", False):
            if event.isAutoRepeat():
                event.accept()
                return
            if vk.handle_key_release(event.key()):
                event.accept()
                return

        super().keyReleaseEvent(event)

    def _populate_presets(self, select_name: Optional[str] = None):
        """Remplit le menu déroulant avec les presets d'usine et utilisateur."""
        self.combo_presets.blockSignals(True)
        self.combo_presets.clear()

        p_id = getattr(self.plugin, "plugin_type_id", "")
        presets = global_preset_manager.list_presets(p_id, self.plugin)

        use_icons = p_id != "novadaw.drum_machine"
        for p in presets:
            p_name = p["name"]
            is_fact = p.get("is_factory", False)
            prefix = ("⚡ " if is_fact else "💾 ") if use_icons else ""
            self.combo_presets.addItem(f"{prefix}{p_name}", {
                "name": p_name,
                "is_factory": is_fact,
                "file_path": p.get("file_path")
            })

        target_name = select_name or getattr(self.plugin, "preset_name", None)
        matched_idx = -1
        if target_name:
            for idx in range(self.combo_presets.count()):
                d = self.combo_presets.itemData(idx)
                if d and d.get("name", "").lower() == target_name.lower():
                    matched_idx = idx
                    break

        if matched_idx >= 0:
            self.combo_presets.setCurrentIndex(matched_idx)
        elif self.combo_presets.count() > 0:
            self.combo_presets.setCurrentIndex(0)

        # Activer/désactiver suppression
        cur_data = self.combo_presets.currentData()
        self.btn_delete_preset.setEnabled(bool(cur_data and not cur_data.get("is_factory", True)))

        self.combo_presets.blockSignals(False)
        if not use_icons:
            self.combo_presets.setToolTip(self.combo_presets.currentText())

    def _on_preset_changed(self, idx: int):
        cur_data = self.combo_presets.itemData(idx)
        if not cur_data:
            return
        p_name = cur_data.get("name")
        is_fact = cur_data.get("is_factory", False)
        self.btn_delete_preset.setEnabled(not is_fact)

        if p_name:
            if global_preset_manager.load_preset(self.plugin, p_name):
                self._sync_editor_gui()

    def _on_save_preset_clicked(self):
        cur_name = getattr(self.plugin, "preset_name", "Mon Preset")
        p_id = getattr(self.plugin, "plugin_type_id", "")
        # Si le preset actuel est un preset d'usine, suggérer un nom utilisateur non conflictuel
        if global_preset_manager.is_factory_preset(self.plugin, cur_name):
            default_name = f"{cur_name} (User)"
        else:
            default_name = cur_name

        name, ok = QInputDialog.getText(
            self,
            "Enregistrer le Preset",
            f"Nom du preset pour {self.plugin.name} :",
            text=default_name
        )
        if ok and name.strip():
            clean_name = name.strip()
            # 1. Vérification stricte anti-écrasement des presets d'origine
            if global_preset_manager.is_factory_preset(self.plugin, clean_name):
                QMessageBox.warning(
                    self,
                    "Preset d'usine protégé",
                    f"Le preset '{clean_name}' est un preset d'origine (usine) protégé et ne peut pas être écrasé.\n\n"
                    f"Veuillez choisir un autre nom pour votre preset utilisateur (ex: '{clean_name} (User)' ou '{clean_name} Custom')."
                )
                return

            # 2. Confirmation si un preset utilisateur existe déjà
            if global_preset_manager.preset_exists(p_id, clean_name):
                reply = QMessageBox.question(
                    self,
                    "Remplacer le preset",
                    f"Un preset utilisateur nommé '{clean_name}' existe déjà.\nVoulez-vous le remplacer ?",
                    QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                    QMessageBox.StandardButton.No
                )
                if reply != QMessageBox.StandardButton.Yes:
                    return

            try:
                global_preset_manager.save_preset(self.plugin, clean_name)
                self._populate_presets(select_name=clean_name)
                self._sync_editor_gui()
                QMessageBox.information(
                    self,
                    "Preset Enregistré",
                    f"Le preset utilisateur '{clean_name}' a été enregistré avec succès."
                )
            except Exception as e:
                QMessageBox.warning(self, "Erreur d'enregistrement", f"Impossible d'enregistrer le preset : {e}")

    def _on_import_preset_clicked(self):
        file_path, _ = QFileDialog.getOpenFileName(
            self,
            f"Importer un Preset ({self.plugin.name})",
            "",
            "Fichiers Preset (*.json *.ndpreset);;Tous les fichiers (*.*)"
        )
        if file_path:
            imported = global_preset_manager.import_preset(self.plugin, file_path)
            if imported:
                imported_name = imported["name"]
                self._populate_presets(select_name=imported_name)
                self._sync_editor_gui()
                QMessageBox.information(self, "Preset Importé", f"Le preset '{imported_name}' a été importé et appliqué avec succès.")
            else:
                QMessageBox.warning(self, "Erreur d'importation", "Impossible d'importer ce fichier de preset.")

    def _on_export_preset_clicked(self):
        cur_name = getattr(self.plugin, "preset_name", "Preset")
        file_path, _ = QFileDialog.getSaveFileName(
            self,
            f"Exporter le Preset ({self.plugin.name})",
            f"{global_preset_manager.sanitize_filename(cur_name)}.json",
            "Preset JSON (*.json);;Tous les fichiers (*.*)"
        )
        if not file_path:
            return
        try:
            global_preset_manager.export_preset(self.plugin, file_path)
        except OSError as error:
            QMessageBox.warning(self, "Erreur d'exportation", f"Impossible d'exporter le preset : {error}")
        else:
            QMessageBox.information(self, "Preset Exporté", f"Le preset a été exporté vers :\n{file_path}")

    def _on_delete_preset_clicked(self):
        cur_data = self.combo_presets.currentData()
        if not cur_data or cur_data.get("is_factory", False):
            return
        p_name = cur_data.get("name")
        resp = QMessageBox.question(
            self,
            "Supprimer le Preset",
            f"Êtes-vous sûr de vouloir supprimer définitivement le preset '{p_name}' ?",
            QMessageBox.Yes | QMessageBox.No
        )
        if resp == QMessageBox.Yes:
            p_id = getattr(self.plugin, "plugin_type_id", "")
            global_preset_manager.delete_preset(p_id, p_name)
            self._populate_presets()

    def _sync_editor_gui(self):
        """Notifie l'interface graphique de l'éditeur de plugin de se rafraîchir."""
        if not self.editor:
            return
        try:
            if hasattr(self.editor, "_sync_all"):
                self.editor._sync_all()
            if hasattr(self.editor, "_populate_presets_combo"):
                self.editor._populate_presets_combo()
            if hasattr(self.editor, "_invalidate_note_cache"):
                self.editor._invalidate_note_cache()
            if hasattr(self.editor, "_sync_all_controls"):
                self.editor._sync_all_controls()
            if hasattr(self.editor, "_update_controls_from_bands"):
                if hasattr(self.editor, "_rebuild_band_controls"):
                    self.editor._rebuild_band_controls()
                self.editor._update_controls_from_bands()
                if hasattr(self.editor, "curve_widget"):
                    self.editor.curve_widget.update()
            if hasattr(self.editor, "_sync_controls"):
                self.editor._sync_controls()
            if hasattr(self.editor, "sync_controls_from_tracks"):
                self.editor.sync_controls_from_tracks()
            elif hasattr(self.editor, "refresh_tracks"):
                self.editor.refresh_tracks()
        except Exception as e:
            print(f"[NativePluginDialog] Erreur rafraîchissement éditeur : {e}")

    def closeEvent(self, event):
        _open_native_editors.pop(self.plugin.instance_id, None)
        p_id = getattr(self.plugin, "plugin_type_id", "native")
        global_plugin_manager.editor_closed.emit(p_id)
        super().closeEvent(event)


def is_native_plugin_editor_open(plugin) -> bool:
    """Indique si l'interface d'une instance de plugin natif est actuellement ouverte."""
    if not plugin:
        return False
    instance_id = getattr(plugin, "instance_id", None)
    if not instance_id:
        return False
    dlg = _open_native_editors.get(instance_id)
    return bool(dlg and dlg.isVisible())


def sync_open_native_editor(plugin=None) -> None:
    """Synchronise les fenêtres d'éditeurs natifs ouvertes après une modification MCP/externe."""
    targets = []
    if plugin is not None:
        inst_id = getattr(plugin, "instance_id", None)
        if inst_id and inst_id in _open_native_editors:
            targets.append(_open_native_editors[inst_id])
    else:
        targets.extend(_open_native_editors.values())

    for dlg in targets:
        try:
            if dlg and dlg.isVisible():
                dlg._populate_presets(select_name=getattr(dlg.plugin, "preset_name", None))
                dlg._sync_editor_gui()
        except Exception:
            pass


def close_all_native_editors() -> None:
    """Ferme proprement toutes les fenêtres d'éditeurs de plugins natifs ouvertes."""
    for dlg in list(_open_native_editors.values()):
        try:
            dlg.close()
        except Exception:
            pass
    _open_native_editors.clear()


def open_native_plugin_editor(plugin, parent=None, track=None):
    """Ouvre ou bascule l'interface d'un plugin natif NovaDAW (Égaliseur, Compresseur, Mixeur, NovaSynth)"""
    if not plugin:
        return None
    instance_id = getattr(plugin, "instance_id", None)
    if not instance_id:
        return None

    if track is None:
        track = find_track_for_plugin(plugin, parent)

    p_id = getattr(plugin, "plugin_type_id", "native")

    existing = _open_native_editors.get(instance_id)
    if existing:
        if track:
            existing.set_track(track)
        if existing.isVisible():
            existing.close()
            return None
        else:
            existing.show()
            existing.raise_()
            existing.activateWindow()
            existing._sync_track_focus()
            global_plugin_manager.editor_opened.emit(p_id)
            return existing

    dlg = NativePluginDialog(plugin, parent, track=track)
    _open_native_editors[instance_id] = dlg
    dlg.show()
    dlg._sync_track_focus()
    global_plugin_manager.editor_opened.emit(p_id)
    return dlg


class PluginFolderManagerDialog(QDialog):
    """Dialogue pour visualiser et gérer les dossiers de scan VST3"""
    folders_changed = Signal()

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setWindowTitle("Dossiers de Plugins VST3")
        self.setMinimumSize(540, 320)
        self.resize(600, 380)
        self.setSizeGripEnabled(True)
        self.setStyleSheet("""
            QDialog { background-color: #1a1c24; color: #e2e8f0; }
            QLabel { color: #94a3b8; font-size: 12px; }
            QPushButton {
                background-color: #262936;
                color: #e2e8f0;
                border: 1px solid #3b3f52;
                border-radius: 4px;
                padding: 6px 14px;
                font-size: 12px;
            }
            QPushButton:hover { background-color: #333748; border-color: #38bdf8; }
            QTableWidget {
                background-color: #121318;
                border: 1px solid #282a36;
                gridline-color: #1e2029;
                color: #f8fafc;
            }
        """)

        layout = QVBoxLayout(self)
        layout.setSpacing(12)

        lbl_desc = QLabel(
            "NovaDAW analyse automatiquement les dossiers standards de votre système "
            "(Windows VST3, Steinberg/Cubase) ainsi que vos dossiers personnalisés."
        )
        lbl_desc.setWordWrap(True)
        layout.addWidget(lbl_desc)

        self.table = QTableWidget()
        self.table.setColumnCount(2)
        self.table.setHorizontalHeaderLabels(["Dossier de recherche", "Type"])
        self.table.horizontalHeader().setSectionResizeMode(0, QHeaderView.Stretch)
        self.table.horizontalHeader().setSectionResizeMode(1, QHeaderView.ResizeToContents)
        self.table.setSelectionBehavior(QAbstractItemView.SelectRows)
        layout.addWidget(self.table)

        btn_layout = QHBoxLayout()
        self.btn_add = QPushButton("📁 Ajouter un dossier...")
        self.btn_add.setMinimumWidth(150)
        self.btn_add.clicked.connect(self._add_folder)
        self.btn_remove = QPushButton("✕ Supprimer le dossier")
        self.btn_remove.setMinimumWidth(150)
        self.btn_remove.clicked.connect(self._remove_folder)
        self.btn_close = QPushButton("Fermer")
        self.btn_close.setMinimumWidth(80)
        self.btn_close.clicked.connect(self.accept)

        btn_layout.addWidget(self.btn_add)
        btn_layout.addWidget(self.btn_remove)
        btn_layout.addStretch()
        btn_layout.addWidget(self.btn_close)
        layout.addLayout(btn_layout)

        self._refresh_table()

    def _refresh_table(self):
        all_dirs = global_plugin_manager.get_all_directories()
        customs = set(global_plugin_manager.custom_directories)
        self.table.setRowCount(len(all_dirs))

        for row, path in enumerate(all_dirs):
            item_path = QTableWidgetItem(path)
            item_path.setToolTip(path)
            is_custom = path in customs
            item_type = QTableWidgetItem("Personnalisé (Cubase/User)" if is_custom else "Système Standard")
            if not is_custom:
                item_path.setForeground(QColor("#94a3b8"))
                item_type.setForeground(QColor("#64748b"))
            else:
                item_path.setForeground(QColor("#38bdf8"))
                item_type.setForeground(QColor("#38bdf8"))

            self.table.setItem(row, 0, item_path)
            self.table.setItem(row, 1, item_type)

    def _add_folder(self):
        folder = QFileDialog.getExistingDirectory(self, "Sélectionner un dossier de plugins VST3")
        if folder:
            if global_plugin_manager.add_custom_directory(folder):
                self._refresh_table()
                self.folders_changed.emit()
            else:
                QMessageBox.information(self, "Information", "Ce dossier est déjà présent dans la liste.")

    def _remove_folder(self):
        row = self.table.currentRow()
        if row >= 0:
            path = self.table.item(row, 0).text()
            if path in global_plugin_manager.custom_directories:
                global_plugin_manager.remove_custom_directory(path)
                self._refresh_table()
                self.folders_changed.emit()
            else:
                QMessageBox.warning(self, "Action impossible", "Les dossiers système standards ne peuvent pas être supprimés.")


class PluginManagerDialog(QDialog):
    """
    Gestionnaire complet des plugins VST3 inspiré de Cubase.
    Permet de scanner, filtrer, visualiser les instruments et effets et tester leur interface.
    """
    def __init__(self, parent=None):
        super().__init__(parent)
        self.setWindowTitle("Gestionnaire de Plugins VST3 - NovaDAW")
        self.setMinimumSize(780, 420)
        self.resize(850, 520)
        self.setSizeGripEnabled(True)
        self.setStyleSheet("""
            QDialog { background-color: #161820; color: #f1f5f9; }
            QLabel { color: #94a3b8; font-size: 12px; }
            QLineEdit {
                background-color: #1f222e;
                color: #ffffff;
                border: 1px solid #33384a;
                border-radius: 4px;
                padding: 6px 10px;
                font-size: 12px;
            }
            QLineEdit:focus { border-color: #38bdf8; }
            QPushButton {
                background-color: #242838;
                color: #e2e8f0;
                border: 1px solid #383d54;
                border-radius: 4px;
                padding: 6px 14px;
                font-size: 12px;
            }
            QPushButton:hover { background-color: #30354a; border-color: #38bdf8; }
            QPushButton#btn_accent {
                background-color: #0284c7;
                color: #ffffff;
                font-weight: bold;
                border: none;
            }
            QPushButton#btn_accent:hover { background-color: #0369a1; }
            QTableWidget {
                background-color: #121318;
                border: 1px solid #282a36;
                gridline-color: #1e2029;
                color: #f8fafc;
                font-size: 12px;
            }
            QHeaderView::section {
                background-color: #1b1d26;
                color: #94a3b8;
                padding: 6px;
                border: 1px solid #252834;
                font-weight: bold;
            }
            QProgressBar {
                background-color: #121318;
                border: 1px solid #282a36;
                border-radius: 4px;
                text-align: center;
                color: #ffffff;
                height: 16px;
            }
            QProgressBar::chunk { background-color: #38bdf8; border-radius: 3px; }
        """)

        self.scan_worker: Optional[PluginScanWorker] = None
        self._init_ui()
        self._populate_table()

    def _init_ui(self):
        layout = QVBoxLayout(self)
        layout.setSpacing(10)

        # 1. Barre d'outils supérieure
        top_bar = QHBoxLayout()
        top_bar.setSpacing(8)

        self.txt_search = QLineEdit()
        self.txt_search.setPlaceholderText("🔍 Filtrer les plugins par nom...")
        self.txt_search.textChanged.connect(self._filter_table)
        top_bar.addWidget(self.txt_search, stretch=2)

        self.btn_scan = QPushButton("🔍 Scanner les dossiers")
        self.btn_scan.setObjectName("btn_accent")
        self.btn_scan.setMinimumWidth(150)
        self.btn_scan.clicked.connect(lambda: self.start_scan(deep_scan=False))
        top_bar.addWidget(self.btn_scan)

        self.btn_deep_scan = QPushButton("🌐 Scanner tout le PC")
        self.btn_deep_scan.setMinimumWidth(140)
        self.btn_deep_scan.setToolTip("Recherche en profondeur tous les plugins VST3 et VST2 sur l'ordinateur")
        self.btn_deep_scan.clicked.connect(lambda: self.start_scan(deep_scan=True))
        top_bar.addWidget(self.btn_deep_scan)

        self.btn_add_file = QPushButton("➕ Ajouter (.vst3/.dll)...")
        self.btn_add_file.setMinimumWidth(145)
        self.btn_add_file.clicked.connect(self._add_single_file)
        top_bar.addWidget(self.btn_add_file)

        self.btn_folders = QPushButton("📁 Gérer dossiers...")
        self.btn_folders.setMinimumWidth(125)
        self.btn_folders.clicked.connect(self._open_folders_dialog)
        top_bar.addWidget(self.btn_folders)

        layout.addLayout(top_bar)

        # 2. Zone de progression (masquée par défaut)
        self.progress_frame = QFrame()
        self.progress_frame.setVisible(False)
        pf_layout = QVBoxLayout(self.progress_frame)
        pf_layout.setContentsMargins(0, 4, 0, 4)
        pf_layout.setSpacing(4)

        self.lbl_progress = QLabel("Analyse des plugins...")
        pf_layout.addWidget(self.lbl_progress)

        self.progress_bar = QProgressBar()
        self.progress_bar.setRange(0, 100)
        pf_layout.addWidget(self.progress_bar)
        layout.addWidget(self.progress_frame)

        # 3. Tableau des plugins
        self.table = QTableWidget()
        self.table.setColumnCount(5)
        self.table.setHorizontalHeaderLabels(["Nom du Plugin", "Type & Format", "Compatibilité", "Paramètres", "Emplacement"])
        self.table.horizontalHeader().setSectionResizeMode(0, QHeaderView.ResizeToContents)
        self.table.horizontalHeader().setSectionResizeMode(1, QHeaderView.ResizeToContents)
        self.table.horizontalHeader().setSectionResizeMode(2, QHeaderView.ResizeToContents)
        self.table.horizontalHeader().setSectionResizeMode(3, QHeaderView.ResizeToContents)
        self.table.horizontalHeader().setSectionResizeMode(4, QHeaderView.Stretch)
        self.table.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.table.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.table.doubleClicked.connect(self._on_table_double_clicked)
        layout.addWidget(self.table)

        # 4. Barre d'action inférieure
        bottom_bar = QHBoxLayout()
        self.lbl_stats = QLabel("")
        bottom_bar.addWidget(self.lbl_stats)

        bottom_bar.addStretch()

        self.btn_open_gui = QPushButton("🎹 Ouvrir l'interface du plugin [e]")
        self.btn_open_gui.setMinimumWidth(215)
        self.btn_open_gui.clicked.connect(self._open_selected_editor)
        bottom_bar.addWidget(self.btn_open_gui)

        self.btn_close = QPushButton("Fermer")
        self.btn_close.setMinimumWidth(80)
        self.btn_close.clicked.connect(self.accept)
        bottom_bar.addWidget(self.btn_close)

        layout.addLayout(bottom_bar)

    def _populate_table(self):
        plugins = global_plugin_manager.plugins
        self.table.setRowCount(len(plugins))

        inst_count = 0
        fx_count = 0
        comp_count = 0
        vst2_count = 0
        vst3_count = 0

        for row, p in enumerate(plugins):
            # Nom
            item_name = QTableWidgetItem(p.name)
            item_name.setData(Qt.UserRole, p.file_path)

            # Type & Format
            fmt_badge = f" [{p.format.upper()}]" if hasattr(p, "format") and p.format else " [VST3]"
            if p.format == "vst2":
                vst2_count += 1
            else:
                vst3_count += 1

            if p.plugin_type == "instrument":
                type_str = f"🎹 Instrument{fmt_badge}"
                type_color = "#38bdf8"
                inst_count += 1
            elif p.plugin_type == "effect":
                type_str = f"🎛️ Effet{fmt_badge}"
                type_color = "#a855f7"
                fx_count += 1
            else:
                type_str = f"❓ Inconnu{fmt_badge}"
                type_color = "#94a3b8"

            item_type = QTableWidgetItem(type_str)
            item_type.setForeground(QColor(type_color))

            # Compatibilité
            if p.is_compatible:
                comp_str = "Compatible ✅"
                comp_color = "#10b981"
                comp_count += 1
            else:
                comp_str = "Incompatible ❌"
                comp_color = "#ef4444"

            item_comp = QTableWidgetItem(comp_str)
            item_comp.setForeground(QColor(comp_color))
            if p.error_message:
                item_comp.setToolTip(f"Détail : {p.error_message}")

            # Paramètres
            item_params = QTableWidgetItem(str(p.parameters_count))
            item_params.setTextAlignment(Qt.AlignCenter)

            # Chemin
            item_path = QTableWidgetItem(p.file_path)
            item_path.setToolTip(p.file_path)
            item_path.setForeground(QColor("#64748b"))

            self.table.setItem(row, 0, item_name)
            self.table.setItem(row, 1, item_type)
            self.table.setItem(row, 2, item_comp)
            self.table.setItem(row, 3, item_params)
            self.table.setItem(row, 4, item_path)

        fmt_info = f" ({vst3_count} VST3, {vst2_count} VST2)" if vst2_count > 0 else ""
        self.lbl_stats.setText(
            f"Total : {len(plugins)} plugins ({inst_count} instruments, {fx_count} effets) | "
            f"{comp_count} compatibles{fmt_info}"
        )
        self._filter_table(self.txt_search.text())

    def _filter_table(self, query: str):
        q = query.strip().lower()
        for row in range(self.table.rowCount()):
            name_item = self.table.item(row, 0)
            type_item = self.table.item(row, 1)
            path_item = self.table.item(row, 4)
            text = (name_item.text() if name_item else "") + " " + (type_item.text() if type_item else "") + " " + (path_item.text() if path_item else "")
            self.table.setRowHidden(row, q not in text.lower())

    def reject(self):
        if getattr(self, "scan_worker", None) and self.scan_worker.isRunning():
            self.scan_worker.requestInterruption()
            self.lbl_progress.setText("Arrêt après le plugin en cours…")
            return
        super().reject()

    def start_scan(self, deep_scan: bool = False):
        """Lance un scan asynchrone des répertoires standards et personnalisés"""
        if getattr(self, "scan_worker", None) and self.scan_worker.isRunning():
            return
        dirs = global_plugin_manager.get_all_directories()
        if not dirs:
            QMessageBox.information(self, "Aucun dossier", "Aucun dossier de plugins configuré.")
            return

        self.btn_scan.setEnabled(False)
        self.btn_deep_scan.setEnabled(False)
        self.progress_frame.setVisible(True)
        self.lbl_progress.setText("Recherche approfondie des plugins VST3 et VST2 sur l'ordinateur..." if deep_scan else "Recherche des plugins VST3 et VST2...")
        self.progress_bar.setValue(0)

        cache_map = {p.file_path: p for p in global_plugin_manager.plugins}
        self.scan_worker = PluginScanWorker(
            directories=dirs,
            parent=self,
            incremental=True,
            existing_cache=cache_map,
            deep_scan=deep_scan
        )
        self.scan_worker.progress.connect(self._on_scan_progress)
        self.scan_worker.finished_scan.connect(self._on_scan_finished)
        self.scan_worker.start()

    def _on_scan_progress(self, current: int, total: int, name: str):
        pct = int((current / max(1, total)) * 100)
        self.progress_bar.setValue(pct)
        self.lbl_progress.setText(f"Analyse ({current}/{total}) : {name}")

    def _on_scan_finished(self, results: list):
        self.progress_frame.setVisible(False)
        self.btn_scan.setEnabled(True)
        self.btn_deep_scan.setEnabled(True)
        self.scan_worker.wait()
        if self.scan_worker.isInterruptionRequested():
            found = {p.file_path: p for p in global_plugin_manager.plugins}
            found.update({p.file_path: p for p in results})
            results = list(found.values())
        global_plugin_manager.plugins = results
        global_plugin_manager.save_cache()
        global_plugin_manager.scan_updated.emit()
        self._populate_table()
        QMessageBox.information(
            self,
            "Scan terminé",
            f"Analyse terminée avec succès !\n{len(results)} plugins trouvés et validés."
        )

    def _add_single_file(self):
        file_path, _ = QFileDialog.getOpenFileName(
            self,
            "Ajouter un plugin VST3 ou VST2",
            "",
            "Plugins Audio VST (*.vst3 *.dll);;Plugins VST3 (*.vst3);;Plugins VST2 (*.dll);;Tous les fichiers (*.*)"
        )
        if file_path:
            info = analyze_plugin_file(file_path, self)
            self._populate_table()
            status = "compatible et prêt à l'emploi ✅" if info.is_compatible else f"incompatible ❌ ({info.error_message})"
            QMessageBox.information(
                self,
                "Plugin ajouté",
                f"Le plugin '{info.name}' a été analysé :\n{status}"
            )

    def _open_folders_dialog(self):
        dlg = PluginFolderManagerDialog(self)
        dlg.folders_changed.connect(self.start_scan)
        dlg.exec()

    def _open_selected_editor(self):
        row = self.table.currentRow()
        if row >= 0:
            name_item = self.table.item(row, 0)
            file_path = name_item.data(Qt.UserRole)
            info = next((p for p in global_plugin_manager.plugins if p.file_path == file_path), None)
            if info and not info.is_compatible:
                QMessageBox.information(
                    self,
                    f"Informations sur {info.name}",
                    f"Plugin : {info.name}\n"
                    f"Format : {getattr(info, 'format', 'inconnu').upper()}\n"
                    f"Fichier : {info.file_path}\n\n"
                    f"Diagnostic :\n{info.error_message or 'Plugin incompatible ou non chargeable directement.'}"
                )
                return
            open_plugin_editor_gui(file_path, self)
        else:
            QMessageBox.information(self, "Sélection requise", "Veuillez sélectionner un plugin dans la liste.")

    def _on_table_double_clicked(self, index):
        self._open_selected_editor()
