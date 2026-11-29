from types import SimpleNamespace

import numpy as np
import pytest
import soundfile as sf
from PySide6.QtWidgets import QWidget

from core.actions.synth import configure_synth
from core.audio_engine import AudioEngine
from core.preset_manager import PresetManager
from core.project import MidiClip, MidiNote, Project, Track
from core.serializer import load_project, save_project
from plugins.synth.synth_plugin import NovaSynthPlugin
from ui.plugin_dialogs import NativePluginDialog


def dry_synth():
    synth = NovaSynthPlugin()
    synth.configure_effects({"delay": {"enabled": False}, "reverb": {"enabled": False}})
    synth.layers = synth.layers[:1]
    synth.layers[0].waveform = "sine"
    synth.layers[0].attack = 0.001
    synth.layers[0].release = 0.01
    synth.layers[0].filter_env_amount = 0.0
    return synth


@pytest.mark.parametrize("settings", [
    {"saturation_enabled": True, "saturation_drive": 14.0, "saturation_mix": 0.8},
    {"chorus": {"enabled": True, "rate_hz": 0.8, "depth": 0.7, "mix": 0.65}},
    {"eq": {"enabled": True, "low_db": -6.0, "mid_db": 3.5, "high_db": 5.0}},
])
def test_new_effect_is_audible_and_keeps_state_between_blocks(settings):
    synth = dry_synth()
    rate = 48000
    time = np.arange(5000) / rate
    signal = (0.3 * np.sin(2 * np.pi * 110 * time) + 0.2 * np.sin(2 * np.pi * 6200 * time)).astype(np.float32)
    audio = np.column_stack((signal, signal))
    dry = synth.create_isolated_context(rate).process(audio, synth, 2.0)
    np.testing.assert_array_equal(dry, audio)

    synth.configure_effects(settings)
    wet = synth.create_isolated_context(rate).process(audio, synth, 2.0)
    context = synth.create_isolated_context(rate)
    blocked = np.concatenate([context.process(part, synth, 2.0) for part in np.array_split(audio, 17)])
    assert wet.dtype == np.float32 and np.isfinite(wet).all()
    assert np.sqrt(np.mean((wet - dry) ** 2)) > 0.01
    np.testing.assert_allclose(blocked, wet, atol=2e-6)
    if "chorus" in settings:
        assert np.max(np.abs(wet[:, 0] - wet[:, 1])) > 0.05


def test_delay_follows_tempo_and_rings_out_on_the_assigned_bus():
    synth = dry_synth()
    synth.configure_effects({"delay": {"enabled": True, "division": "1/4", "feedback": 0, "mix": 1}})
    synth.layers[0].output_bus = 2
    notes = [MidiNote(pitch=60, start_beat=0, duration=0.05, velocity=110)]
    rate, frames = 48000, 256
    for bpm in (90, 150):
        bps = bpm / 60.0
        synth.reset()
        block = frames * bps / rate
        outputs = [synth.render_slice_all_buses(notes if i == 0 else [], i * block, (i + 1) * block, bps, frames, rate)
                   for i in range(145)]
        assert not np.any(np.concatenate([output[1] for output in outputs]))
        routed = np.concatenate([output[2] for output in outputs])
        echo_frame = round(rate / bps)
        assert np.max(np.abs(routed[frames:echo_frame - 1])) < 1e-7
        assert np.max(np.abs(routed[echo_frame:echo_frame + frames])) > 0.05


def test_reverb_width_controls_only_the_stereo_tail():
    synth = dry_synth()
    rate = 44100
    signal = np.zeros((4096, 2), dtype=np.float32)
    signal[0] = [0.9, 0.1]
    synth.configure_effects({"reverb": {"enabled": True, "mix": 1, "width": 1}})
    wide = synth.create_isolated_context(rate).process(signal, synth, 2.0)
    synth.configure_effects({"reverb": {"width": 0}})
    narrow = synth.create_isolated_context(rate).process(signal, synth, 2.0)
    np.testing.assert_allclose(wide[0], narrow[0], atol=2e-8)
    np.testing.assert_allclose(narrow[1:, 0], narrow[1:, 1], atol=1e-7)
    assert np.max(np.abs(wide[1:, 0] - wide[1:, 1])) > 0.04


