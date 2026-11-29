from PySide6.QtCore import QPoint, QSettings, Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QComboBox, QPushButton

from plugins.synth import synth_gui
from plugins.synth.synth_plugin import NovaSynthPlugin
from plugins.synth.synth_skin import SKINS, SynthKnob
from ui.plugin_dialogs import NativePluginDialog


def test_synth_appearance_switch_preserves_controls_and_is_persisted(qapp, tmp_path, monkeypatch):
    def settings():
        return QSettings(str(tmp_path / "appearance.ini"), QSettings.IniFormat)

    monkeypatch.setattr(synth_gui, "skin_settings", settings)
    synth = NovaSynthPlugin()
    dialog = NativePluginDialog(synth)
    editor = dialog.editor
    editor._prewarm_timer.stop()
    dialog.show()
    editor.pages.setCurrentWidget(editor.fx_panel)
    qapp.processEvents()

    assert editor.appearance_button.parent() is dialog.preset_bar
    assert editor._skin_id == "walnut"
    assert not editor.faceplate._screw.isNull()
    walnut_faceplate = editor.faceplate._cabinet.toImage()
    state = synth.get_state()
    cache_generation = editor._cache_generation
    scope = editor.scope
    keys = editor.audition_keys
    effect_mix = editor.fx_panel.sliders["chorus", "mix"][0]
    assert isinstance(effect_mix, SynthKnob)

    editor.appearance_button.click()
    assert editor._skin_id == "aluminum"
    assert keys.skin is SKINS["aluminum"]
    assert editor.faceplate._cabinet.toImage() != walnut_faceplate
    assert scope is editor.scope and scope.isVisible()
    assert keys is editor.audition_keys and keys.isVisible()
    assert editor.pages.currentWidget() is editor.fx_panel
    assert synth.get_state() == state
    assert editor._cache_generation == cache_generation

    dialog.resize(980, 660)
    editor.pages.setCurrentIndex(0)
    qapp.processEvents()
    for graph in (editor.scope, editor.filter_view, editor.adsr_view):
        assert graph.parentWidget().rect().contains(graph.geometry())
    editor.slider_octave.setValue(2)
    assert editor.combo_oct.currentData() == synth.layers[0].octave == 2
    editor.combo_oct.setCurrentIndex(editor.combo_oct.findData(-3))
    assert editor.slider_octave.value() == synth.layers[0].octave == -3
    editor.pages.setCurrentWidget(editor.fx_panel)

    old_mix = effect_mix.value()
    center = effect_mix.rect().center()
    QTest.mousePress(effect_mix, Qt.LeftButton, pos=center)
    QTest.mouseMove(effect_mix, center - QPoint(0, 12))
    QTest.mouseRelease(effect_mix, Qt.LeftButton, pos=center - QPoint(0, 12))
    assert effect_mix.value() > old_mix
    assert synth.chorus["mix"] == effect_mix.value() / 100
    notes = []
    keys.on_note_trigger = notes.append
    QTest.mouseClick(keys, Qt.LeftButton, pos=QPoint(2, keys.height() - 3))
    _, blacks = keys._key_rects()
    QTest.mouseClick(keys, Qt.LeftButton, pos=blacks[0][1].center().toPoint())
    assert notes == [48, 49]
    dialog.close()

    reopened = NativePluginDialog(synth)
    reopened.editor._prewarm_timer.stop()
    assert reopened.editor._skin_id == "aluminum"
    reopened.editor.appearance_button.click()
    assert reopened.editor._skin_id == "walnut"
    assert not reopened.editor.faceplate._cabinet.isNull()
    reopened.close()


def test_synth_buttons_and_hardware_have_raster_assets_in_both_skins(qapp, tmp_path, monkeypatch):
    monkeypatch.setattr(synth_gui, "skin_settings", lambda: QSettings(str(tmp_path / "appearance.ini"), QSettings.IniFormat))
    dialog = NativePluginDialog(NovaSynthPlugin())
    editor = dialog.editor
    editor._prewarm_timer.stop()
    try:
        buttons = dialog.findChildren(QPushButton)
        roles = {button.property("synthArt") for button in buttons}
        assert None not in roles
        assert {"add", "duplicate", "theme", "mute", "solo", "delete", "fx-bypass",
                "preset-save", "preset-import", "preset-export"} <= roles
        glyphs = {button.property("synthGlyph") for button in buttons if button.property("synthGlyph")}
        combo_art = {combo.property("synthArt") or "dropdown" for combo in dialog.findChildren(QComboBox)}
        assets = roles | combo_art | {f"glyph-{glyph}" for glyph in glyphs} | {
            "tab-idle", "tab-selected", "action", "action-down", "preset-save-down", "switch-active", "fx-active",
            "glyph-check", "knob-base", "knob-cap", "key-white", "key-black", "screw", "bezel", "vent", "readout",
            "plate-grain", "panel-rim",
        }
        for skin in SKINS.values():
            for name in assets | {skin.cabinet}:
                assert not skin.pixmap(name).isNull(), skin.asset(name)
            assert skin.asset("tab-idle").read_bytes() != skin.asset("tab-selected").read_bytes()
            assert all(not button.icon().isNull() for button in buttons if button.property("synthGlyph"))
            editor.appearance_button.click()
    finally:
        dialog.close()
