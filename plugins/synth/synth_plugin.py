"""
plugins/synth/synth_plugin.py - Modèle et architecture du plugin d'instrument virtuel NovaSynth.

Caractéristiques :
- Synthétiseur 100% électronique polyphonique pur (synthèse DSP sans samples obligatoires).
- Empilement illimité de couches sonores (Sound Layers) : jusqu'à N couches simultanées par note.
- Matrice de routage multi-sorties : 10 sorties stéréo indépendantes (Bus 0 à Bus 9 / Out 1 à Out 10).
- Multi-modulations : Oscillateurs PolyBLEP, FM 2-op, SuperSaw JP-8000, SVF analogique, Double ADSR, LFO flexible.
- Effets de sortie : saturation, chorus, égaliseur, délai ping-pong et réverbération.
- Contrôlable à 100% par le protocole MCP et entièrement sérialisable dans les sessions .ndaw.
"""
import ctypes
import uuid
import copy
import threading
from math import isfinite
from typing import Dict, Any, Optional, List, Tuple
import numpy as np

from core import dsp_native
from plugins.base import BasePlugin
from plugins.registry import register_plugin
from plugins.synth.synth_dsp import (
    _OSC_WAVE_MAP,
    _SVF_TYPE_MAP,
    pitch_to_freq,
    generate_oscillator,
    compute_adsr_envelope,
    ChamberlinSVF,
    StereoPingPongDelay,
    StereoStudioReverb
)
from plugins.synth.synth_fx import (
    CHORUS_DEFAULTS, DELAY_DIVISIONS, EQ_DEFAULTS, SynthRenderContext, spatial_tail_seconds,
)


def _bounded(value, fallback, minimum, maximum):
    try:
        value = float(value)
    except (TypeError, ValueError):
        return fallback
    return min(maximum, max(minimum, value)) if isfinite(value) else fallback

_LFO_WAVE_MAP = {
    "sine": 0,
    "triangle": 1,
    "saw": 2,
    "square": 3,
}

_LFO_TARGET_MAP = {
    "cutoff": 0,
    "pitch": 1,
    "amp": 2,
}


def _lfo_signal(waveform, phase):
    if waveform == "sine":
        return np.sin(2.0 * np.pi * phase)
    if waveform == "triangle":
        return 2.0 * np.abs(2.0 * (phase - np.floor(phase + 0.5))) - 1.0
    if waveform == "saw":
        return 2.0 * phase - 1.0
    if waveform == "square":
        return np.where(phase < 0.5, 1.0, -1.0)
    return np.random.uniform(-1.0, 1.0, len(phase))


class SynthLayer:
    """Représente une couche sonore individuelle (Oscillateur + Filtre + ADSR + LFO + Bus)"""
    def __init__(
        self,
        layer_id: Optional[str] = None,
        name: str = "Layer 1",
        waveform: str = "saw",
        octave: int = 0,
        semitone: int = 0,
        fine_tune: float = 0.0,
        volume: float = 0.8,
        pan: float = 0.0,
        output_bus: int = 0,
        color: str = "#00f0ff"
    ):
        self.layer_id = layer_id or str(uuid.uuid4())[:8]
        self.name = name
        self.enabled = True
        self.muted = False
        self.soloed = False
        self.color = color

        # Oscillateur
        self.waveform = waveform  # "sine", "saw", "square", "triangle", "noise", "fm", "supersaw"
        self.octave = int(octave)           # -3 à +3
        self.semitone = int(semitone)       # -12 à +12
        self.fine_tune = float(fine_tune)   # -100 à +100 cents
        self.volume = float(volume)         # 0.0 à 1.5
        self.pan = float(pan)               # -1.0 (G) à +1.0 (D)
        self.output_bus = max(0, min(9, int(output_bus)))  # 0 à 9 (10 sorties stéréo)

        # Paramètres étendus d'oscillateur
        self.unison_voices = 7
        self.unison_detune = 0.25
        self.unison_spread = 0.50
        self.pulse_width = 0.50
        self.fm_ratio = 2.0
        self.fm_depth = 1.0

        # Enveloppe d'amplitude (Amp ADSR)
        self.attack = 0.010    # sec
        self.decay = 0.250     # sec
        self.sustain = 0.70    # 0.0 à 1.0
        self.release = 0.350   # sec

        # Filtre multimode
        self.filter_type = "lowpass"  # "lowpass", "highpass", "bandpass", "notch"
        self.cutoff = 3500.0          # Hz (20 à 20000)
        self.resonance = 1.2          # 0.2 à 10.0
        self.drive = 0.0              # 0.0 à 3.0
        self.key_tracking = 0.0       # 0.0 à 1.0

        # Enveloppe de filtre (Filter ADSR)
        self.filter_env_amount = 0.0  # -1.0 à 1.0
        self.filter_attack = 0.015
        self.filter_decay = 0.300
        self.filter_sustain = 0.20
        self.filter_release = 0.400

        # LFO
        self.lfo_enabled = False
        self.lfo_waveform = "sine"
        self.lfo_rate = 2.0           # Hz
        self.lfo_depth = 0.0          # 0.0 à 1.0
        self.lfo_target = "cutoff"    # "pitch", "cutoff", "pan", "amp", "pwm"

    def to_dict(self) -> Dict[str, Any]:
        return {
            "layer_id": self.layer_id,
            "name": self.name,
            "enabled": self.enabled,
            "muted": self.muted,
            "soloed": self.soloed,
            "color": self.color,
            "waveform": self.waveform,
            "octave": self.octave,
            "semitone": self.semitone,
            "fine_tune": self.fine_tune,
            "volume": self.volume,
            "pan": self.pan,
            "output_bus": self.output_bus,
            "unison_voices": self.unison_voices,
            "unison_detune": self.unison_detune,
            "unison_spread": self.unison_spread,
            "pulse_width": self.pulse_width,
            "fm_ratio": self.fm_ratio,
            "fm_depth": self.fm_depth,
            "attack": self.attack,
            "decay": self.decay,
            "sustain": self.sustain,
            "release": self.release,
            "filter_type": self.filter_type,
            "cutoff": self.cutoff,
            "resonance": self.resonance,
            "drive": self.drive,
            "key_tracking": self.key_tracking,
            "filter_env_amount": self.filter_env_amount,
            "filter_attack": self.filter_attack,
            "filter_decay": self.filter_decay,
            "filter_sustain": self.filter_sustain,
            "filter_release": self.filter_release,
            "lfo_enabled": self.lfo_enabled,
            "lfo_waveform": self.lfo_waveform,
            "lfo_rate": self.lfo_rate,
            "lfo_depth": self.lfo_depth,
            "lfo_target": self.lfo_target,
        }

    def from_dict(self, d: Dict[str, Any]):
        self.layer_id = d.get("layer_id", self.layer_id)
        self.name = d.get("name", self.name)
        self.enabled = bool(d.get("enabled", self.enabled))
        self.muted = bool(d.get("muted", self.muted))
        self.soloed = bool(d.get("soloed", self.soloed))
        self.color = d.get("color", self.color)
        self.waveform = d.get("waveform", self.waveform)
        self.octave = int(d.get("octave", self.octave))
        self.semitone = int(d.get("semitone", self.semitone))
        self.fine_tune = float(d.get("fine_tune", self.fine_tune))
        self.volume = float(d.get("volume", self.volume))
        self.pan = float(d.get("pan", self.pan))
        self.output_bus = max(0, min(9, int(d.get("output_bus", self.output_bus))))
        self.unison_voices = int(d.get("unison_voices", self.unison_voices))
        self.unison_detune = float(d.get("unison_detune", self.unison_detune))
        self.unison_spread = float(d.get("unison_spread", self.unison_spread))
        self.pulse_width = float(d.get("pulse_width", self.pulse_width))
        self.fm_ratio = float(d.get("fm_ratio", self.fm_ratio))
        self.fm_depth = float(d.get("fm_depth", self.fm_depth))
        self.attack = float(d.get("attack", self.attack))
        self.decay = float(d.get("decay", self.decay))
        self.sustain = float(d.get("sustain", self.sustain))
        self.release = float(d.get("release", self.release))
        self.filter_type = d.get("filter_type", self.filter_type)
        self.cutoff = float(d.get("cutoff", self.cutoff))
        self.resonance = float(d.get("resonance", self.resonance))
        self.drive = float(d.get("drive", self.drive))
        self.key_tracking = float(d.get("key_tracking", self.key_tracking))
        self.filter_env_amount = float(d.get("filter_env_amount", self.filter_env_amount))
        self.filter_attack = float(d.get("filter_attack", self.filter_attack))
        self.filter_decay = float(d.get("filter_decay", self.filter_decay))
        self.filter_sustain = float(d.get("filter_sustain", self.filter_sustain))
        self.filter_release = float(d.get("filter_release", self.filter_release))
        self.lfo_enabled = bool(d.get("lfo_enabled", self.lfo_enabled))
        self.lfo_waveform = d.get("lfo_waveform", self.lfo_waveform)
        self.lfo_rate = float(d.get("lfo_rate", self.lfo_rate))
        self.lfo_depth = float(d.get("lfo_depth", self.lfo_depth))
        self.lfo_target = d.get("lfo_target", self.lfo_target)