def test_fx_round_trip_and_legacy_state(qapp, tmp_path):
    synth = dry_synth()
    legacy = synth.get_state()
    for key in ("saturation_enabled", "saturation_mix", "chorus", "eq"):
        del legacy[key]
    del legacy["delay"]["division"]

    track = Track(name="Layered", track_type="midi", plugin_path="novadaw.synth")
    track.plugins.append(synth)
    project = Project(name="Effects")
    project.add_track(track)
    owner = QWidget()
    owner.project = project
    dirty = []
    owner.set_dirty = dirty.append
    dialog = NativePluginDialog(synth, parent=owner, track=track)
    panel = dialog.editor.fx_panel
    panel.switches["chorus"].click()
    panel.sliders["chorus", "mix"][0].setValue(47)
    panel.delay_division.setCurrentIndex(panel.delay_division.findData("1/8D"))
    assert not panel.sliders["delay", "time_sec"][0].isEnabled()
    assert dirty == [True, True, True]

    app = SimpleNamespace(project=project)
    result = configure_synth(app, track.id, effects={"eq": {"enabled": True, "low_db": -6.0}})
    assert result["state"]["eq"]["low_db"] == -6.0
    path = str(tmp_path / "effects.ndaw")
    save_project(project, path)
    restored = load_project(path).tracks[0].plugins[0]
    assert restored.get_effects_state() == synth.get_effects_state()
    assert restored.chorus["enabled"] and restored.chorus["mix"] == 0.47
    assert restored.delay_division == "1/8D"
    manager = PresetManager(tmp_path / "presets")
    preset = manager.save_preset(synth, "FX Patch")
    saved_synth = NovaSynthPlugin()
    assert manager.load_preset(saved_synth, preset)
    assert saved_synth.get_effects_state() == synth.get_effects_state()

    restored.set_state(legacy)
    assert not (restored.chorus["enabled"] or restored.eq["enabled"] or restored.saturation_enabled)
    assert restored.delay_division == "free"
    dialog.close()


def test_effects_are_in_realtime_and_asio_guard_render(qapp, tmp_path):
    rate, bpm = 48000, 96
    project = Project(name="Effects render", bpm=bpm)
    track = Track(name="NovaSynth", track_type="midi", plugin_path="novadaw.synth")
    clip = MidiClip(start_beat=0.0, length_beats=1.0)
    clip.notes = [MidiNote(pitch=60, start_beat=0.0, duration=0.12, velocity=100)]
    track.clips.append(clip)
    synth = dry_synth()
    synth.configure_effects({
        "saturation_enabled": True, "chorus": {"enabled": True}, "eq": {"enabled": True, "low_db": -5},
        "delay": {"enabled": True, "division": "1/4", "feedback": 0, "mix": 0.5},
    })
    track.plugins.append(synth)
    project.add_track(track)

    engine = AudioEngine(sample_rate=rate, block_size=512)
    engine._asio_guard_enabled = False
    engine.set_project(project)
    try:
        bps = bpm / 60.0
        cached = engine._render_track_offline(track, bpm, rate, 2.0)
        realtime = []
        for start in range(0, len(cached), 512):
            frames = min(512, len(cached) - start)
            audio, _ = engine._render_track_generator_slice(track, start * bps / rate, (start + frames) * bps / rate, frames, bpm)
            realtime.append(audio)
        np.testing.assert_allclose(np.concatenate(realtime), cached, atol=2e-5)
        assert np.max(np.abs(cached[int(rate / bps):int(rate / bps) + 2000])) > 0.01
        path = str(tmp_path / "synth.wav")
        assert engine.export_wav(path, 1)
        wav, export_rate = sf.read(path)
        assert export_rate == rate
        assert np.max(np.abs(wav[int(rate / bps):int(rate / bps) + 2000])) > 0.005
    finally:
        engine.close()
