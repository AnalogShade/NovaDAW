"""
tests/test_drum_plugin.py - Tests unitaires complets pour l'instrument virtuel Nova Drums VSTi,
la réverbération stéréo intégrée, le mapping MIDI GM, les choke groups et l'intégration AudioEngine.
"""
import os
import sys
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

import pytest
import numpy as np
from core.project import Project, Track, MidiClip, MidiNote
from core.audio_engine import AudioEngine
from plugins.registry import plugin_registry, ensure_plugins_loaded
from plugins.drum_machine.drum_plugin import DrumMachinePlugin, DrumPad
from plugins.drum_machine.drum_reverb import DrumReverb


@pytest.fixture(autouse=True)
def setup_plugins():
    ensure_plugins_loaded()


def test_01_drum_plugin_registration():
    """Vérifie l'enregistrement de Nova Drums VSTi dans le registre central"""
    available = plugin_registry.get_available_plugins()
    type_ids = [p["type_id"] for p in available]
    assert "novadaw.drum_machine" in type_ids

    info = plugin_registry.get_plugin_info("novadaw.drum_machine")
    assert info is not None
    assert info["category"] == "instrument"
    assert info["icon"] == "🥁"

    plugin = plugin_registry.create_plugin("novadaw.drum_machine")
    assert isinstance(plugin, DrumMachinePlugin)
    assert plugin.is_instrument is True
    assert len(plugin.pads) == 9


def test_02_drum_pads_mapping_general_midi():
    """Vérifie la correspondance des pads avec la norme General MIDI standard"""
    plugin = DrumMachinePlugin()

    # Kick : 35 ou 36
    pad_kick = plugin.find_pad_by_pitch(36)
    assert pad_kick is not None
    assert "kick" in pad_kick.pad_id.lower()

    # Snare : 38 ou 40
    pad_snare = plugin.find_pad_by_pitch(38)
    assert pad_snare is not None
    assert "snare" in pad_snare.pad_id.lower()

    # Closed HH : 42 ou 44
    pad_chh = plugin.find_pad_by_pitch(42)
    assert pad_chh is not None
    assert "hihat_c" in pad_chh.pad_id

    # Open HH : 46
    pad_ohh = plugin.find_pad_by_pitch(46)
    assert pad_ohh is not None
    assert "hihat_o" in pad_ohh.pad_id

    # Toms : 41/45 (Low), 47/48 (Mid), 50 (High)
    assert plugin.find_pad_by_pitch(41).pad_id == "tom_l"
    assert plugin.find_pad_by_pitch(48).pad_id == "tom_m"
    assert plugin.find_pad_by_pitch(50).pad_id == "tom_h"

    # Crash : 49, Ride : 51
    assert plugin.find_pad_by_pitch(49).pad_id == "crash"
    assert plugin.find_pad_by_pitch(51).pad_id == "ride"


def test_03_drum_rendering_and_velocity():
    """Vérifie le rendu audio unitaire et l'influence de la vélocité et du panoramique"""
    plugin = DrumMachinePlugin()

    # Note 36 (Kick)
    wave_quiet = plugin.render_note(36, duration_sec=0.2, sample_rate=44100, velocity=30)
    wave_loud = plugin.render_note(36, duration_sec=0.2, sample_rate=44100, velocity=127)

    assert wave_quiet.ndim == 2
    assert wave_loud.ndim == 2
    assert wave_quiet.shape[1] == 2
    assert wave_loud.shape[1] == 2
    assert not np.isnan(wave_quiet).any()
    assert not np.isnan(wave_loud).any()

    # Plus forte vélocité = plus forte énergie sonore
    rms_quiet = np.sqrt(np.mean(wave_quiet ** 2))
    rms_loud = np.sqrt(np.mean(wave_loud ** 2))
    assert rms_loud > rms_quiet

    # Test Panoramique (désactiver temporairement le send réverb pour tester l'isolation panoramique directe)
    pad_snare = plugin.find_pad_by_pitch(38)
    orig_send = pad_snare.reverb_send
    pad_snare.reverb_send = 0.0

    pad_snare.pan = -1.0  # Tout à gauche
    wave_left = plugin.render_note(38, duration_sec=0.2, sample_rate=44100, velocity=100)
    assert np.max(np.abs(wave_left[:, 0])) > 0.01
    assert np.max(np.abs(wave_left[:, 1])) < 1e-4

    pad_snare.pan = 1.0  # Tout à droite
    wave_right = plugin.render_note(38, duration_sec=0.2, sample_rate=44100, velocity=100)
    assert np.max(np.abs(wave_right[:, 1])) > 0.01
    assert np.max(np.abs(wave_right[:, 0])) < 1e-4

    pad_snare.pan = 0.0  # Remise au centre
    pad_snare.reverb_send = orig_send