@register_plugin(
    plugin_type_id="novadaw.synth",
    name="NovaSynth",
    category="instrument",
    icon="⚡",
    description="Synthétiseur polyphonique modulaire électronique multi-couches avec 10 sorties stéréo assignables.",
    is_default=True
)
class NovaSynthPlugin(BasePlugin):
    """
    Instrument Virtuel de Synthèse Électronique Avancée pour NovaDAW.
    Prend en charge le stacking de couches sonores, 10 sorties stéréo indépendantes,
    synthèse FM / SuperSaw / PolyBLEP, et contrôle MCP temps réel.
    """
    NUM_OUTPUT_BUSES = 10

    def __init__(self, instance_id: Optional[str] = None):
        super().__init__(
            plugin_type_id="novadaw.synth",
            name="NovaSynth",
            category="instrument",
            icon="⚡",
            instance_id=instance_id
        )
        self.is_instrument = True
        self.preset_name = "Cyberpunk Acid Lead"
        self.master_volume = 1.0
        self.glide_time = 0.0

        # Effets d'espace intégrés
        self.delay = StereoPingPongDelay()
        self.delay_division = "free"
        self.reverb = StereoStudioReverb()
        self.saturation_enabled = False
        self.saturation_drive = 6.0
        self.saturation_mix = 1.0
        self.chorus = CHORUS_DEFAULTS.copy()
        self.eq = EQ_DEFAULTS.copy()

        # Verrou de synchronisation DSP pour isoler le thread audio des modifications graphiques
        self._dsp_lock = threading.RLock()

        # Filtre interne de secours pour traitement audio entrant
        self._input_svf = ChamberlinSVF()
        self._voice_svfs: Dict = {}
        self._render_contexts: Dict[Tuple[Optional[int], Optional[str]], SynthRenderContext] = {}
        self._input_fx_context: Optional[SynthRenderContext] = None

        # Callback pour l'oscilloscope ou analyseur temps réel
        self.live_audio_callback: Optional[Any] = None

        # Liste des couches sonores empilées (Sound Layers)
        self.layers: List[SynthLayer] = []
        self._init_default_layers()

    def _init_default_layers(self):
        """Initialise la configuration de base avec deux couches empilées complémentaires"""
        self.layers = [
            SynthLayer(
                layer_id="layer_lead",
                name="Main Lead (Saw)",
                waveform="saw",
                octave=0,
                semitone=0,
                fine_tune=0.0,
                volume=0.85,
                pan=-0.15,
                output_bus=0,
                color="#00f0ff"
            ),
            SynthLayer(
                layer_id="layer_sub",
                name="Sub Body (Square)",
                waveform="square",
                octave=-1,
                semitone=0,
                fine_tune=0.0,
                volume=0.65,
                pan=0.15,
                output_bus=0,
                color="#ff007f"
            )
        ]
        # Réglages Acid Lead par défaut
        self.layers[0].cutoff = 2800.0
        self.layers[0].resonance = 2.5
        self.layers[0].drive = 0.4
        self.layers[0].filter_env_amount = 0.60
        self.layers[0].filter_decay = 0.25

        self.layers[1].cutoff = 1200.0
        self.layers[1].resonance = 1.2
        self.layers[1].pulse_width = 0.50

        self.delay.enabled = True
        self.delay.time_sec = 0.25
        self.delay.feedback = 0.35
        self.delay.mix = 0.20

        self.reverb.enabled = True
        self.reverb.room_size = 0.40
        self.reverb.mix = 0.15

    # -------------------------------------------------------------------------
    # Gestion des Couches Sonores (Sound Stacking)
    # -------------------------------------------------------------------------
    def add_layer(
        self,
        name: str = "New Layer",
        waveform: str = "saw",
        octave: int = 0,
        volume: float = 0.8,
        output_bus: int = 0
    ) -> SynthLayer:
        """Ajoute une nouvelle couche sonore à empiler sur le synthétiseur"""
        colors = ["#00f0ff", "#ff007f", "#ffaa00", "#00ff88", "#a855f7", "#38bdf8", "#ec4899", "#f97316"]
        c_idx = len(self.layers) % len(colors)
        layer = SynthLayer(
            name=name,
            waveform=waveform,
            octave=octave,
            volume=volume,
            output_bus=output_bus,
            color=colors[c_idx]
        )
        self.layers.append(layer)
        return layer

    def remove_layer(self, index_or_id: Any) -> bool:
        """Supprime une couche sonore par index ou par ID (au moins une couche doit subsister)"""
        if len(self.layers) <= 1:
            return False

        if isinstance(index_or_id, int):
            if 0 <= index_or_id < len(self.layers):
                self.layers.pop(index_or_id)
                return True
        else:
            for i, l in enumerate(self.layers):
                if l.layer_id == str(index_or_id) or l.name.lower() == str(index_or_id).lower():
                    self.layers.pop(i)
                    return True
        return False

    def duplicate_layer(self, index_or_id: Any) -> Optional[SynthLayer]:
        """Duplique une couche sonore pour enrichir instantanément le son empilé"""
        target = self.get_layer(index_or_id)
        if not target:
            return None
        new_l = copy.deepcopy(target)
        new_l.layer_id = str(uuid.uuid4())[:8]
        new_l.name = f"{target.name} (Copy)"
        # Léger detune par défaut pour grossir le son
        new_l.fine_tune += 7.0
        self.layers.append(new_l)
        return new_l

    def get_layer(self, index_or_id: Any) -> Optional[SynthLayer]:
        """Recherche une couche sonore par index ou identifiant"""
        if isinstance(index_or_id, int):
            if 0 <= index_or_id < len(self.layers):
                return self.layers[index_or_id]
            return None
        s = str(index_or_id).lower().strip()
        for l in self.layers:
            if l.layer_id.lower() == s or l.name.lower() == s:
                return l
        return None

    # -------------------------------------------------------------------------
    # Presets Sonores d'Usine
    # -------------------------------------------------------------------------
    def get_factory_presets(self) -> Dict[str, Dict[str, Any]]:
        """Banque de presets de synthèse riche et variée"""
        return {
            "Cyberpunk Acid Lead": {
                "master_volume": 1.0,
                "glide_time": 0.04,
                "delay": {"enabled": True, "time_sec": 0.25, "feedback": 0.35, "mix": 0.22},
                "reverb": {"enabled": True, "room_size": 0.45, "mix": 0.18},
                "layers": [
                    {
                        "name": "Acid Saw", "waveform": "saw", "octave": 0, "volume": 0.85, "pan": -0.1, "output_bus": 0,
                        "cutoff": 2600.0, "resonance": 3.2, "drive": 0.8, "filter_env_amount": 0.65, "filter_decay": 0.22,
                        "attack": 0.005, "decay": 0.3, "sustain": 0.6, "release": 0.25
                    },
                    {
                        "name": "Sub Punch", "waveform": "square", "octave": -1, "volume": 0.70, "pan": 0.1, "output_bus": 0,
                        "cutoff": 1200.0, "resonance": 1.0, "pulse_width": 0.45,
                        "attack": 0.005, "decay": 0.2, "sustain": 0.7, "release": 0.25
                    }
                ]
            },
            "Neon Horizon SuperSaw": {
                "master_volume": 0.95,
                "glide_time": 0.0,
                "delay": {"enabled": True, "time_sec": 0.375, "feedback": 0.40, "mix": 0.25},
                "reverb": {"enabled": True, "room_size": 0.70, "mix": 0.30},
                "layers": [
                    {
                        "name": "SuperSaw 7-Voices", "waveform": "supersaw", "octave": 0, "volume": 0.80, "pan": 0.0, "output_bus": 0,
                        "unison_detune": 0.28, "unison_spread": 0.75, "cutoff": 6500.0, "resonance": 0.8,
                        "attack": 0.040, "decay": 0.5, "sustain": 0.8, "release": 0.6
                    },
                    {
                        "name": "Warm Octave Down", "waveform": "saw", "octave": -1, "volume": 0.55, "pan": 0.0, "output_bus": 0,
                        "cutoff": 3200.0, "resonance": 1.0,
                        "attack": 0.020, "decay": 0.4, "sustain": 0.75, "release": 0.5
                    },
                    {
                        "name": "Air Noise Shimmer", "waveform": "noise", "octave": 1, "volume": 0.03, "pan": 0.0, "output_bus": 1,
                        "cutoff": 4500.0, "resonance": 0.8, "filter_type": "highpass",
                        "attack": 0.100, "decay": 0.4, "sustain": 0.2, "release": 0.8
                    }
                ]
            },
            "Deep Sub & Punch Bass": {
                "master_volume": 1.05,
                "glide_time": 0.02,
                "delay": {"enabled": False, "mix": 0.0},
                "reverb": {"enabled": False, "mix": 0.0},
                "layers": [
                    {
                        "name": "Pure Sine Sub", "waveform": "sine", "octave": -2, "volume": 1.0, "pan": 0.0, "output_bus": 1,
                        "cutoff": 350.0, "resonance": 0.5,
                        "attack": 0.005, "decay": 0.2, "sustain": 0.9, "release": 0.2
                    },
                    {
                        "name": "Grit Transient", "waveform": "fm", "octave": -1, "volume": 0.75, "pan": 0.0, "output_bus": 0,
                        "fm_ratio": 3.0, "fm_depth": 2.5, "cutoff": 1800.0, "resonance": 1.8, "drive": 0.6,
                        "attack": 0.002, "decay": 0.15, "sustain": 0.3, "release": 0.15
                    }
                ]
            },
            "Ethereal Dream Pad": {
                "master_volume": 0.90,
                "glide_time": 0.08,
                "delay": {"enabled": True, "time_sec": 0.50, "feedback": 0.50, "mix": 0.35},
                "reverb": {"enabled": True, "room_size": 0.85, "mix": 0.45},
                "layers": [
                    {
                        "name": "Soft Tri Pad", "waveform": "triangle", "octave": 0, "volume": 0.75, "pan": -0.25, "output_bus": 0,
                        "cutoff": 2200.0, "resonance": 0.8,
                        "attack": 0.45, "decay": 0.8, "sustain": 0.85, "release": 1.2,
                        "lfo_enabled": True, "lfo_rate": 0.6, "lfo_depth": 0.35, "lfo_target": "cutoff"
                    },
                    {
                        "name": "Shimmer Saw Pad", "waveform": "saw", "octave": 1, "fine_tune": 8.0, "volume": 0.55, "pan": 0.25, "output_bus": 0,
                        "cutoff": 3200.0, "resonance": 1.0,
                        "attack": 0.60, "decay": 0.9, "sustain": 0.80, "release": 1.5,
                        "lfo_enabled": True, "lfo_rate": 0.8, "lfo_depth": 0.20, "lfo_target": "pan"
                    }
                ]
            },
            "80s Synthwave Pluck": {
                "master_volume": 1.0,
                "glide_time": 0.0,
                "delay": {"enabled": True, "time_sec": 0.25, "feedback": 0.30, "mix": 0.25},
                "reverb": {"enabled": True, "room_size": 0.50, "mix": 0.20},
                "layers": [
                    {
                        "name": "Pluck Saw", "waveform": "saw", "octave": 0, "volume": 0.85, "pan": -0.1, "output_bus": 0,
                        "cutoff": 4500.0, "resonance": 2.0, "filter_env_amount": 0.70, "filter_decay": 0.18,
                        "attack": 0.002, "decay": 0.22, "sustain": 0.15, "release": 0.25
                    },
                    {
                        "name": "Pluck Square Detune", "waveform": "square", "octave": 0, "fine_tune": -10.0, "volume": 0.65, "pan": 0.1, "output_bus": 0,
                        "pulse_width": 0.35, "cutoff": 3800.0, "resonance": 1.5, "filter_env_amount": 0.50, "filter_decay": 0.16,
                        "attack": 0.002, "decay": 0.20, "sustain": 0.10, "release": 0.20
                    }
                ]
            },
            "Sci-Fi FM Resonator": {
                "master_volume": 0.90,
                "glide_time": 0.05,
                "delay": {"enabled": True, "time_sec": 0.33, "feedback": 0.45, "mix": 0.30},
                "reverb": {"enabled": True, "room_size": 0.65, "mix": 0.25},
                "layers": [
                    {
                        "name": "FM Carrier/Mod", "waveform": "fm", "octave": 0, "volume": 0.85, "pan": 0.0, "output_bus": 0,
                        "fm_ratio": 3.5, "fm_depth": 3.0, "cutoff": 5000.0, "resonance": 2.5, "filter_type": "bandpass",
                        "attack": 0.02, "decay": 0.4, "sustain": 0.5, "release": 0.4,
                        "lfo_enabled": True, "lfo_rate": 4.5, "lfo_depth": 0.40, "lfo_target": "cutoff"
                    }
                ]
            },
            # -------------------------------------------------------------
            # Harpes & Cordes Pincées (Plucks & Acoustic-like)
            # -------------------------------------------------------------
            "Celestial Concert Harp": {
                "master_volume": 1.0,
                "glide_time": 0.0,
                "delay": {"enabled": True, "time_sec": 0.375, "feedback": 0.35, "mix": 0.20},
                "reverb": {"enabled": True, "room_size": 0.78, "mix": 0.32},
                "layers": [
                    {
                        "name": "Harp String Pluck", "waveform": "triangle", "octave": 0, "volume": 0.85, "pan": -0.15, "output_bus": 0,
                        "cutoff": 4800.0, "resonance": 1.2, "filter_env_amount": 0.45, "filter_decay": 0.25,
                        "attack": 0.002, "decay": 0.95, "sustain": 0.05, "release": 0.80
                    },
                    {
                        "name": "Harp Crystal Overtone", "waveform": "sine", "octave": 1, "fine_tune": 4.0, "volume": 0.55, "pan": 0.15, "output_bus": 0,
                        "cutoff": 6500.0, "resonance": 0.8,
                        "attack": 0.001, "decay": 0.70, "sustain": 0.0, "release": 0.60
                    },
                    {
                        "name": "Soundboard Warmth", "waveform": "sine", "octave": -1, "volume": 0.40, "pan": 0.0, "output_bus": 1,
                        "cutoff": 450.0, "resonance": 0.6,
                        "attack": 0.005, "decay": 0.50, "sustain": 0.0, "release": 0.50
                    }
                ]
            },
            "Celtic Fairy Harp": {
                "master_volume": 0.95,
                "glide_time": 0.0,
                "delay": {"enabled": True, "time_sec": 0.50, "feedback": 0.45, "mix": 0.28},
                "reverb": {"enabled": True, "room_size": 0.85, "mix": 0.40},
                "layers": [
                    {
                        "name": "Celtic String", "waveform": "triangle", "octave": 0, "volume": 0.80, "pan": -0.20, "output_bus": 0,
                        "cutoff": 3800.0, "resonance": 1.1, "filter_env_amount": 0.35, "filter_decay": 0.30,
                        "attack": 0.003, "decay": 0.85, "sustain": 0.02, "release": 0.75
                    },
                    {
                        "name": "Fairy Shimmer", "waveform": "saw", "octave": 1, "fine_tune": 7.0, "volume": 0.25, "pan": 0.20, "output_bus": 0,
                        "filter_type": "highpass", "cutoff": 2500.0, "resonance": 1.4,
                        "attack": 0.010, "decay": 1.10, "sustain": 0.05, "release": 1.00
                    },
                    {
                        "name": "Silk Air", "waveform": "sine", "octave": 2, "fine_tune": -5.0, "volume": 0.20, "pan": 0.0, "output_bus": 0,
                        "cutoff": 7000.0, "resonance": 0.5,
                        "attack": 0.002, "decay": 0.60, "sustain": 0.0, "release": 0.50
                    }
                ]
            },
            "Glass Celesta & Music Box": {
                "master_volume": 0.90,
                "glide_time": 0.0,
                "delay": {"enabled": True, "time_sec": 0.25, "feedback": 0.30, "mix": 0.25},
                "reverb": {"enabled": True, "room_size": 0.70, "mix": 0.35},
                "layers": [
                    {
                        "name": "Glass Chime Tine", "waveform": "fm", "octave": 1, "fm_ratio": 3.0, "fm_depth": 1.8, "volume": 0.80, "pan": 0.10, "output_bus": 0,
                        "cutoff": 6000.0, "resonance": 1.2,
                        "attack": 0.001, "decay": 0.65, "sustain": 0.0, "release": 0.50
                    },
                    {
                        "name": "Pure Sine Core", "waveform": "sine", "octave": 1, "volume": 0.75, "pan": -0.10, "output_bus": 0,
                        "cutoff": 8000.0, "resonance": 0.5,
                        "attack": 0.001, "decay": 0.80, "sustain": 0.0, "release": 0.60
                    }
                ]
            },
            "Koto & Asian Zither": {
                "master_volume": 1.0,
                "glide_time": 0.02,
                "delay": {"enabled": True, "time_sec": 0.28, "feedback": 0.25, "mix": 0.18},
                "reverb": {"enabled": True, "room_size": 0.55, "mix": 0.22},
                "layers": [
                    {
                        "name": "Koto Silk Pluck", "waveform": "square", "pulse_width": 0.22, "octave": 0, "volume": 0.85, "pan": -0.10, "output_bus": 0,
                        "cutoff": 3400.0, "resonance": 2.2, "filter_env_amount": 0.65, "filter_decay": 0.18,
                        "attack": 0.002, "decay": 0.45, "sustain": 0.0, "release": 0.35
                    },
                    {
                        "name": "Resonant Zither Body", "waveform": "fm", "octave": 0, "fm_ratio": 2.5, "fm_depth": 1.4, "volume": 0.60, "pan": 0.10, "output_bus": 0,
                        "cutoff": 2200.0, "resonance": 1.8,
                        "attack": 0.001, "decay": 0.35, "sustain": 0.0, "release": 0.25
                    }
                ]
            },
            # -------------------------------------------------------------
            # Violons & Cordes Expressives (Strings, Solo Violin & Cello)
            # -------------------------------------------------------------
            "Solo Chamber Violin": {
                "master_volume": 0.95,
                "glide_time": 0.06,
                "delay": {"enabled": True, "time_sec": 0.30, "feedback": 0.25, "mix": 0.18},
                "reverb": {"enabled": True, "room_size": 0.68, "mix": 0.30},
                "layers": [
                    {
                        "name": "Violin Bow & Body", "waveform": "saw", "octave": 0, "volume": 0.85, "pan": -0.10, "output_bus": 0,
                        "cutoff": 2400.0, "resonance": 1.4, "drive": 0.20,
                        "attack": 0.12, "decay": 0.40, "sustain": 0.85, "release": 0.45,
                        "lfo_enabled": True, "lfo_waveform": "sine", "lfo_rate": 5.2, "lfo_depth": 0.08, "lfo_target": "pitch"
                    },
                    {
                        "name": "Wood Resonance", "waveform": "square", "pulse_width": 0.42, "octave": 0, "fine_tune": 4.0, "volume": 0.45, "pan": 0.10, "output_bus": 0,
                        "cutoff": 1800.0, "resonance": 1.2,
                        "attack": 0.15, "decay": 0.35, "sustain": 0.80, "release": 0.40
                    }
                ]
            },
            "Symphonic String Ensemble": {
                "master_volume": 0.90,
                "glide_time": 0.0,
                "delay": {"enabled": True, "time_sec": 0.40, "feedback": 0.35, "mix": 0.20},
                "reverb": {"enabled": True, "room_size": 0.85, "mix": 0.38},
                "layers": [
                    {
                        "name": "Violin Section", "waveform": "supersaw", "octave": 0, "volume": 0.75, "pan": -0.15, "output_bus": 0,
                        "unison_voices": 7, "unison_detune": 0.32, "unison_spread": 0.85,
                        "cutoff": 4200.0, "resonance": 0.9,
                        "attack": 0.35, "decay": 0.60, "sustain": 0.85, "release": 0.90
                    },
                    {
                        "name": "Celli & Low Strings", "waveform": "saw", "octave": -1, "volume": 0.65, "pan": 0.15, "output_bus": 0,
                        "cutoff": 2200.0, "resonance": 1.0,
                        "attack": 0.40, "decay": 0.70, "sustain": 0.85, "release": 1.00
                    },
                    {
                        "name": "Air Bow Noise", "waveform": "noise", "octave": 0, "volume": 0.02, "pan": 0.0, "output_bus": 1,
                        "filter_type": "highpass", "cutoff": 3500.0, "resonance": 0.7,
                        "attack": 0.50, "decay": 0.50, "sustain": 0.15, "release": 0.80
                    }
                ]
            },
            "Pizzicato String Quartet": {
                "master_volume": 1.0,
                "glide_time": 0.0,
                "delay": {"enabled": True, "time_sec": 0.20, "feedback": 0.20, "mix": 0.15},
                "reverb": {"enabled": True, "room_size": 0.52, "mix": 0.25},
                "layers": [
                    {
                        "name": "Violin Pizz", "waveform": "saw", "octave": 0, "volume": 0.85, "pan": -0.20, "output_bus": 0,
                        "cutoff": 4200.0, "resonance": 2.0, "filter_env_amount": 0.75, "filter_decay": 0.12,
                        "attack": 0.002, "decay": 0.16, "sustain": 0.0, "release": 0.20
                    },
                    {
                        "name": "Viola & Cello Pizz", "waveform": "triangle", "octave": -1, "volume": 0.70, "pan": 0.20, "output_bus": 0,
                        "cutoff": 2600.0, "resonance": 1.4, "filter_env_amount": 0.55, "filter_decay": 0.14,
                        "attack": 0.002, "decay": 0.22, "sustain": 0.0, "release": 0.22
                    }
                ]
            },
            "Cinematic Dark Cello": {
                "master_volume": 0.95,
                "glide_time": 0.07,
                "delay": {"enabled": True, "time_sec": 0.35, "feedback": 0.30, "mix": 0.20},
                "reverb": {"enabled": True, "room_size": 0.72, "mix": 0.32},
                "layers": [
                    {
                        "name": "Dark Cello Core", "waveform": "saw", "octave": -1, "volume": 0.85, "pan": -0.05, "output_bus": 0,
                        "cutoff": 1400.0, "resonance": 1.6, "drive": 0.45,
                        "attack": 0.18, "decay": 0.50, "sustain": 0.85, "release": 0.60,
                        "lfo_enabled": True, "lfo_rate": 4.8, "lfo_depth": 0.06, "lfo_target": "pitch"
                    },
                    {
                        "name": "Cello Sub Growl", "waveform": "square", "pulse_width": 0.35, "octave": -1, "fine_tune": -8.0, "volume": 0.50, "pan": 0.05, "output_bus": 0,
                        "cutoff": 900.0, "resonance": 1.1,
                        "attack": 0.22, "decay": 0.45, "sustain": 0.80, "release": 0.55
                    }
                ]
            },
            # -------------------------------------------------------------
            # Nappes & Pads Atmosphériques (Pads & Drones)
            # -------------------------------------------------------------
            "Lush Nebula Pad": {
                "master_volume": 0.90,
                "glide_time": 0.06,
                "delay": {"enabled": True, "time_sec": 0.50, "feedback": 0.55, "mix": 0.35},
                "reverb": {"enabled": True, "room_size": 0.90, "mix": 0.45},
                "layers": [
                    {
                        "name": "Cosmic Swell", "waveform": "supersaw", "octave": 0, "volume": 0.75, "pan": 0.0, "output_bus": 0,
                        "unison_voices": 7, "unison_detune": 0.40, "unison_spread": 0.90,
                        "cutoff": 2800.0, "resonance": 1.1,
                        "attack": 0.75, "decay": 1.00, "sustain": 0.90, "release": 1.80,
                        "lfo_enabled": True, "lfo_rate": 0.4, "lfo_depth": 0.35, "lfo_target": "cutoff"
                    },
                    {
                        "name": "Sub Gravity", "waveform": "triangle", "octave": -1, "volume": 0.60, "pan": 0.0, "output_bus": 0,
                        "cutoff": 1200.0, "resonance": 0.8,
                        "attack": 0.90, "decay": 1.20, "sustain": 0.85, "release": 1.60
                    }
                ]
            },
            "Vintage Juno Warm Pad": {
                "master_volume": 0.95,
                "glide_time": 0.0,
                "delay": {"enabled": True, "time_sec": 0.35, "feedback": 0.35, "mix": 0.22},
                "reverb": {"enabled": True, "room_size": 0.70, "mix": 0.28},
                "layers": [
                    {
                        "name": "Juno Saw", "waveform": "saw", "octave": 0, "volume": 0.75, "pan": -0.15, "output_bus": 0,
                        "cutoff": 2200.0, "resonance": 1.2,
                        "attack": 0.45, "decay": 0.80, "sustain": 0.80, "release": 1.10
                    },
                    {
                        "name": "Juno Sub Pulse", "waveform": "square", "pulse_width": 0.50, "octave": -1, "fine_tune": 6.0, "volume": 0.55, "pan": 0.15, "output_bus": 0,
                        "cutoff": 1600.0, "resonance": 0.9,
                        "attack": 0.40, "decay": 0.70, "sustain": 0.85, "release": 1.00
                    }
                ]
            },
            "Cryogenic Ice Glass Pad": {
                "master_volume": 0.90,
                "glide_time": 0.0,
                "delay": {"enabled": True, "time_sec": 0.42, "feedback": 0.48, "mix": 0.30},
                "reverb": {"enabled": True, "room_size": 0.88, "mix": 0.42},
                "layers": [
                    {
                        "name": "Ice Chimes", "waveform": "fm", "octave": 1, "fm_ratio": 4.0, "fm_depth": 2.2, "volume": 0.65, "pan": -0.25, "output_bus": 0,
                        "cutoff": 5500.0, "resonance": 2.0,
                        "attack": 0.60, "decay": 1.00, "sustain": 0.75, "release": 1.40,
                        "lfo_enabled": True, "lfo_rate": 0.7, "lfo_depth": 0.25, "lfo_target": "pan"
                    },
                    {
                        "name": "Glass Shimmer", "waveform": "supersaw", "octave": 1, "fine_tune": -8.0, "volume": 0.40, "pan": 0.25, "output_bus": 0,
                        "filter_type": "highpass", "cutoff": 3200.0, "resonance": 1.0,
                        "attack": 0.80, "decay": 1.20, "sustain": 0.70, "release": 1.50
                    }
                ]
            },
            "Blade Runner Vangelis Brass Pad": {
                "master_volume": 0.95,
                "glide_time": 0.05,
                "delay": {"enabled": True, "time_sec": 0.38, "feedback": 0.40, "mix": 0.25},
                "reverb": {"enabled": True, "room_size": 0.80, "mix": 0.35},
                "layers": [
                    {
                        "name": "CS-80 Upper Brass", "waveform": "saw", "octave": 0, "volume": 0.80, "pan": -0.10, "output_bus": 0,
                        "cutoff": 2600.0, "resonance": 1.5, "drive": 0.35, "filter_env_amount": 0.40, "filter_attack": 0.16,
                        "attack": 0.14, "decay": 0.60, "sustain": 0.85, "release": 0.80
                    },
                    {
                        "name": "CS-80 Lower Detune", "waveform": "saw", "octave": 0, "fine_tune": 12.0, "volume": 0.70, "pan": 0.10, "output_bus": 0,
                        "cutoff": 2400.0, "resonance": 1.2,
                        "attack": 0.15, "decay": 0.55, "sustain": 0.85, "release": 0.80
                    },
                    {
                        "name": "Sub Horn", "waveform": "saw", "octave": -1, "volume": 0.50, "pan": 0.0, "output_bus": 0,
                        "cutoff": 1400.0, "resonance": 1.0,
                        "attack": 0.18, "decay": 0.50, "sustain": 0.80, "release": 0.75
                    }
                ]
            },
            "Dark Ambient Drone Pad": {
                "master_volume": 0.90,
                "glide_time": 0.08,
                "delay": {"enabled": True, "time_sec": 0.60, "feedback": 0.60, "mix": 0.40},
                "reverb": {"enabled": True, "room_size": 0.95, "mix": 0.50},
                "layers": [
                    {
                        "name": "Drone Core", "waveform": "triangle", "octave": -1, "volume": 0.80, "pan": 0.0, "output_bus": 0,
                        "cutoff": 800.0, "resonance": 1.8, "drive": 0.50,
                        "attack": 1.00, "decay": 1.50, "sustain": 0.95, "release": 2.00
                    },
                    {
                        "name": "Ominous Modulator", "waveform": "fm", "octave": 0, "fm_ratio": 1.5, "fm_depth": 2.8, "volume": 0.50, "pan": -0.20, "output_bus": 0,
                        "cutoff": 1600.0, "resonance": 2.2,
                        "attack": 1.20, "decay": 1.80, "sustain": 0.85, "release": 2.20,
                        "lfo_enabled": True, "lfo_rate": 0.25, "lfo_depth": 0.40, "lfo_target": "cutoff"
                    },
                    {
                        "name": "Haunted Whistle", "waveform": "sine", "octave": 1, "volume": 0.20, "pan": 0.20, "output_bus": 0,
                        "cutoff": 3200.0, "resonance": 1.0,
                        "attack": 1.50, "decay": 2.00, "sustain": 0.70, "release": 2.50
                    }
                ]
            },
            # -------------------------------------------------------------
            # Leads & Solos Mélodiques (Leads, Sync, Moog & Chiptune)
            # -------------------------------------------------------------
            "Cyber Fusion Sync Lead": {
                "master_volume": 0.95,
                "glide_time": 0.035,
                "delay": {"enabled": True, "time_sec": 0.28, "feedback": 0.35, "mix": 0.25},
                "reverb": {"enabled": True, "room_size": 0.55, "mix": 0.20},
                "layers": [
                    {
                        "name": "Screaming Saw", "waveform": "saw", "octave": 0, "volume": 0.85, "pan": -0.10, "output_bus": 0,
                        "cutoff": 4800.0, "resonance": 3.0, "drive": 1.2, "filter_env_amount": 0.50, "filter_decay": 0.20,
                        "attack": 0.005, "decay": 0.30, "sustain": 0.75, "release": 0.30
                    },
                    {
                        "name": "Square Sync Sizzle", "waveform": "square", "pulse_width": 0.28, "octave": 1, "fine_tune": 10.0, "volume": 0.60, "pan": 0.10, "output_bus": 0,
                        "cutoff": 5500.0, "resonance": 1.5,
                        "attack": 0.005, "decay": 0.25, "sustain": 0.70, "release": 0.25
                    }
                ]
            },
            "Eurodance 90s Anthem Lead": {
                "master_volume": 0.95,
                "glide_time": 0.0,
                "delay": {"enabled": True, "time_sec": 0.375, "feedback": 0.42, "mix": 0.28},
                "reverb": {"enabled": True, "room_size": 0.70, "mix": 0.25},
                "layers": [
                    {
                        "name": "SuperSaw Anthem", "waveform": "supersaw", "octave": 0, "volume": 0.85, "pan": 0.0, "output_bus": 0,
                        "unison_voices": 7, "unison_detune": 0.45, "unison_spread": 0.90,
                        "cutoff": 7500.0, "resonance": 1.0,
                        "attack": 0.015, "decay": 0.45, "sustain": 0.80, "release": 0.45
                    },
                    {
                        "name": "Punch Octave Down", "waveform": "saw", "octave": -1, "volume": 0.50, "pan": 0.0, "output_bus": 0,
                        "cutoff": 4000.0, "resonance": 1.0,
                        "attack": 0.010, "decay": 0.35, "sustain": 0.75, "release": 0.35
                    }
                ]
            },
            "Vintage Minimoog Solo Lead": {
                "master_volume": 1.0,
                "glide_time": 0.045,
                "delay": {"enabled": True, "time_sec": 0.25, "feedback": 0.25, "mix": 0.18},
                "reverb": {"enabled": True, "room_size": 0.40, "mix": 0.15},
                "layers": [
                    {
                        "name": "Moog Saw 1", "waveform": "saw", "octave": 0, "volume": 0.80, "pan": -0.05, "output_bus": 0,
                        "cutoff": 2600.0, "resonance": 1.8, "drive": 0.35,
                        "attack": 0.008, "decay": 0.35, "sustain": 0.80, "release": 0.25
                    },
                    {
                        "name": "Moog Saw 2 Detune", "waveform": "saw", "octave": 0, "fine_tune": -8.0, "volume": 0.75, "pan": 0.05, "output_bus": 0,
                        "cutoff": 2600.0, "resonance": 1.8,
                        "attack": 0.008, "decay": 0.35, "sustain": 0.80, "release": 0.25
                    },
                    {
                        "name": "Square Sub", "waveform": "square", "pulse_width": 0.50, "octave": -1, "volume": 0.45, "pan": 0.0, "output_bus": 0,
                        "cutoff": 1400.0, "resonance": 1.0,
                        "attack": 0.008, "decay": 0.30, "sustain": 0.75, "release": 0.20
                    }
                ]
            },
            "Chiptune 8-Bit Hero Lead": {
                "master_volume": 0.90,
                "glide_time": 0.0,
                "delay": {"enabled": False, "mix": 0.0},
                "reverb": {"enabled": False, "mix": 0.0},
                "layers": [
                    {
                        "name": "8-Bit Pulse Lead", "waveform": "square", "pulse_width": 0.50, "octave": 0, "volume": 0.85, "pan": -0.05, "output_bus": 0,
                        "cutoff": 12000.0, "resonance": 0.5,
                        "attack": 0.001, "decay": 0.15, "sustain": 0.85, "release": 0.05
                    },
                    {
                        "name": "Pulse Octave Up", "waveform": "square", "pulse_width": 0.25, "octave": 1, "volume": 0.50, "pan": 0.05, "output_bus": 0,
                        "cutoff": 10000.0, "resonance": 0.5,
                        "attack": 0.001, "decay": 0.12, "sustain": 0.75, "release": 0.05
                    }
                ]
            },
            "Screaming FM Laser Lead": {
                "master_volume": 0.95,
                "glide_time": 0.02,
                "delay": {"enabled": True, "time_sec": 0.22, "feedback": 0.35, "mix": 0.25},
                "reverb": {"enabled": True, "room_size": 0.50, "mix": 0.20},
                "layers": [
                    {
                        "name": "Laser FM Core", "waveform": "fm", "octave": 0, "fm_ratio": 4.0, "fm_depth": 3.8, "volume": 0.85, "pan": 0.0, "output_bus": 0,
                        "cutoff": 5200.0, "resonance": 2.6, "drive": 0.80,
                        "attack": 0.003, "decay": 0.25, "sustain": 0.70, "release": 0.30
                    },
                    {
                        "name": "Saw Underbelly", "waveform": "saw", "octave": 0, "fine_tune": 6.0, "volume": 0.55, "pan": 0.0, "output_bus": 0,
                        "cutoff": 3800.0, "resonance": 1.2,
                        "attack": 0.005, "decay": 0.25, "sustain": 0.65, "release": 0.25
                    }
                ]
            },
            # -------------------------------------------------------------
            # Percussions & Impacts Électroniques (Drums & Impacts)
            # -------------------------------------------------------------
            "Sub-Drop Cyber Impact": {
                "master_volume": 1.05,
                "glide_time": 0.0,
                "delay": {"enabled": True, "time_sec": 0.18, "feedback": 0.25, "mix": 0.15},
                "reverb": {"enabled": True, "room_size": 0.75, "mix": 0.30},
                "layers": [
                    {
                        "name": "Sub Drop Boom", "waveform": "sine", "octave": -2, "volume": 1.30, "pan": 0.0, "output_bus": 0,
                        "cutoff": 280.0, "resonance": 0.8, "drive": 0.50, "filter_env_amount": -0.40,
                        "attack": 0.001, "decay": 1.10, "sustain": 0.0, "release": 1.00
                    },
                    {
                        "name": "Metal Impact Transient", "waveform": "noise", "octave": 1, "volume": 0.45, "pan": 0.0, "output_bus": 0,
                        "filter_type": "highpass", "cutoff": 3200.0, "resonance": 2.0,
                        "attack": 0.001, "decay": 0.045, "sustain": 0.0, "release": 0.045
                    },
                    {
                        "name": "FM Clang Hit", "waveform": "fm", "octave": 0, "fm_ratio": 5.5, "fm_depth": 4.0, "volume": 0.50, "pan": 0.0, "output_bus": 0,
                        "cutoff": 4500.0, "resonance": 2.2,
                        "attack": 0.001, "decay": 0.080, "sustain": 0.0, "release": 0.080
                    }
                ]
            },
            "Electro Snare & Clang Hit": {
                "master_volume": 1.0,
                "glide_time": 0.0,
                "delay": {"enabled": False, "mix": 0.0},
                "reverb": {"enabled": True, "room_size": 0.50, "mix": 0.25},
                "layers": [
                    {
                        "name": "Noise Snare Body", "waveform": "noise", "octave": 0, "volume": 0.90, "pan": 0.0, "output_bus": 0,
                        "filter_type": "bandpass", "cutoff": 4500.0, "resonance": 1.8,
                        "attack": 0.001, "decay": 0.19, "sustain": 0.0, "release": 0.18
                    },
                    {
                        "name": "Tonal Snare Snap", "waveform": "triangle", "octave": 0, "volume": 0.70, "pan": 0.0, "output_bus": 0,
                        "cutoff": 1800.0, "resonance": 2.5, "filter_env_amount": 0.80, "filter_decay": 0.04,
                        "attack": 0.001, "decay": 0.075, "sustain": 0.0, "release": 0.070
                    },
                    {
                        "name": "FM Metallic Rim", "waveform": "fm", "octave": 1, "fm_ratio": 3.75, "fm_depth": 3.2, "volume": 0.40, "pan": 0.10, "output_bus": 0,
                        "cutoff": 5000.0, "resonance": 1.5,
                        "attack": 0.001, "decay": 0.060, "sustain": 0.0, "release": 0.060
                    }
                ]
            },
            "Industrial Thunder Kick": {
                "master_volume": 1.10,
                "glide_time": 0.0,
                "delay": {"enabled": False, "mix": 0.0},
                "reverb": {"enabled": True, "room_size": 0.30, "mix": 0.12},
                "layers": [
                    {
                        "name": "Kick Sub Punch", "waveform": "sine", "octave": -2, "volume": 1.25, "pan": 0.0, "output_bus": 0,
                        "cutoff": 350.0, "resonance": 1.2, "drive": 1.80, "filter_env_amount": 0.75, "filter_decay": 0.035,
                        "attack": 0.001, "decay": 0.35, "sustain": 0.0, "release": 0.30
                    },
                    {
                        "name": "Punch Click Distortion", "waveform": "square", "pulse_width": 0.40, "octave": -1, "volume": 0.75, "pan": 0.0, "output_bus": 0,
                        "cutoff": 2800.0, "resonance": 1.5, "drive": 2.20, "filter_env_amount": 0.60, "filter_decay": 0.025,
                        "attack": 0.001, "decay": 0.055, "sustain": 0.0, "release": 0.050
                    }
                ]
            },
            "Laser Zap & Simmons Tom": {
                "master_volume": 1.0,
                "glide_time": 0.0,
                "delay": {"enabled": True, "time_sec": 0.16, "feedback": 0.30, "mix": 0.22},
                "reverb": {"enabled": True, "room_size": 0.45, "mix": 0.18},
                "layers": [
                    {
                        "name": "Swept Tom Resonance", "waveform": "triangle", "octave": -1, "volume": 0.90, "pan": -0.10, "output_bus": 0,
                        "cutoff": 2400.0, "resonance": 4.2, "drive": 0.60, "filter_env_amount": 0.90, "filter_decay": 0.14,
                        "attack": 0.001, "decay": 0.28, "sustain": 0.0, "release": 0.25
                    },
                    {
                        "name": "Stick Attack Noise", "waveform": "noise", "octave": 0, "volume": 0.35, "pan": 0.10, "output_bus": 0,
                        "filter_type": "highpass", "cutoff": 5000.0, "resonance": 1.0,
                        "attack": 0.001, "decay": 0.025, "sustain": 0.0, "release": 0.025
                    }
                ]
            },
            # -------------------------------------------------------------
            # Basses, Reeses & Acid (Basses & Low End)
            # -------------------------------------------------------------
            "Dark Reese DnB Bass": {
                "master_volume": 1.05,
                "glide_time": 0.03,
                "delay": {"enabled": False, "mix": 0.0},
                "reverb": {"enabled": False, "mix": 0.0},
                "layers": [
                    {
                        "name": "Reese Saw Left", "waveform": "saw", "octave": -1, "fine_tune": -14.0, "volume": 0.80, "pan": -0.30, "output_bus": 0,
                        "cutoff": 1400.0, "resonance": 1.5,
                        "attack": 0.02, "decay": 0.40, "sustain": 0.85, "release": 0.35,
                        "lfo_enabled": True, "lfo_rate": 1.6, "lfo_depth": 0.30, "lfo_target": "cutoff"
                    },
                    {
                        "name": "Reese Saw Right", "waveform": "saw", "octave": -1, "fine_tune": 14.0, "volume": 0.80, "pan": 0.30, "output_bus": 0,
                        "cutoff": 1400.0, "resonance": 1.5,
                        "attack": 0.02, "decay": 0.40, "sustain": 0.85, "release": 0.35,
                        "lfo_enabled": True, "lfo_rate": 1.6, "lfo_depth": 0.30, "lfo_target": "cutoff"
                    },
                    {
                        "name": "Solid Sub Bass", "waveform": "sine", "octave": -2, "volume": 1.10, "pan": 0.0, "output_bus": 1,
                        "cutoff": 250.0, "resonance": 0.5,
                        "attack": 0.01, "decay": 0.30, "sustain": 0.90, "release": 0.25
                    }
                ]
            },
            "Retro 80s Slap Bass": {
                "master_volume": 1.0,
                "glide_time": 0.0,
                "delay": {"enabled": False, "mix": 0.0},
                "reverb": {"enabled": True, "room_size": 0.35, "mix": 0.15},
                "layers": [
                    {
                        "name": "Slap Thumb", "waveform": "square", "pulse_width": 0.25, "octave": -1, "volume": 0.85, "pan": 0.0, "output_bus": 0,
                        "cutoff": 3600.0, "resonance": 2.4, "filter_env_amount": 0.70, "filter_decay": 0.12,
                        "attack": 0.003, "decay": 0.22, "sustain": 0.15, "release": 0.20
                    },
                    {
                        "name": "Pluck Snap", "waveform": "saw", "octave": 0, "volume": 0.45, "pan": 0.0, "output_bus": 0,
                        "cutoff": 4200.0, "resonance": 1.8,
                        "attack": 0.002, "decay": 0.14, "sustain": 0.05, "release": 0.15
                    }
                ]
            },
            "Acid Squiggle 303": {
                "master_volume": 1.0,
                "glide_time": 0.055,
                "delay": {"enabled": True, "time_sec": 0.25, "feedback": 0.30, "mix": 0.22},
                "reverb": {"enabled": False, "mix": 0.0},
                "layers": [
                    {
                        "name": "303 Acid Saw", "waveform": "saw", "octave": -1, "volume": 0.90, "pan": 0.0, "output_bus": 0,
                        "cutoff": 2200.0, "resonance": 4.8, "drive": 1.40, "filter_env_amount": 0.85, "filter_decay": 0.18,
                        "attack": 0.003, "decay": 0.24, "sustain": 0.25, "release": 0.20
                    }
                ]
            },
            # -------------------------------------------------------------
            # Claviers, Orgues & Cloches (Keys, Organs & Bells)
            # -------------------------------------------------------------
            "Electric Dream Rhodes": {
                "master_volume": 0.95,
                "glide_time": 0.0,
                "delay": {"enabled": True, "time_sec": 0.33, "feedback": 0.25, "mix": 0.20},
                "reverb": {"enabled": True, "room_size": 0.55, "mix": 0.25},
                "layers": [
                    {
                        "name": "Rhodes Body", "waveform": "sine", "octave": 0, "volume": 0.85, "pan": 0.0, "output_bus": 0,
                        "cutoff": 3200.0, "resonance": 0.8, "drive": 0.25,
                        "attack": 0.006, "decay": 0.85, "sustain": 0.40, "release": 0.45
                    },
                    {
                        "name": "Tine Metal Strike", "waveform": "fm", "octave": 1, "fm_ratio": 4.0, "fm_depth": 1.3, "volume": 0.60, "pan": 0.15, "output_bus": 0,
                        "cutoff": 5500.0, "resonance": 1.0,
                        "attack": 0.001, "decay": 0.28, "sustain": 0.10, "release": 0.30
                    },
                    {
                        "name": "Warm Key Low", "waveform": "triangle", "octave": -1, "volume": 0.45, "pan": -0.15, "output_bus": 0,
                        "cutoff": 1800.0, "resonance": 0.6,
                        "attack": 0.008, "decay": 0.70, "sustain": 0.35, "release": 0.40
                    }
                ]
            },
            "Cathedral Gothic Organ": {
                "master_volume": 0.90,
                "glide_time": 0.0,
                "delay": {"enabled": False, "mix": 0.0},
                "reverb": {"enabled": True, "room_size": 0.92, "mix": 0.42},
                "layers": [
                    {
                        "name": "16ft Bourdon Bass", "waveform": "square", "pulse_width": 0.48, "octave": -1, "volume": 0.70, "pan": 0.0, "output_bus": 0,
                        "cutoff": 2400.0, "resonance": 0.8,
                        "attack": 0.04, "decay": 0.40, "sustain": 0.95, "release": 0.50
                    },
                    {
                        "name": "8ft Principal", "waveform": "saw", "octave": 0, "volume": 0.75, "pan": -0.15, "output_bus": 0,
                        "cutoff": 3800.0, "resonance": 1.0,
                        "attack": 0.03, "decay": 0.40, "sustain": 0.95, "release": 0.50
                    },
                    {
                        "name": "4ft Flute", "waveform": "triangle", "octave": 1, "volume": 0.55, "pan": 0.15, "output_bus": 0,
                        "cutoff": 4500.0, "resonance": 0.6,
                        "attack": 0.03, "decay": 0.40, "sustain": 0.95, "release": 0.50
                    }
                ]
            },
            "Crystal Bell Chimes": {
                "master_volume": 0.90,
                "glide_time": 0.0,
                "delay": {"enabled": True, "time_sec": 0.375, "feedback": 0.50, "mix": 0.32},
                "reverb": {"enabled": True, "room_size": 0.85, "mix": 0.38},
                "layers": [
                    {
                        "name": "FM Crystal Bell", "waveform": "fm", "octave": 1, "fm_ratio": 2.76, "fm_depth": 2.4, "volume": 0.80, "pan": -0.15, "output_bus": 0,
                        "cutoff": 6500.0, "resonance": 1.5,
                        "attack": 0.001, "decay": 1.40, "sustain": 0.05, "release": 1.20
                    },
                    {
                        "name": "High Pure Sine", "waveform": "sine", "octave": 2, "fine_tune": 6.0, "volume": 0.60, "pan": 0.15, "output_bus": 0,
                        "cutoff": 8000.0, "resonance": 0.8,
                        "attack": 0.001, "decay": 1.10, "sustain": 0.0, "release": 1.00
                    }
                ]
            }
        }

    def apply_preset(self, preset_name: str) -> bool:
        """Applique un preset d'usine ou personnalisé"""
        with self._dsp_lock:
            presets = self.get_factory_presets()
            target = None
            for k, v in presets.items():
                if k.lower() == preset_name.lower():
                    target = v
                    self.preset_name = k
                    break

            if not target:
                # Essayer via le gestionnaire de presets natif
                try:
                    from core.preset_manager import global_preset_manager
                    if global_preset_manager.load_preset(self, preset_name):
                        return True
                except Exception:
                    pass
                return False

            self.master_volume = float(target.get("master_volume", 1.0))
            self.glide_time = float(target.get("glide_time", 0.0))

            del_data = target.get("delay", {})
            self.delay.enabled = bool(del_data.get("enabled", False))
            self.delay.time_sec = float(del_data.get("time_sec", 0.35))
            self.delay.feedback = float(del_data.get("feedback", 0.40))
            self.delay.ping_pong = bool(del_data.get("ping_pong", True))
            self.delay.mix = float(del_data.get("mix", 0.25))

            rev_data = target.get("reverb", {})
            self.reverb.enabled = bool(rev_data.get("enabled", True))
            self.reverb.room_size = float(rev_data.get("room_size", 0.50))
            self.reverb.damping = float(rev_data.get("damping", 0.35))
            self.reverb.width = float(rev_data.get("width", 1.0))
            self.reverb.mix = float(rev_data.get("mix", 0.20))
            self.configure_effects(target, reset_missing=True)

            layer_defs = target.get("layers", [])
            if layer_defs:
                self.layers = []
                for ld in layer_defs:
                    l = SynthLayer()
                    l.from_dict(ld)
                    self.layers.append(l)

            self.reset()

        self.notify_modified()
        return True

    def configure_effects(self, state: Dict[str, Any], reset_missing: bool = False) -> None:
        """Apply partial control edits, or load the FX values of a complete preset."""
        with self._dsp_lock:
            delay = state.get("delay") or {}
            division = delay.get("division", "free" if reset_missing else self.delay_division)
            if isinstance(division, str) and division in DELAY_DIVISIONS:
                self.delay_division = division
            for effect, changes, limits in (
                (self.delay, delay, {"time_sec": (0.01, 2.0), "feedback": (0.0, 0.95), "mix": (0.0, 1.0)}),
                (self.reverb, state.get("reverb") or {}, {"room_size": (0.0, 1.0), "damping": (0.0, 1.0),
                                                       "width": (0.0, 1.0), "mix": (0.0, 1.0)}),
            ):
                if "enabled" in changes:
                    effect.enabled = bool(changes["enabled"])
                for key, (minimum, maximum) in limits.items():
                    if key in changes:
                        setattr(effect, key, _bounded(changes[key], getattr(effect, key), minimum, maximum))
            if "ping_pong" in delay:
                self.delay.ping_pong = bool(delay["ping_pong"])

            for name, defaults, limits in (
                ("chorus", CHORUS_DEFAULTS, {"rate_hz": (0.05, 5.0), "depth": (0.0, 1.0), "mix": (0.0, 1.0)}),
                ("eq", EQ_DEFAULTS, {key: (-12.0, 12.0) for key in ("low_db", "mid_db", "high_db")}),
            ):
                current = (defaults if reset_missing else getattr(self, name)).copy()
                changes = state.get(name) or {}
                current["enabled"] = bool(changes.get("enabled", current["enabled"]))
                for key, (minimum, maximum) in limits.items():
                    current[key] = _bounded(changes.get(key), current[key], minimum, maximum)
                setattr(self, name, current)

            self.saturation_enabled = bool(state.get("saturation_enabled", False if reset_missing else self.saturation_enabled))
            drive = 6.0 if reset_missing else self.saturation_drive
            mix = 1.0 if reset_missing else self.saturation_mix
            self.saturation_drive = _bounded(state.get("saturation_drive"), drive, 0.0, 24.0)
            self.saturation_mix = _bounded(state.get("saturation_mix"), mix, 0.0, 1.0)

    def get_release_tail_sec(self, beats_per_sec: float = 2.0) -> float:
        release = max((layer.release for layer in self.layers), default=0.0)
        chorus_tail = 0.025 if self.chorus["enabled"] and self.chorus["mix"] > 0 else 0.0
        return release + chorus_tail + spatial_tail_seconds(self.delay, self.delay_division, self.reverb, beats_per_sec)

    @staticmethod
    def create_isolated_context(sample_rate: int) -> SynthRenderContext:
        return SynthRenderContext(sample_rate)

    def notify_modified(self) -> None:
        """Notifie le moteur audio global lorsqu'un paramètre ou preset du synthétiseur est modifié."""
        try:
            from core.audio_engine import get_global_audio_engine
            engine = get_global_audio_engine()
            if engine is not None and hasattr(engine, "notify_plugin_modified"):
                engine.notify_plugin_modified(self)
        except Exception:
            pass

    # -------------------------------------------------------------------------
    # Rendu Audio Temps Réel & Multi-Sorties
    # -------------------------------------------------------------------------
    def render_slice(
        self,
        notes: List[Any],
        start_b: float,
        end_b: float,
        beats_per_sec: float,
        frames: int,
        sample_rate: int,
        bus_index: Optional[int] = None,
        stream_id: Optional[str] = None,
    ) -> np.ndarray:
        """
        Rend les notes situées dans la tranche [start_b, end_b).
        Si bus_index est None : retourne le mixage stéréo sommateur de tous les bus avec master FX.
        Si 0 <= bus_index < 10 : retourne spécifiquement la sortie stéréo de ce bus !
        """
        with self._dsp_lock:
            if bus_index is not None and not 0 <= bus_index < self.NUM_OUTPUT_BUSES:
                bus_index = None
            key = (bus_index, stream_id)
            context = self._render_contexts.get(key)
            if context is None or context.sample_rate != sample_rate:
                context = SynthRenderContext(sample_rate)
                if key == (None, None):
                    self._voice_svfs.clear()
                    context.voice_svfs = self._voice_svfs
                self._render_contexts[key] = context
            return self._render_slice_internal(
                notes=notes,
                start_b=start_b,
                end_b=end_b,
                beats_per_sec=beats_per_sec,
                frames=frames,
                sample_rate=sample_rate,
                bus_index=bus_index,
                context=context,
                publish_audio=True,
            )

    def _render_slice_internal(
        self,
        notes: List[Any],
        start_b: float,
        end_b: float,
        beats_per_sec: float,
        frames: int,
        sample_rate: int,
        bus_index: Optional[int] = None,
        *,
        context: SynthRenderContext,
        publish_audio: bool = False,
        effect_beats_per_sec: Optional[float] = None,
    ) -> np.ndarray:
        if frames <= 0:
            return np.zeros((frames, 2), dtype=np.float32)
        if not self.enabled:
            if context.end_beat is not None:
                context.reset()
            return np.zeros((frames, 2), dtype=np.float32)
        if context.end_beat is not None and abs(start_b - context.end_beat) > beats_per_sec / sample_rate:
            context.reset()
        context.end_beat = end_b

        # Déterminer les couches actives
        active_layers = [l for l in self.layers if l.enabled and not l.muted]
        solos = [l for l in active_layers if l.soloed]
        if solos:
            active_layers = solos

        voice_svf_dict = context.voice_svfs

        # Allocation paresseuse des bus de sortie réellement sollicités
        buses: Dict[int, np.ndarray] = {}

        dur_sec = frames / sample_rate
        slice_start_sec = start_b / beats_per_sec
        slice_end_sec = end_b / beats_per_sec

        active_keys = set()
        max_rel = max((l.release for l in active_layers), default=0.5)

        # Collecter les notes actives qui intersectent la tranche ou leur queue de release
        active_candidates = []
        for note in notes:
            note_start_b = getattr(note, "start_beat", 0.0)
            note_dur_b = getattr(note, "duration", 1.0)
            note_start_sec = note_start_b / beats_per_sec
            note_off_sec = (note_start_b + note_dur_b) / beats_per_sec
            note_end_with_rel = note_off_sec + max_rel
            if note_end_with_rel >= slice_start_sec and note_start_sec < slice_end_sec:
                active_candidates.append((note, note_start_sec, note_off_sec, note_start_b, note_dur_b))

        # Gestion de polyphonie intelligente (Voice Stealing) : max 6 notes actives simultanées
        if len(active_candidates) > 6:
            active_candidates.sort(key=lambda item: item[1], reverse=True)
            active_candidates = active_candidates[:6]

        # Vecteur de base normalisé précalculé paresseusement si le chemin Python est requis
        t_base = None
        use_native_layer = (
            dsp_native.NATIVE_AVAILABLE and dsp_native.nova_synth_render_layer is not None
        )

        # Rendu note par note
        for note, note_start_sec, note_off_sec, note_start_b, note_dur_b in active_candidates:
            pitch = getattr(note, "pitch", 60)
            vel = getattr(note, "velocity", 100) / 127.0
            live_wheels = getattr(note, "_live_wheels", None)

            t_start_rel = slice_start_sec - note_start_sec
            t_end_rel = slice_end_sec - note_start_sec
            note_off_rel = note_off_sec - note_start_sec
            t_note = None

            # Rendu pour chaque couche sonore
            for layer in active_layers:
                # Sauter immédiatement si le volume est négligeable
                if layer.volume <= 0.005:
                    continue

                # Sauter immédiatement si le temps dépasse le release de cette couche
                if t_start_rel >= (note_off_rel + layer.release):
                    continue

                bus_dest = max(0, min(9, layer.output_bus))
                if bus_index is not None and bus_dest != bus_index:
                    continue

                wave_lower = (layer.waveform or "sine").lower().strip()
                lfo_wave_id = _LFO_WAVE_MAP.get(layer.lfo_waveform, -1)
                if (
                    use_native_layer
                    and live_wheels is None
                    and wave_lower != "noise"
                    and (not layer.lfo_enabled or layer.lfo_depth <= 0.01 or lfo_wave_id >= 0)
                ):
                    voice_key = (pitch, round(note_start_b, 4), layer.layer_id, getattr(note, "_live_id", None))
                    svf = voice_svf_dict.get(voice_key)
                    if svf is None:
                        svf = ChamberlinSVF()
                    bus_buf = buses.get(bus_dest)
                    target_bus = bus_buf if bus_buf is not None else np.zeros((frames, 2), dtype=np.float32)

                    effective_pitch = pitch + (layer.octave * 12) + layer.semitone + (layer.fine_tune / 100.0)
                    freq = pitch_to_freq(effective_pitch)
                    wave_id = _OSC_WAVE_MAP.get(wave_lower, 0)
                    ftype_id = _SVF_TYPE_MAP.get((layer.filter_type or "lowpass").lower(), 0)
                    lfo_target_id = _LFO_TARGET_MAP.get(layer.lfo_target, 3)

                    rendered_ok = dsp_native.nova_synth_render_layer(
                        ctypes.byref(svf._native_state),
                        target_bus.ctypes.data_as(dsp_native.c_float_p),
                        frames,
                        int(sample_rate),
                        float(t_start_rel),
                        float(t_end_rel),
                        float(note_off_rel),
                        float(layer.attack),
                        float(layer.decay),
                        float(layer.sustain),
                        float(layer.release),
                        float(layer.volume),
                        float(vel),
                        float(layer.pan),
                        float(freq),
                        wave_id,
                        float(layer.pulse_width),
                        float(layer.fm_ratio),
                        float(layer.fm_depth),
                        float(layer.unison_detune),
                        float(layer.unison_spread),
                        float(layer.filter_env_amount),
                        float(layer.filter_attack),
                        float(layer.filter_decay),
                        float(layer.filter_sustain),
                        float(layer.filter_release),
                        1 if layer.lfo_enabled else 0,
                        lfo_wave_id if lfo_wave_id >= 0 else 0,
                        float(layer.lfo_rate),
                        float(layer.lfo_depth),
                        lfo_target_id,
                        float(slice_start_sec),
                        float(slice_end_sec),
                        ftype_id,
                        float(layer.cutoff),
                        float(layer.resonance),
                        float(layer.drive),
                    )
                    if rendered_ok:
                        active_keys.add(voice_key)
                        if voice_key not in voice_svf_dict:
                            voice_svf_dict[voice_key] = svf
                        if bus_buf is None:
                            buses[bus_dest] = target_bus
                    continue

                if t_note is None:
                    if t_base is None:
                        t_base = np.arange(frames, dtype=np.float64) / sample_rate
                    t_note = t_base + t_start_rel

                # 1. Enveloppe d'amplitude
                amp_env = compute_adsr_envelope(
                    t_start_rel, t_end_rel, frames, note_off_rel,
                    layer.attack, layer.decay, layer.sustain, layer.release
                )
                max_env = float(np.max(amp_env))
                if max_env <= 0.003 or (max_env * layer.volume * vel) <= 0.002:
                    continue

                voice_key = (pitch, round(note_start_b, 4), layer.layer_id, getattr(note, "_live_id", None))
                active_keys.add(voice_key)

                # Pitch final avec octave, demitons et fine tuning
                effective_pitch = pitch + (layer.octave * 12) + layer.semitone + (layer.fine_tune / 100.0)
                freq = pitch_to_freq(effective_pitch)

                # 2. Enveloppe de filtre et modulation LFO
                mod_cutoff = None
                if abs(layer.filter_env_amount) > 0.01:
                    f_env = compute_adsr_envelope(
                        t_start_rel, t_end_rel, frames, note_off_rel,
                        layer.filter_attack, layer.filter_decay, layer.filter_sustain, layer.filter_release
                    )
                    mod_cutoff = (f_env * layer.filter_env_amount * 3.5).astype(np.float32)

                # Apply the patch LFO and add wheel depth to the selected destination in the live context.
                lfo_mods = {}
                lfo_val = None
                if layer.lfo_enabled and layer.lfo_depth > 0.01:
                    lfo_phase = ((slice_start_sec + t_base) * layer.lfo_rate) % 1.0
                    lfo_val = _lfo_signal(layer.lfo_waveform, lfo_phase)
                    lfo_mods[layer.lfo_target] = lfo_val * layer.lfo_depth
                if live_wheels is not None:
                    bend, wheel_depth, destination = live_wheels
                    if wheel_depth:
                        if destination == "auto":
                            destination = layer.lfo_target if layer.lfo_enabled else "pitch"
                        if layer.lfo_enabled:
                            if lfo_val is None:
                                lfo_phase = ((slice_start_sec + t_base) * layer.lfo_rate) % 1.0
                                lfo_val = _lfo_signal(layer.lfo_waveform, lfo_phase)
                        else:
                            lfo_val = np.sin(2.0 * np.pi * 5.2 * (slice_start_sec + t_base))
                        depth = 0.15 if destination == "pitch" else 0.55
                        lfo_mods[destination] = lfo_mods.get(destination, 0.0) + lfo_val * wheel_depth * depth

                if "cutoff" in lfo_mods:
                    cutoff_mod = (lfo_mods["cutoff"] * 2.0).astype(np.float32)
                    mod_cutoff = cutoff_mod if mod_cutoff is None else mod_cutoff + cutoff_mod
                if "amp" in lfo_mods:
                    amp_env *= np.clip(1.0 + lfo_mods["amp"] * 0.5, 0.0, 1.5)

                osc_time = t_note
                pulse_width = layer.pulse_width
                pan = layer.pan
                if live_wheels is not None:
                    # Integrate frequency so wheel motion keeps phase continuous across audio blocks.
                    # Use the base frequency for the oscillator's anti-alias filter.
                    osc_start, prev_bend = context.live_oscillators.get(voice_key, (t_start_rel, bend))
                    bend_ramp = prev_bend + (bend - prev_bend) * t_base * (sample_rate / frames)
                    pitch_exponent = bend_ramp / 12.0 + lfo_mods.get("pitch", 0.0) * 0.25
                    time_steps = np.exp2(pitch_exponent) / sample_rate
                    next_times = osc_start + np.cumsum(time_steps)
                    osc_time = next_times - time_steps
                    context.live_oscillators[voice_key] = (float(next_times[-1]), bend)
                    if "pan" in lfo_mods:
                        pan = np.clip(pan + lfo_mods["pan"] * 0.5, -1.0, 1.0)
                    if "pwm" in lfo_mods:
                        pulse_width += float(np.mean(lfo_mods["pwm"])) * 0.25
                elif "pitch" in lfo_mods:
                    freq *= float(2.0 ** (np.mean(lfo_mods["pitch"]) * 0.25))

                # 3. Synthèse de l'oscillateur avec continuité temporelle et de phase
                raw_osc = generate_oscillator(
                    wave_type=layer.waveform,
                    freq=freq,
                    num_samples=frames,
                    sample_rate=sample_rate,
                    phase_offset=0.0,
                    pulse_width=pulse_width,
                    fm_ratio=layer.fm_ratio,
                    fm_depth=layer.fm_depth,
                    unison_detune=layer.unison_detune,
                    unison_spread=layer.unison_spread,
                    time_offset=t_start_rel,
                    t_vec=osc_time
                )

                # 4. Traitement par le filtre State-Variable continu (sans clics inter-blocs)
                if voice_key not in voice_svf_dict:
                    voice_svf_dict[voice_key] = ChamberlinSVF()
                svf = voice_svf_dict[voice_key]

                filtered = svf.process(
                    audio=raw_osc,
                    sample_rate=sample_rate,
                    filter_type=layer.filter_type,
                    cutoff=layer.cutoff,
                    resonance=layer.resonance,
                    drive=layer.drive,
                    mod_cutoff=mod_cutoff
                )

                # 5. Application de l'enveloppe, du volume et du panoramique
                vol = layer.volume * vel
                gain_l = np.sqrt(0.5 * (1.0 - pan)) * vol
                gain_r = np.sqrt(0.5 * (1.0 + pan)) * vol

                voice_out_l = filtered[:, 0] * amp_env * gain_l
                voice_out_r = filtered[:, 1] * amp_env * gain_r

                bus_buf = buses.get(bus_dest)
                if bus_buf is None:
                    bus_buf = np.zeros((frames, 2), dtype=np.float32)
                    buses[bus_dest] = bus_buf
                bus_buf[:, 0] += voice_out_l
                bus_buf[:, 1] += voice_out_r

        # Nettoyage automatique des voix éteintes pour libérer la mémoire et éviter tout résidu sonore au redémarrage
        if len(voice_svf_dict) > len(active_keys):
            stale_keys = [k for k in list(voice_svf_dict.keys()) if k not in active_keys]
            for sk in stale_keys:
                voice_svf_dict.pop(sk, None)
                context.live_oscillators.pop(sk, None)

        context.has_input = context.has_input or bool(buses)
        if not context.has_input:
            return np.zeros((frames, 2), dtype=np.float32)

        # Mixeur général : Sommation de tous les bus actifs vers la sortie Principale
        if len(buses) == 1:
            master_mix = next(iter(buses.values()))
        else:
            master_mix = np.zeros((frames, 2), dtype=np.float32)
            for b in buses.values():
                master_mix += b

        # Soft limiting & polyphony headroom scaling pour un son riche et propre sans saturation agressive
        total_active_sources = max(1, len(active_candidates) * len(active_layers))
        if bus_index is None and total_active_sources > 1:
            poly_headroom = 1.0 / np.sqrt(total_active_sources * 0.65)
            master_mix *= min(1.0, poly_headroom)

        out = context.process(master_mix, self, effect_beats_per_sec or beats_per_sec, slice_start_sec) * self.master_volume
        if bus_index is None:
            out = np.tanh(out * 0.90) * 1.05
        out_fp32 = out.astype(np.float32)

        if publish_audio and self.live_audio_callback is not None:
            try:
                self.live_audio_callback(out_fp32)
            except Exception:
                pass
        return out_fp32

    def render_slice_all_buses(
        self,
        notes: List[Any],
        start_b: float,
        end_b: float,
        beats_per_sec: float,
        frames: int,
        sample_rate: int
    ) -> List[np.ndarray]:
        """Retourne la liste des 10 buffers audio stéréo pour les 10 sorties simultanées"""
        return [
            self.render_slice(notes, start_b, end_b, beats_per_sec, frames, sample_rate, bus_index=i)
            for i in range(self.NUM_OUTPUT_BUSES)
        ]

    def render_note(
        self,
        pitch: int,
        duration_sec: float = 0.35,
        sample_rate: Any = 44100,
        velocity: Any = 100,
        bus_index: Optional[int] = None,
        *,
        bpm: float = 120.0,
    ) -> np.ndarray:
        """Rendu immédiat d'une note (pour Piano Roll ou audition GUI) dans un contexte DSP complètement isolé."""
        # Détection flexible des arguments inversés (velocity vs sample_rate)
        if isinstance(sample_rate, (int, float)) and isinstance(velocity, (int, float)):
            if velocity > 1000 and sample_rate <= 127:
                # L'appelant a passé (pitch, duration_sec, velocity, sample_rate)
                actual_sr = int(velocity)
                actual_vel = int(sample_rate * 127 if sample_rate <= 1.0 else sample_rate)
                sample_rate = actual_sr
                velocity = actual_vel
            elif velocity <= 1.0 and isinstance(velocity, float):
                velocity = int(velocity * 127)

        sample_rate = max(8000, int(sample_rate))
        velocity = max(1, min(127, int(velocity)))

        with self._dsp_lock:
            beats_per_sec = max(20.0, bpm) / 60.0
            tail_sec = min(4.0, self.get_release_tail_sec(beats_per_sec))
            total_sec = duration_sec + tail_sec
            frames = max(100, int(total_sec * sample_rate))

            note_dur_beats = max(0.1, duration_sec * beats_per_sec)
            total_beats = total_sec * beats_per_sec

            dummy_note = type("DummyNote", (), {
                "pitch": pitch,
                "start_beat": 0.0,
                "duration": note_dur_beats,
                "velocity": velocity
            })()

            audio = self._render_slice_internal(
                [dummy_note], 0.0, total_beats, beats_per_sec, frames, sample_rate,
                bus_index=bus_index,
                context=SynthRenderContext(sample_rate),
            )
            fade_frames = min(frames, sample_rate // 50)
            audio[-fade_frames:] *= np.linspace(1.0, 0.0, fade_frames, dtype=np.float32)[:, None]
            return audio

    def process(self, audio: np.ndarray, sample_rate: int) -> np.ndarray:
        """Traitement audio FX si inséré sur une piste audio"""
        if not self.enabled or audio is None or len(audio) == 0:
            return audio
        with self._dsp_lock:
            if self._input_fx_context is None or self._input_fx_context.sample_rate != sample_rate:
                self._input_fx_context = SynthRenderContext(sample_rate)
            out = self._input_svf.process(audio, sample_rate, filter_type="lowpass", cutoff=6000.0)
            return self._input_fx_context.process(out, self, 2.0) * self.master_volume

    def reset(self) -> None:
        with self._dsp_lock:
            self._input_svf.reset()
            self._input_fx_context = None
            self._render_contexts.clear()
            self._voice_svfs.clear()

    # -------------------------------------------------------------------------
    # Sérialisation & État
    # -------------------------------------------------------------------------
    def get_state(self) -> Dict[str, Any]:
        return {
            "preset_name": self.preset_name,
            "master_volume": self.master_volume,
            "glide_time": self.glide_time,
            **self.get_effects_state(),
            "layers": [l.to_dict() for l in self.layers],
        }

    def get_effects_state(self) -> Dict[str, Any]:
        return {
            "saturation_enabled": self.saturation_enabled,
            "saturation_drive": self.saturation_drive,
            "saturation_mix": self.saturation_mix,
            "chorus": self.chorus.copy(),
            "eq": self.eq.copy(),
            "delay": {
                "enabled": self.delay.enabled,
                "time_sec": self.delay.time_sec,
                "division": self.delay_division,
                "feedback": self.delay.feedback,
                "ping_pong": self.delay.ping_pong,
                "mix": self.delay.mix,
            },
            "reverb": {
                "enabled": self.reverb.enabled,
                "room_size": self.reverb.room_size,
                "damping": self.reverb.damping,
                "width": self.reverb.width,
                "mix": self.reverb.mix,
            },
        }

    def set_parameter(self, name: str, value: Any) -> None:
        if name == "effects":
            self.configure_effects(value)
        elif name in self.get_effects_state():
            self.configure_effects({name: value})
        else:
            super().set_parameter(name, value)

    def set_state(self, state: Dict[str, Any]) -> None:
        with self._dsp_lock:
            if "enabled" in state:
                self.enabled = bool(state["enabled"])
            self.preset_name = state.get("preset_name", self.preset_name)
            self.master_volume = float(state.get("master_volume", self.master_volume))
            self.glide_time = float(state.get("glide_time", self.glide_time))
            self.configure_effects(state, reset_missing="layers" in state)

            layer_data = state.get("layers", [])
            if layer_data:
                self.layers = []
                for ld in layer_data:
                    l = SynthLayer()
                    l.from_dict(ld)
                    self.layers.append(l)

    def create_editor(self, parent=None):
        """Instancie l'interface graphique PySide6 du NovaSynth"""
        try:
            from plugins.synth.synth_gui import NovaSynthGUI
            return NovaSynthGUI(self, parent=parent)
        except Exception as e:
            print(f"[NovaSynth] Erreur instanciation interface graphique : {e}")
            return None
