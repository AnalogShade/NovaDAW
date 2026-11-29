"""Tests for core.paths and bundled vs user preset resolution."""
import json
import sys
from pathlib import Path

from core import paths
from core.preset_manager import PresetManager


def test_dev_mode_paths_point_to_repo_root():
    repo_root = Path(__file__).resolve().parent.parent
    assert not paths.is_frozen()
    assert paths.get_bundle_root() == repo_root
    assert paths.get_resource_path("assets", "nova_icon.ico") == repo_root / "assets" / "nova_icon.ico"
    assert paths.get_settings_file() == repo_root / "settings.json"
    assert paths.get_user_presets_dir() == repo_root / "presets"
    assert paths.get_recordings_dir() == repo_root / "recordings"


def test_frozen_mode_separates_bundle_and_writable_user_dirs(monkeypatch, tmp_path):
    bundle_dir = tmp_path / "bundle"
    bundle_dir.mkdir()
    fake_home = tmp_path / "home"
    (fake_home / "Documents").mkdir(parents=True)

    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setattr(sys, "_MEIPASS", str(bundle_dir), raising=False)
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: fake_home))

    assert paths.is_frozen()
    assert paths.get_bundle_root() == bundle_dir.resolve()
    assert paths.get_resource_path("core", "bin", "nova_dsp.dll") == bundle_dir.resolve() / "core" / "bin" / "nova_dsp.dll"
    assert paths.get_settings_file() == fake_home / ".novadaw" / "settings.json"
    assert paths.get_user_presets_dir() == fake_home / ".novadaw" / "presets"
    assert paths.get_bundled_presets_dir() == bundle_dir.resolve() / "presets"
    assert paths.get_recordings_dir() == fake_home / "Documents" / "NovaDAW" / "Recordings"


def test_preset_manager_reads_bundled_factory_presets_when_frozen(monkeypatch, tmp_path):
    bundle_dir = tmp_path / "bundle"
    factory_dir = bundle_dir / "presets" / "novadaw.synth"
    factory_dir.mkdir(parents=True)
    factory_preset = {
        "version": "1.0",
        "name": "Bundled Pad",
        "plugin_type_id": "novadaw.synth",
        "author": "NovaDAW Factory",
        "state": {"master_volume": 0.77},
    }
    (factory_dir / "Bundled Pad.json").write_text(json.dumps(factory_preset), encoding="utf-8")

    fake_home = tmp_path / "home"
    fake_home.mkdir()

    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setattr(sys, "_MEIPASS", str(bundle_dir), raising=False)
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: fake_home))

    pm = PresetManager()
    assert pm.is_factory_preset("novadaw.synth", "Bundled Pad")
    listed = pm.list_presets("novadaw.synth")
    assert any(p["name"] == "Bundled Pad" and p["is_factory"] for p in listed)

    class DummySynth:
        plugin_type_id = "novadaw.synth"
        name = "NovaSynth"
        preset_name = ""

        def __init__(self):
            self.state = {}

        def get_state(self):
            return dict(self.state)

        def set_state(self, state):
            self.state = dict(state)

    synth = DummySynth()
    assert pm.load_preset(synth, "Bundled Pad")
    assert synth.state == {"master_volume": 0.77}

    saved = Path(pm.save_preset(synth, "User Custom", state={"master_volume": 0.9}))
    assert saved.exists()
    assert str(fake_home / ".novadaw" / "presets") in str(saved)
    assert not (bundle_dir / "presets" / "novadaw.synth" / "User Custom.json").exists()