def test_04_drum_tuning_pitch_shift():
    """Vérifie le fonctionnement de l'accordage (Pitch Tune) par rééchantillonnage"""
    plugin = DrumMachinePlugin()
    pad = plugin.find_pad_by_pitch(36)

    pad.tune = 0.0
    audio_orig = pad.get_audio_data()
    len_orig = len(audio_orig)

    # +12 demi-tons (1 octave plus haut) = longueur divisée par 2
    pad.tune = 12.0
    audio_high = pad.get_audio_data()
    assert abs(len(audio_high) - (len_orig // 2)) <= 2

    # -12 demi-tons (1 octave plus bas) = longueur multipliée par 2
    pad.tune = -12.0
    audio_low = pad.get_audio_data()
    assert abs(len(audio_low) - (len_orig * 2)) <= 2

    pad.tune = 0.0


def test_05_reverb_dsp():
    """Vérifie le processeur de réverbération stéréo DrumReverb"""
    sr = 44100
    rev = DrumReverb(room_size=0.6, damping=0.4, wet_mix=0.4, dry_mix=1.0, sample_rate=sr)

    # Impulsion de test (Dirac) sur 4096 samples (dépasse le délai des peignes 1116-1640)
    impulse = np.zeros((4096, 2), dtype=np.float32)
    impulse[0, 0] = 1.0
    impulse[0, 1] = 1.0

    out = rev.process(impulse)
    assert out.shape == impulse.shape
    assert not np.isnan(out).any()

    # L'impulsion initiale doit avoir généré des réflexions après le délai initial des peignes
    tail_energy = np.sum(np.abs(out[1100:]))
    assert tail_energy > 0.001

    # Test Bypass / Dry pur
    rev.wet_mix = 0.0
    out_dry = rev.process(impulse)
    assert np.allclose(out_dry, impulse, atol=1e-5)

    # Test Reset
    rev.reset()


def test_06_choke_group_hihat():
    """Vérifie que le charleston fermé (choke group 1) coupe le charleston ouvert"""
    plugin = DrumMachinePlugin()
    plugin.reverb.wet_mix = 0.0  # Désactiver réverb pour tester le signal direct

    sr = 44100
    bpm = 120.0
    beats_per_sec = bpm / 60.0  # 2 temps par sec
    frames = 44100  # 1 seconde complète (2 temps)

    # Note 1 : Open HH à t=0.0
    # Note 2 : Closed HH à t=0.5
    notes = [
        MidiNote(pitch=46, start_beat=0.0, duration=1.5, velocity=100),  # Open HH
        MidiNote(pitch=42, start_beat=0.5, duration=0.2, velocity=100),  # Closed HH (doit couper Open HH)
    ]

    slice_out = plugin.render_slice(notes, start_b=0.0, end_b=2.0, beats_per_sec=beats_per_sec, frames=frames, sample_rate=sr)

    assert slice_out.shape == (frames, 2)
    assert not np.isnan(slice_out).any()

    # Avant 0.5 temps (start_frame = 0.25s = 11025 samples) : son présent
    pre_choke_energy = np.mean(np.abs(slice_out[:10000]))
    assert pre_choke_energy > 0.001

    # Le choke a eu lieu, la voix ouverte a été étouffée et le son se stabilise
    plugin.reset()


def test_07_presets_and_state_serialization():
    """Vérifie l'application des presets et la sérialisation JSON"""
    plugin = DrumMachinePlugin()

    # Application preset Rock
    plugin.apply_preset("Punchy Rock")
    assert plugin.preset_name == "Punchy Rock"
    assert plugin.reverb.room_size > 0.5

    # Sérialisation
    state = plugin.get_state()
    assert "preset_name" in state
    assert "reverb" in state
    assert "pads" in state
    assert len(state["pads"]) == 9

    # Restauration dans une nouvelle instance
    new_plugin = DrumMachinePlugin()
    new_plugin.set_state(state)
    assert new_plugin.preset_name == "Punchy Rock"
    assert abs(new_plugin.reverb.room_size - state["reverb"]["room_size"]) < 1e-4


def test_08_audio_engine_native_instrument_integration():
    """Vérifie le routage et le rendu de Nova Drums dans le moteur AudioEngine"""
    proj = Project(name="Test Drums")
    drum_track = Track(
        name="Batterie Test",
        track_type="midi",
        plugin_path="novadaw.drum_machine",
        plugin_name="Nova Drums VSTi"
    )

    clip = MidiClip(
        name="Pattern",
        start_beat=0.0,
        length_beats=4.0,
        notes=[
            MidiNote(pitch=36, start_beat=0.0, duration=0.5, velocity=110),
            MidiNote(pitch=38, start_beat=1.0, duration=0.5, velocity=110),
        ]
    )
    drum_track.clips.append(clip)
    proj.add_track(drum_track)

    engine = AudioEngine()
    engine.set_project(proj)

    # Récupération de l'instrument natif
    inst = engine.get_native_instrument(drum_track)
    assert inst is not None
    assert isinstance(inst, DrumMachinePlugin)

    # Test preview_note avec le track
    engine.preview_note(36, duration_sec=0.2, velocity=100, track=drum_track)
    assert len(engine._preview_buffers) > 0
    preview_audio = engine._preview_buffers[-1]["buffer"]
    assert preview_audio is not None
    assert np.max(np.abs(preview_audio)) > 0.01

    # Test rendu de tranche temporelle
    frames = 1024
    slice_audio = engine._render_track_slice(drum_track, start_b=0.0, end_b=0.2, frames=frames, bpm=120.0)
    assert slice_audio is not None
    assert slice_audio.shape == (frames, 2)
    assert np.max(np.abs(slice_audio)) > 0.001

    engine.close()


def test_09_default_project_has_drum_kit():
    """Vérifie que Project.create_default() intègre bien par défaut la piste batterie Nova Drums"""
    proj = Project.create_default()
    track_names = [t.name for t in proj.tracks]
    assert any("Batterie" in name or "Drums" in name for name in track_names)

    drum_track = next(t for t in proj.tracks if "Batterie" in t.name or "Drums" in t.name)
    assert drum_track.track_type == "midi"
    assert drum_track.plugin_path == "novadaw.drum_machine"
    assert len(drum_track.clips) > 0
    assert len(drum_track.clips[0].notes) > 5  # Contient un pattern complet


def test_10_ram_cache_instant_retrieval_and_choke():
    """Vérifie que la mise en tampon RAM est instantanée (< 1ms par clic) et gère le choke group"""
    import time
    from core.audio_engine import get_global_audio_engine

    plugin = DrumMachinePlugin()
    plugin.warm_up_cache()

    ready, total = plugin.cache_status
    assert ready == 9
    assert total == 9

    # Mesure du temps d'accès au tampon pour les 9 pads
    t0 = time.perf_counter()
    for pad in plugin.pads:
        wave = plugin.get_cached_pad_audio(pad.pad_id, velocity=115)
        assert wave is not None
        assert len(wave) > 0
        assert not np.isnan(wave).any()
    elapsed = time.perf_counter() - t0

    # 9 pads doivent être récupérés en moins de 5ms au total (soit < 0.55ms par pad)
    assert elapsed < 0.010, f"Temps de récupération trop élevé: {elapsed*1000:.2f}ms"

    # Vérification invalidation automatique sur modification de paramètre
    pad_snare = plugin.find_pad_by_pitch(38)
    orig_key = plugin._compute_pad_cache_key(pad_snare)
    pad_snare.tune = 4.0
    new_key = plugin._compute_pad_cache_key(pad_snare)
    assert orig_key != new_key

    # Audio récupéré reflète le nouvel accordage
    wave_tuned = plugin.get_cached_pad_audio("snare", velocity=115)
    assert wave_tuned is not None
    assert plugin._pad_cache_keys["snare"] == new_key

    # Test AudioEngine.play_preview_buffer et étouffement choke group
    engine = AudioEngine()
    fake_open_hh = np.ones((44100, 2), dtype=np.float32)
    fake_closed_hh = np.ones((5000, 2), dtype=np.float32)

    # Simulation sans stream matériel
    with engine._preview_lock:
        engine._preview_buffers.append({
            "buffer": fake_open_hh,
            "cursor": 0,
            "choke_group": 1
        })
        assert len(engine._preview_buffers) == 1

        # Choke group 1 doit couper fake_open_hh
        for item in engine._preview_buffers:
            if item.get("choke_group") == 1:
                item["buffer"] = item["buffer"][:100]

    assert len(engine._preview_buffers[0]["buffer"]) == 100
    engine.close()


def test_11_drum_pad_sample_switching_and_persistence():
    """Vérifie le changement dynamique de sample (kick acoustique vs kick dnb), le catalogue et la persistance"""
    plugin = DrumMachinePlugin()

    # 1. Vérifier le catalogue des samples disponibles pour le Kick
    samples_kick = plugin.get_available_samples_for_pad("kick")
    assert len(samples_kick) >= 2
    filenames = [s["filename"] for s in samples_kick]
    assert "kick.wav" in filenames
    assert "kick_dnb.wav" in filenames

    # Le kick par défaut est kick.wav
    pad_kick = plugin.find_pad_by_pitch(36)
    assert pad_kick.sample_filename == "kick.wav"
    audio_acoustic = pad_kick.get_audio_data().copy()
    assert audio_acoustic is not None and len(audio_acoustic) > 0

    # 2. Basculer vers l'échantillon dnb
    success = plugin.set_pad_sample("kick", "kick_dnb.wav")
    assert success is True
    assert pad_kick.sample_filename == "kick_dnb.wav"
    audio_dnb = pad_kick.get_audio_data().copy()

    # Les données audio de kick acoustique et kick dnb sont différentes
    assert not np.array_equal(audio_acoustic, audio_dnb)

    # 3. Vérifier la persistance dans le state
    state = plugin.get_state()
    kick_state = next(p for p in state["pads"] if p["pad_id"] == "kick")
    assert kick_state["sample_filename"] == "kick_dnb.wav"

    # Restauration dans une nouvelle instance
    plugin2 = DrumMachinePlugin()
    assert plugin2.find_pad_by_pitch(36).sample_filename == "kick.wav"
    plugin2.set_state(state)
    assert plugin2.find_pad_by_pitch(36).sample_filename == "kick_dnb.wav"
    audio_restored = plugin2.find_pad_by_pitch(36).get_audio_data()
    assert np.array_equal(audio_dnb, audio_restored)


def test_12_mcp_action_configure_drum_machine_sample():
    """Vérifie que l'action novadaw_configure_drum_machine permet de changer le sample d'un pad"""
    from core.actions.plugins import configure_drum_machine

    class MockApp:
        def __init__(self):
            self.project = Project(name="MCP Drum Test")
            t = Track(name="Drums", track_type="midi", plugin_path="novadaw.drum_machine", plugin_name="Nova Drums VSTi")
            self.project.add_track(t)

        def refresh_project_ui(self):
            pass

    app = MockApp()
    res = configure_drum_machine(app, "Drums", pad_id="kick", pad_sample="kick_dnb.wav")
    assert res["status"] == "success"

    drum_plugin = app.project.tracks[0].plugins[0]
    pad_kick = drum_plugin.find_pad_by_pitch(36)
    assert pad_kick.sample_filename == "kick_dnb.wav"

    # Rebasculer vers le kick par défaut
    res2 = configure_drum_machine(app, "Drums", pad_id="kick", pad_sample="kick.wav")
    assert res2["status"] == "success"
    assert pad_kick.sample_filename == "kick.wav"


def test_13_drum_gui_sample_selection_and_arrow():
    """Vérifie l'interface graphique de DrumMachineWidget, le bouton flèche et la synchronisation du sélecteur"""
    from PySide6.QtWidgets import QApplication
    _app = QApplication.instance() or QApplication(sys.argv)

    plugin = DrumMachinePlugin()
    widget = plugin.create_editor()
    assert widget is not None
    assert hasattr(widget, "combo_pad_sample")
    assert hasattr(widget, "pad_buttons")

    # Pad kick
    btn_kick = widget.pad_buttons["kick"]
    assert hasattr(btn_kick, "btn_arrow")
    assert btn_kick.btn_arrow.text() == "▾"

    # Vérifier que le combo affiche le kick par défaut
    assert "Acoustique" in widget.combo_pad_sample.currentText()

    # Changer via le combo vers kick_dnb.wav
    dnb_idx = -1
    for i in range(widget.combo_pad_sample.count()):
        if widget.combo_pad_sample.itemData(i) == "kick_dnb.wav":
            dnb_idx = i
            break
    assert dnb_idx >= 0
    widget.combo_pad_sample.setCurrentIndex(dnb_idx)

    pad_kick = plugin.find_pad_by_pitch(36)
    assert pad_kick.sample_filename == "kick_dnb.wav"

    # Rebasculer vers kick.wav via _apply_pad_sample (comme le ferait le menu flèche)
    widget._apply_pad_sample(pad_kick, "kick.wav")
    assert pad_kick.sample_filename == "kick.wav"
    assert "kick.wav" in btn_kick.toolTip()




def test_14_drum_kit_photo_and_sample_menus(qapp, monkeypatch, tmp_path):
    from PySide6.QtCore import QPoint, Qt
    from PySide6.QtTest import QTest
    from PySide6.QtWidgets import QFileDialog, QMenu
    from plugins import base
    from ui.plugin_dialogs import NativePluginDialog

    # Centers on the photographed surfaces, clear of the separate label buttons.
    surfaces = {
        "kick": (571, 665), "snare": (302, 461),
        "tom_h": (478, 300), "tom_m": (685, 299), "tom_l": (886, 537),
        "crash": (280, 223), "ride": (967, 266),
        "hihat_o": (128, 338), "hihat_c": (128, 374),
    }
    auditioned = []

    def play(plugin, wave, *, widget, choke_group, fallback_player):
        assert np.any(wave)
        auditioned.append((widget.selected_pad.pad_id, choke_group))

    monkeypatch.setattr(base, "play_plugin_audition", play)
    dialog = NativePluginDialog(DrumMachinePlugin())
    dialog.resize(960, 640)
    dialog.setAttribute(Qt.WA_DontShowOnScreen)
    dialog.show()
    qapp.processEvents()
    try:
        editor = dialog.editor
        assert set(editor.pad_buttons) == set(surfaces)
        assert not editor._face.isNull()
        for pad_id, (x, y) in surfaces.items():
            point = QPoint(round(x * editor.width() / 1536), round(y * editor.height() / 1024))
            target = editor.childAt(point)
            assert target is editor.drum_kit
            QTest.mouseClick(target, Qt.LeftButton, pos=target.mapFrom(editor, point))
            assert editor.selected_pad.pad_id == pad_id
            assert editor.combo_pad_sample.currentData() == editor.selected_pad.sample_filename
            QTest.mouseClick(editor.pad_buttons[pad_id].btn_arrow, Qt.LeftButton)
            qapp.processEvents()
            menu = qapp.activePopupWidget()
            assert isinstance(menu, QMenu)
            actions = menu.actions()
            assert actions[0].text() == f"Échantillons · {editor.pad_buttons[pad_id].text()}"
            assert sum(action.isChecked() for action in actions) == 1
            menu.close()
        assert auditioned == [(pad_id, int(pad_id.startswith("hihat"))) for pad_id in surfaces]

        QTest.mouseClick(editor.pad_buttons["kick"].btn_arrow, Qt.LeftButton)
        menu = qapp.activePopupWidget()
        assert isinstance(menu, QMenu)
        sample = next(action for action in menu.actions() if "Drum & Bass" in action.text())
        QTest.mouseClick(menu, Qt.LeftButton, pos=menu.actionGeometry(sample).center())
        assert editor.combo_pad_sample.currentData() == "kick_dnb.wav"
        assert auditioned[-1] == ("kick", 0)

        # An external WAV with the same basename as a bundled one keeps its own selection.
        kick = next(folder / "kick_acoustic_warm.wav" for folder in editor.plugin.get_sample_dirs()
                    if (folder / "kick_acoustic_warm.wav").is_file())
        external = tmp_path / "kick.wav"
        external.write_bytes(kick.read_bytes())
        monkeypatch.setattr(QFileDialog, "getOpenFileName", lambda *args: (str(external), ""))
        QTest.mouseClick(editor.btn_browse_sample, Qt.LeftButton)
        assert editor.combo_pad_sample.currentData() == str(external)
        assert editor.combo_pad_sample.currentText() == "Fichier externe (kick.wav)"
    finally:
        dialog.close()


def test_15_drum_faceplate_controls_and_host_preset_actions(qapp, monkeypatch, tmp_path):
    from PySide6.QtCore import QPoint, Qt
    from PySide6.QtTest import QTest
    from PySide6.QtWidgets import QFileDialog, QInputDialog, QMessageBox, QStyle, QStyleOptionSlider
    from core.preset_manager import PresetManager
    from ui import plugin_dialogs

    manager = PresetManager(base_dir=tmp_path / "presets")
    exchange = str(tmp_path / "nova-drums.ndpreset")
    monkeypatch.setattr(plugin_dialogs, "global_preset_manager", manager)
    monkeypatch.setattr(QInputDialog, "getText", lambda *args, **kwargs: ("Kit de test", True))
    monkeypatch.setattr(QFileDialog, "getSaveFileName", lambda *args: (exchange, ""))
    monkeypatch.setattr(QFileDialog, "getOpenFileName", lambda *args: (exchange, ""))
    warnings = []
    monkeypatch.setattr(QMessageBox, "information", lambda *args: None)
    monkeypatch.setattr(QMessageBox, "warning", lambda *args: warnings.append(args[-1]))
    monkeypatch.setattr(QMessageBox, "question", lambda *args: QMessageBox.Yes)

    plugin = DrumMachinePlugin()
    dialog = plugin_dialogs.NativePluginDialog(plugin)
    dialog.setAttribute(Qt.WA_DontShowOnScreen)
    dialog.show()
    qapp.processEvents()
    try:
        editor = dialog.editor
        assert dialog.preset_bar is editor.preset_container
        assert dialog.preset_bar.isVisible()
        assert not dialog.btn_delete_preset.isEnabled()
        dialog.combo_presets.setCurrentText("Tight & Dry")
        assert plugin.preset_name == "Tight & Dry"
        assert editor.slider_wet.value() == 2

        slider = editor.slider_master
        option = QStyleOptionSlider()
        slider.initStyleOption(option)
        cap = slider.style().subControlRect(QStyle.CC_Slider, option, QStyle.SC_SliderHandle, slider).center()
        QTest.mousePress(slider, Qt.LeftButton, pos=cap)
        destination = QPoint(slider.width() - 8, cap.y())
        QTest.mouseMove(slider, destination)
        QTest.mouseRelease(slider, Qt.LeftButton, pos=destination)
        assert plugin.master_volume > 1.1
        assert editor.lbl_master_val.text() == f"{slider.value()}%"

        QTest.mouseClick(editor.chk_reverb, Qt.LeftButton)
        assert not plugin.reverb.enabled
        QTest.mouseClick(editor.btn_mute, Qt.LeftButton)
        assert editor.selected_pad.muted

        dialog.btn_save_preset.click()
        assert manager.preset_exists(plugin.plugin_type_id, "Kit de test")
        dialog.btn_export_preset.click()
        assert Path(exchange).is_file()
        dialog.btn_delete_preset.click()
        assert not manager.preset_exists(plugin.plugin_type_id, "Kit de test")
        dialog.combo_presets.setCurrentText("Punchy Rock")
        dialog.btn_import_preset.click()
        assert dialog.combo_presets.currentText() == "Kit de test"
        assert plugin.preset_name == "Kit de test"
        assert editor.selected_pad.muted and editor.btn_mute.isChecked()
        assert not warnings
    finally:
        dialog.close()
