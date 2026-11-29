"""Controls for the NovaSynth post-voice effects, in signal order."""

from PySide6.QtCore import QSignalBlocker, Qt
from PySide6.QtWidgets import (
    QCheckBox, QComboBox, QFrame, QHBoxLayout, QLabel, QPushButton, QVBoxLayout, QWidget,
)

from plugins.synth.synth_fx import DELAY_DIVISIONS
from plugins.synth.synth_skin import SynthKnob


class SynthEffectsPanel(QWidget):
    def __init__(self, plugin, on_change, parent=None):
        super().__init__(parent)
        self.plugin = plugin
        self.on_change = on_change
        self.switches = {}
        self.sliders = {}

        panel = QVBoxLayout(self)
        panel.setContentsMargins(0, 4, 0, 0)
        panel.setSpacing(12)
        self.cards = QHBoxLayout()
        self.cards.setSpacing(9)
        panel.addLayout(self.cards)
        panel.addStretch(1)

        saturation = self._card("Saturation", "saturation", "Ajoute des harmoniques et arrondit les crêtes.")
        self._slider(saturation, "saturation", "drive", "Gain d’entrée", 0, 24, " dB")
        self._slider(saturation, "saturation", "mix", "Dosage", 0, 100, " %", scale=100)

        chorus = self._card("Chorus", "chorus", "Épaissit le timbre avec deux retards modulés en stéréo.")
        self._slider(chorus, "chorus", "rate_hz", "Vitesse", 5, 500, " Hz", scale=100, decimals=2)
        self._slider(chorus, "chorus", "depth", "Profondeur", 0, 100, " %", scale=100)
        self._slider(chorus, "chorus", "mix", "Dosage", 0, 100, " %", scale=100)

        eq = self._card("Égaliseur", "eq", "Ajuste le timbre avant le délai et la réverbération.")
        self._slider(eq, "eq", "low_db", "Graves · 180 Hz", -120, 120, " dB", scale=10, decimals=1)
        self._slider(eq, "eq", "mid_db", "Médiums · 1 kHz", -120, 120, " dB", scale=10, decimals=1)
        self._slider(eq, "eq", "high_db", "Aigus · 4,2 kHz", -120, 120, " dB", scale=10, decimals=1)

        delay = self._card("Délai", "delay", "Crée des répétitions libres ou calées sur le tempo du projet.")
        self.delay_division = QComboBox()
        self.delay_division.setAccessibleName("Synchronisation du délai")
        self.delay_division.setToolTip("Durée en millisecondes ou division du tempo. Le délai est limité à deux secondes.")
        for value, label in zip(DELAY_DIVISIONS, ("Temps libre", "1/2", "1/4", "1/8 pointée", "1/8", "1/8 triolet", "1/16")):
            self.delay_division.addItem(label, value)
        self.delay_division.currentIndexChanged.connect(
            lambda: self._set("delay", "division", self.delay_division.currentData())
        )
        delay.addWidget(self.delay_division)
        self._slider(delay, "delay", "time_sec", "Temps", 10, 2000, " ms", scale=1000)
        self._slider(delay, "delay", "feedback", "Rétroaction", 0, 95, " %", scale=100)
        self._slider(delay, "delay", "mix", "Dosage", 0, 100, " %", scale=100)
        self.ping_pong = QCheckBox("Ping-pong")
        self.ping_pong.setToolTip("Fait alterner la rétroaction entre la gauche et la droite.")
        self.ping_pong.toggled.connect(lambda checked: self._set("delay", "ping_pong", checked))
        delay.addWidget(self.ping_pong)

        reverb = self._card("Réverbération", "reverb", "Ajoute les réflexions et la queue d’un espace acoustique.")
        self._slider(reverb, "reverb", "room_size", "Taille", 0, 100, " %", scale=100)
        self._slider(reverb, "reverb", "damping", "Amortissement", 0, 100, " %", scale=100)
        self._slider(reverb, "reverb", "width", "Largeur stéréo", 0, 100, " %", scale=100)
        self._slider(reverb, "reverb", "mix", "Dosage", 0, 100, " %", scale=100)

        for i in range(self.cards.count()):
            self.cards.itemAt(i).widget().layout().addStretch(1)

    def _card(self, title, effect, tooltip):
        card = QFrame()
        card.setObjectName("synth_fx_card")
        layout = QVBoxLayout(card)
        layout.setContentsMargins(10, 10, 10, 12)
        layout.setSpacing(7)
        header = QHBoxLayout()
        header.setSpacing(5)
        label = QLabel(title)
        label.setObjectName("fx_title")
        label.setToolTip(tooltip)
        header.addWidget(label, 1)
        switch = QPushButton()
        switch.setProperty("synthArt", "fx-bypass")
        switch.setMinimumWidth(50)
        switch.setCheckable(True)
        switch.setAccessibleName(f"Activer {title.lower()}")
        switch.setToolTip(tooltip)
        switch.toggled.connect(lambda checked: self._set(effect, "enabled", checked))
        header.addWidget(switch)
        layout.addLayout(header)
        self.switches[effect] = switch
        self.cards.addWidget(card, 1)
        return layout

    def _slider(self, parent, effect, key, label, minimum, maximum, suffix, scale=1, decimals=0):
        row = QHBoxLayout()
        row.setSpacing(2)
        column = QVBoxLayout()
        column.setSpacing(1)
        column.addWidget(QLabel(label))
        value = QLabel()
        value.setObjectName("fx_value")
        column.addWidget(value)
        row.addLayout(column, 1)
        slider = SynthKnob(label, 40)
        slider.setRange(minimum, maximum)
        slider.setSingleStep(max(1, scale // 100))
        slider.setPageStep(max(1, (maximum - minimum) // 10))
        slider.valueChanged.connect(lambda position: self._set(effect, key, position / scale))
        row.addWidget(slider)
        parent.addLayout(row)
        display_scale = scale if suffix in (" Hz", " dB") else 1
        self.sliders[effect, key] = slider, value, scale, display_scale, decimals, suffix

    def _set(self, effect, key, value):
        updates = {f"saturation_{key}": value} if effect == "saturation" else {effect: {key: value}}
        self.plugin.configure_effects(updates)
        self.sync()
        self.on_change()

    def sync(self):
        state = self.plugin.get_effects_state()
        saturation = {key: state[f"saturation_{key}"] for key in ("enabled", "drive", "mix")}
        effects = {"saturation": saturation, **state}
        for effect, switch in self.switches.items():
            checked = effects[effect]["enabled"]
            with QSignalBlocker(switch):
                switch.setChecked(checked)
                switch.setText("Actif" if checked else "Arrêt")
        division = state["delay"]["division"]
        with QSignalBlocker(self.delay_division), QSignalBlocker(self.ping_pong):
            self.delay_division.setCurrentIndex(self.delay_division.findData(division))
            self.ping_pong.setChecked(state["delay"]["ping_pong"])

        for (effect, key), (slider, label, scale, display_scale, decimals, suffix) in self.sliders.items():
            current = effects[effect][key]
            with QSignalBlocker(slider):
                slider.setValue(round(current * scale))
            label.setText(f"{current * scale / display_scale:.{decimals}f}{suffix}")
        self.sliders["delay", "time_sec"][0].setEnabled(division == "free")
