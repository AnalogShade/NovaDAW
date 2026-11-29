"""
plugins/drum_machine/drum_plugin.py - Moteur DSP et modèle pour l'Instrument Virtuel Nova Drums VSTi.

Caractéristiques :
- Échantillonnage polyphonique ultra-rapide en pleine précision FP32 (32-bit Float)
- Mapping General MIDI standard (Grosse caisse, Caisse claire, Toms, Charleston, Cymbales)
- Choke group pour le charleston (charleston fermé étouffe instantanément le charleston ouvert)
- Contrôles complets par pad : Volume, Panoramique, Pitch / Accordage (±12 demi-tons), Decay, Send Reverb
- Réverbération stéréo de studio intégrée (Freeverb) avec Room Size, Damping, Width, Mix
- Presets sonores d'usine (Studio Acoustic, Punchy Rock, Trap / Modern, Big Hall, Tight & Dry)
- Rendu temps réel pour Piano Roll et export audio sans perte
"""
import os
import threading
from pathlib import Path
from typing import Dict, Any, Optional, List, Tuple
import numpy as np
import soundfile as sf

from core.paths import get_resource_path
from plugins.base import BasePlugin
from plugins.registry import register_plugin
from plugins.drum_machine.drum_reverb import DrumReverb


class DrumPad:
    """Représente un pad de batterie individuel avec ses réglages acoustiques et son échantillon"""
    def __init__(
        self,
        pad_id: str,
        name: str,
        midi_pitches: List[int],
        sample_filename: str,
        volume: float = 1.0,
        pan: float = 0.0,
        tune: float = 0.0,
        decay: float = 1.0,
        reverb_send: float = 0.25,
        choke_group: int = 0
    ):
        self.pad_id = pad_id
        self.name = name
        self.midi_pitches = list(midi_pitches)
        self.sample_filename = sample_filename
        self.volume = float(volume)          # 0.0 à 2.0
        self.pan = float(pan)                # -1.0 (G) à +1.0 (D)
        self.tune = float(tune)              # -12.0 à +12.0 demi-tons
        self.decay = float(decay)            # 0.1 à 2.0 (multiplicateur de durée)
        self.reverb_send = float(reverb_send)# 0.0 à 1.0
        self.choke_group = int(choke_group)  # 1 pour Hi-Hat ouvert/fermé
        self.muted = False
        self.soloed = False

        # Données audio chargées en mémoire vive
        self.sample_data: Optional[np.ndarray] = None  # (samples, 2) en float32
        self.sample_rate: int = 44100

        # Données audio recalculées si tune != 0
        self._cached_tuned_data: Optional[np.ndarray] = None
        self._cached_tune_val: float = 0.0

    _WAV_FILE_CACHE: Dict[Tuple[str, float], Tuple[np.ndarray, int]] = {}

    def load_sample(self, base_dirs: List[Path]) -> bool:
        """Cherche et charge le fichier audio WAV dans les dossiers spécifiés ou depuis un chemin absolu"""
        p_raw = Path(self.sample_filename)
        candidates = []
        if p_raw.is_absolute() and p_raw.exists():
            candidates.append(p_raw)
        else:
            for b_dir in base_dirs:
                candidates.append(b_dir / self.sample_filename)
                if not self.sample_filename.lower().endswith(".wav"):
                    candidates.append(b_dir / f"{self.sample_filename}.wav")

        for p in candidates:
            if p.exists():
                try:
                    cache_key = (str(p.resolve()), p.stat().st_mtime)
                    cached = DrumPad._WAV_FILE_CACHE.get(cache_key)
                    if cached is not None:
                        self.sample_data, self.sample_rate = cached
                        self._cached_tuned_data = None
                        return True
                    data, sr = sf.read(str(p), dtype="float32")
                    if data.ndim == 1:
                        data = np.column_stack((data, data))
                    elif data.shape[1] > 2:
                        data = data[:, :2]
                    DrumPad._WAV_FILE_CACHE[cache_key] = (data, sr)
                    self.sample_data = data
                    self.sample_rate = sr
                    self._cached_tuned_data = None
                    return True
                except Exception as e:
                    print(f"[NovaDrums] Erreur lecture sample {p}: {e}")
        return False

    def set_sample(self, sample_path_or_name: str, base_dirs: List[Path]) -> bool:
        """Change dynamiquement l'échantillon sonore associé à ce pad"""
        old_filename = self.sample_filename
        self.sample_filename = str(sample_path_or_name)
        if self.load_sample(base_dirs):
            return True
        # En cas d'échec, rétablir le sample précédent
        self.sample_filename = old_filename
        self.load_sample(base_dirs)
        return False

    def get_audio_data(self) -> np.ndarray:
        """Retourne les données audio en tenant compte du paramètre tune (hauteur de note)"""
        if self.sample_data is None:
            # Silence par défaut
            return np.zeros((100, 2), dtype=np.float32)

        if abs(self.tune) < 0.05:
            return self.sample_data

        if self._cached_tuned_data is not None and abs(self._cached_tune_val - self.tune) < 0.01:
            return self._cached_tuned_data

        # Rééchantillonnage pour modifier la hauteur sans altérer le moteur
        # pitch_factor = 2^(tune / 12)
        pitch_factor = 2.0 ** (self.tune / 12.0)
        orig_len = len(self.sample_data)
        new_len = max(10, int(orig_len / pitch_factor))
        
        orig_indices = np.linspace(0, orig_len - 1, new_len)
        tuned = np.zeros((new_len, 2), dtype=np.float32)
        tuned[:, 0] = np.interp(orig_indices, np.arange(orig_len), self.sample_data[:, 0])
        tuned[:, 1] = np.interp(orig_indices, np.arange(orig_len), self.sample_data[:, 1])

        self._cached_tuned_data = tuned
        self._cached_tune_val = self.tune
        return tuned

    def to_dict(self) -> Dict[str, Any]:
        return {
            "pad_id": self.pad_id,
            "name": self.name,
            "sample_filename": self.sample_filename,
            "volume": self.volume,
            "pan": self.pan,
            "tune": self.tune,
            "decay": self.decay,
            "reverb_send": self.reverb_send,
            "muted": self.muted,
            "soloed": self.soloed,
        }

    def from_dict(self, d: Dict[str, Any], base_dirs: Optional[List[Path]] = None):
        if "sample_filename" in d and d["sample_filename"] != self.sample_filename:
            new_fn = str(d["sample_filename"])
            self.sample_filename = new_fn
            if base_dirs:
                self.load_sample(base_dirs)
        self.volume = float(d.get("volume", self.volume))
        self.pan = float(d.get("pan", self.pan))
        self.tune = float(d.get("tune", self.tune))
        self.decay = float(d.get("decay", self.decay))
        self.reverb_send = float(d.get("reverb_send", self.reverb_send))
        self.muted = bool(d.get("muted", self.muted))
        self.soloed = bool(d.get("soloed", self.soloed))
        self._cached_tuned_data = None


@register_plugin(
    plugin_type_id="novadaw.drum_machine",
    name="Nova Drums VSTi",
    category="instrument",
    icon="🥁",
    description="Instrument virtuel de batterie échantillonné en FP32 avec réverbération stéréo de studio.",
    is_default=True
)
class DrumMachinePlugin(BasePlugin):
    """
    Plugin VSTi de batterie complet pour NovaDAW.
    Prend en charge la synthèse d'échantillons en FP32, les déclenchements MIDI polyphoniques,
    le choke group (charley) et la réverbération spatiale.
    """
    def __init__(self, instance_id: Optional[str] = None):
        super().__init__(
            plugin_type_id="novadaw.drum_machine",
            name="Nova Drums VSTi",
            category="instrument",
            icon="🥁",
            instance_id=instance_id
        )
        self.description = "Instrument virtuel de batterie échantillonné en FP32 avec réverbération."
        self.is_instrument = True
        self.master_volume = 1.0
        self.preset_name = "Studio Acoustic"

        # Module de réverbération stéréo
        self.reverb = DrumReverb(
            room_size=0.45,
            damping=0.50,
            width=1.0,
            wet_mix=0.25,
            dry_mix=1.0
        )

        # Définition des 9 pads du kit standard GM
        self.pads: List[DrumPad] = [
            DrumPad("kick", "Kick", [35, 36], "kick.wav", volume=1.0, pan=0.0, tune=0.0, decay=1.0, reverb_send=0.08, choke_group=0),
            DrumPad("snare", "Snare", [38, 40], "snare.wav", volume=0.95, pan=0.0, tune=0.0, decay=1.0, reverb_send=0.35, choke_group=0),
            DrumPad("hihat_c", "Closed HH", [42, 44], "hihat_closed.wav", volume=0.85, pan=-0.25, tune=0.0, decay=1.0, reverb_send=0.15, choke_group=1),
            DrumPad("hihat_o", "Open HH", [46], "hihat_open.wav", volume=0.85, pan=-0.30, tune=0.0, decay=1.0, reverb_send=0.25, choke_group=1),
            DrumPad("tom_l", "Low Tom", [41, 43, 45], "tom_low.wav", volume=0.90, pan=-0.40, tune=0.0, decay=1.0, reverb_send=0.28, choke_group=0),
            DrumPad("tom_m", "Mid Tom", [47, 48], "tom_mid.wav", volume=0.90, pan=0.20, tune=0.0, decay=1.0, reverb_send=0.28, choke_group=0),
            DrumPad("tom_h", "High Tom", [50], "tom_high.wav", volume=0.90, pan=0.45, tune=0.0, decay=1.0, reverb_send=0.28, choke_group=0),
            DrumPad("crash", "Crash", [49, 57], "crash.wav", volume=0.80, pan=-0.35, tune=0.0, decay=1.0, reverb_send=0.40, choke_group=0),
            DrumPad("ride", "Ride", [51, 59], "ride.wav", volume=0.80, pan=0.35, tune=0.0, decay=1.0, reverb_send=0.30, choke_group=0),
        ]

        # Voix actives en cours de lecture pour le rendu continu
        self._voices_lock = threading.Lock()
        self._active_voices: List[Dict[str, Any]] = []

        # Système de mise en tampon audio instantané (Cache RAM FP32)
        self._cache_lock = threading.Lock()
        self._pad_audio_cache: Dict[str, np.ndarray] = {}
        self._pad_cache_keys: Dict[str, tuple] = {}

        # Chargement des samples audio
        self.reload_samples()

    # Catalogue par défaut des échantillons disponibles par pad
    SAMPLE_CATALOG: Dict[str, List[Dict[str, str]]] = {
        "kick": [
            {"filename": "kick.wav", "label": "Kick Acoustique Studio (Défaut)"},
            {"filename": "kick_acoustic_punch.wav", "label": "Kick Acoustique Punchy"},
            {"filename": "kick_acoustic_warm.wav", "label": "Kick Acoustique Vintage & Rond"},
            {"filename": "kick_dnb.wav", "label": "Kick Drum & Bass Sub (Original)"},
        ],
        "snare": [
            {"filename": "snare.wav", "label": "Caisse Claire Acoustique Studio (Défaut)"},
        ],
        "hihat_c": [
            {"filename": "hihat_closed.wav", "label": "Charleston Fermé Studio (Défaut)"},
        ],
        "hihat_o": [
            {"filename": "hihat_open.wav", "label": "Charleston Ouvert Studio (Défaut)"},
        ],
        "tom_l": [
            {"filename": "tom_low.wav", "label": "Tom Basse Floor Tom (Défaut)"},
        ],
        "tom_m": [
            {"filename": "tom_mid.wav", "label": "Tom Médium Studio (Défaut)"},
        ],
        "tom_h": [
            {"filename": "tom_high.wav", "label": "Tom Aigu Studio (Défaut)"},
        ],
        "crash": [
            {"filename": "crash.wav", "label": "Cymbale Crash Studio (Défaut)"},
        ],
        "ride": [
            {"filename": "ride.wav", "label": "Cymbale Ride Studio (Défaut)"},
        ],
    }

    def get_sample_dirs(self) -> List[Path]:
        """Retourne les chemins candidats où chercher les fichiers audio WAV"""
        return [
            get_resource_path("plugins", "drum_machine", "samples", "default_kit"),
            get_resource_path("assets", "drum_kits", "default_kit"),
            get_resource_path("scratch"),
        ]

    def get_available_samples_for_pad(self, pad_id: str) -> List[Dict[str, str]]:
        """
        Retourne la liste des échantillons sonores disponibles pour un pad donné :
        - Échantillons prédéfinis du catalogue (acoustique, punchy, vintage, dnb...)
        - Fichiers WAV scannés sur le disque correspondant à la pièce
        - Sample actuellement sélectionné si personnalisé
        """
        pad = next((p for p in self.pads if p.pad_id.lower() == pad_id.lower()), None)
        p_id = pad.pad_id if pad else pad_id.lower()

        results: List[Dict[str, str]] = []
        known_files = set()

        # 1. Échantillons du catalogue prédéfini
        if p_id in self.SAMPLE_CATALOG:
            for item in self.SAMPLE_CATALOG[p_id]:
                results.append(dict(item))
                known_files.add(item["filename"].lower())

        # 2. Scanner les dossiers de samples pour d'autres variations WAV
        patterns = {
            "kick": ["kick", "bd", "bass_drum", "bassdrum"],
            "snare": ["snare", "sd", "caisse"],
            "hihat_c": ["hihat_closed", "hihat_c", "hh_c", "charleston_f"],
            "hihat_o": ["hihat_open", "hihat_o", "hh_o", "charleston_o"],
            "tom_l": ["tom_low", "tom_l", "floor_tom"],
            "tom_m": ["tom_mid", "tom_m"],
            "tom_h": ["tom_high", "tom_h"],
            "crash": ["crash", "cymbal"],
            "ride": ["ride"],
        }
        pad_patterns = patterns.get(p_id, [p_id])

        for base_dir in self.get_sample_dirs():
            if not base_dir.exists():
                continue
            for f in base_dir.glob("*.wav"):
                fname_lower = f.name.lower()
                if fname_lower in known_files:
                    continue
                # Vérifier si le nom correspond au pad
                if any(pat in fname_lower for pat in pad_patterns):
                    label = f.stem.replace("_", " ").title()
                    results.append({
                        "filename": f.name,
                        "label": label
                    })
                    known_files.add(fname_lower)

        # 3. Si le pad utilise un sample personnalisé ou externe qui n'est pas encore dans la liste
        if pad and pad.sample_filename:
            fn = pad.sample_filename
            fn_lower = Path(fn).name.lower()
            if fn_lower not in known_files:
                p_custom = Path(fn)
                results.append({
                    "filename": fn,
                    "label": f"Fichier externe ({p_custom.name})"
                })

        return results

    def set_pad_sample(self, pad_id: str, sample_path_or_name: str) -> bool:
        """Modifie dynamiquement le sample assigné à un pad et recharge le tampon audio"""
        pad = next((p for p in self.pads if p.pad_id.lower() == pad_id.lower()), None)
        if not pad:
            return False
        dirs = self.get_sample_dirs()
        success = pad.set_sample(sample_path_or_name, dirs)
        if success:
            self.invalidate_cache(pad.pad_id)
            self.warm_up_cache([pad.pad_id], async_bg=True)
        return success

    def reload_samples(self):
        """Recharge tous les samples audio des pads et réchauffe le tampon RAM"""
        dirs = self.get_sample_dirs()
        for pad in self.pads:
            loaded = pad.load_sample(dirs)
            if not loaded:
                # Créer un son de remplacement synthétique propre en attendant
                self._generate_fallback_sample(pad)
        # Pré-chargement des tampons en tâche de fond pour réactivité maximale
        self.warm_up_cache(async_bg=False)


    def _generate_fallback_sample(self, pad: DrumPad):
        """Génère un sample synthétique doux si le WAV n'a pas encore été généré"""
        sr = 44100
        if "kick" in pad.pad_id:
            t = np.linspace(0, 0.4, int(sr * 0.4), endpoint=False)
            freq = 140.0 * np.exp(-t * 24.0) + 45.0
            phase = 2.0 * np.pi * np.cumsum(freq) / sr
            sig = np.sin(phase) * np.exp(-t * 8.0)
        elif "snare" in pad.pad_id:
            t = np.linspace(0, 0.35, int(sr * 0.35), endpoint=False)
            tone = np.sin(2.0 * np.pi * 180.0 * t) * np.exp(-t * 18.0)
            noise = np.random.uniform(-1.0, 1.0, len(t)) * np.exp(-t * 12.0)
            sig = (tone * 0.4 + noise * 0.6)
        elif "hihat" in pad.pad_id:
            dur = 0.4 if "o" in pad.pad_id else 0.08
            t = np.linspace(0, dur, int(sr * dur), endpoint=False)
            sig = np.random.uniform(-1.0, 1.0, len(t)) * np.exp(-t * (12.0 if "o" in pad.pad_id else 45.0))
        elif "tom" in pad.pad_id:
            f0 = 80.0 if "l" in pad.pad_id else (115.0 if "m" in pad.pad_id else 150.0)
            t = np.linspace(0, 0.5, int(sr * 0.5), endpoint=False)
            freq = f0 * 1.5 * np.exp(-t * 18.0) + f0
            sig = np.sin(2.0 * np.pi * np.cumsum(freq) / sr) * np.exp(-t * 7.0)
        else:
            dur = 1.2
            t = np.linspace(0, dur, int(sr * dur), endpoint=False)
            sig = np.random.uniform(-1.0, 1.0, len(t)) * np.exp(-t * 3.5)

        sig = sig.astype(np.float32)
        pad.sample_data = np.column_stack((sig, sig))
        pad.sample_rate = sr

    def find_pad_by_pitch(self, pitch: int) -> Optional[DrumPad]:
        """Trouve le pad correspondant au numéro de note MIDI"""
        for pad in self.pads:
            if pitch in pad.midi_pitches:
                return pad
        # Fallback harmonique par modulo si pitch hors GM
        fallback_idx = pitch % len(self.pads)
        return self.pads[fallback_idx]

    def _compute_pad_cache_key(self, pad: DrumPad) -> tuple:
        """Calcule la signature acoustique pour valider la fraîcheur du tampon audio en RAM"""
        has_any_solo = any(p.soloed for p in self.pads)
        effective_muted = pad.muted or (has_any_solo and not pad.soloed)
        return (
            pad.pad_id,
            effective_muted,
            round(pad.volume, 4),
            round(pad.pan, 4),
            round(pad.tune, 2),
            round(pad.decay, 4),
            round(pad.reverb_send, 4),
            round(self.master_volume, 4),
            self.reverb.enabled,
            round(self.reverb.room_size, 4),
            round(self.reverb.damping, 4),
            round(self.reverb.wet_mix, 4),
            id(pad.sample_data),
            len(pad.sample_data) if pad.sample_data is not None else 0
        )

    _GLOBAL_RENDER_CACHE: Dict[Tuple, np.ndarray] = {}

    def _render_pad_sound_base(self, pad: DrumPad) -> np.ndarray:
        """
        Calcule le rendu acoustique complet du pad (tune, decay, pan, gain master, réverbération) à vélocité max (127).
        Ce buffer est mis en mémoire vive (RAM) pour permettre une écoute 100% instantanée (0 ms).
        """
        key = self._compute_pad_cache_key(pad)
        global_hit = DrumMachinePlugin._GLOBAL_RENDER_CACHE.get(key)
        if global_hit is not None:
            return global_hit

        has_any_solo = any(p.soloed for p in self.pads)
        if pad.muted or (has_any_solo and not pad.soloed):
            return np.zeros((100, 2), dtype=np.float32)

        data = pad.get_audio_data()
        if data is None or len(data) == 0:
            return np.zeros((100, 2), dtype=np.float32)

        gain = pad.volume * self.master_volume
        pan = max(-1.0, min(1.0, pad.pan))
        gain_l = gain * (1.0 - max(0.0, pan))
        gain_r = gain * (1.0 + min(0.0, pan))

        decay_factor = max(0.1, min(2.0, pad.decay))
        n_samples = max(10, int(len(data) * decay_factor))

        if abs(decay_factor - 1.0) > 0.05:
            idx_orig = np.linspace(0, len(data) - 1, n_samples)
            dry_sound = np.zeros((n_samples, 2), dtype=np.float32)
            dry_sound[:, 0] = np.interp(idx_orig, np.arange(len(data)), data[:, 0]) * gain_l
            dry_sound[:, 1] = np.interp(idx_orig, np.arange(len(data)), data[:, 1]) * gain_r
        else:
            dry_sound = np.zeros((len(data), 2), dtype=np.float32)
            dry_sound[:, 0] = data[:, 0] * gain_l
            dry_sound[:, 1] = data[:, 1] * gain_r

        # Réverbération stéréo intégrée pré-calculée dans le tampon
        if self.reverb.enabled and pad.reverb_send > 0.01:
            wet_send = dry_sound * pad.reverb_send
            if hasattr(self.reverb, "process_burst"):
                rev_out = self.reverb.process_burst(wet_send)
            else:
                rev_out = self.reverb.process(wet_send)
            out = dry_sound + rev_out
        else:
            out = dry_sound

        res = out.astype(np.float32)
        if len(DrumMachinePlugin._GLOBAL_RENDER_CACHE) > 256:
            DrumMachinePlugin._GLOBAL_RENDER_CACHE.clear()
        DrumMachinePlugin._GLOBAL_RENDER_CACHE[key] = res
        return res

    def get_cached_pad_audio(self, pad_id: str, velocity: int = 115) -> np.ndarray:
        """
        Retourne le buffer audio pré-mis en tampon en RAM (latence de calcul < 0.05ms).
        Si les paramètres du pad ont changé, le tampon est recalculé de manière transparente.
        """
        pad = next((p for p in self.pads if p.pad_id == pad_id), None)
        if not pad:
            return np.zeros((100, 2), dtype=np.float32)

        key = self._compute_pad_cache_key(pad)
        with self._cache_lock:
            cached = self._pad_audio_cache.get(pad_id)
            if cached is None or self._pad_cache_keys.get(pad_id) != key:
                cached = self._render_pad_sound_base(pad)
                self._pad_audio_cache[pad_id] = cached
                self._pad_cache_keys[pad_id] = key

        vel_scale = max(1, min(127, velocity)) / 127.0
        if abs(vel_scale - 1.0) < 0.005:
            return cached
        return (cached * vel_scale).astype(np.float32)

    def warm_up_cache(self, pad_ids: Optional[List[str]] = None, async_bg: bool = False):
        """Met en tampon tous les échantillons audio en RAM pour une disponibilité instantanée"""
        targets = [p for p in self.pads if pad_ids is None or p.pad_id in pad_ids]

        def _do_warmup():
            for p in targets:
                key = self._compute_pad_cache_key(p)
                buf = self._render_pad_sound_base(p)
                with self._cache_lock:
                    self._pad_audio_cache[p.pad_id] = buf
                    self._pad_cache_keys[p.pad_id] = key

        if async_bg:
            t = threading.Thread(target=_do_warmup, daemon=True)
            t.start()
        else:
            _do_warmup()

    def invalidate_cache(self, pad_id: Optional[str] = None):
        """Invalide le cache pour un pad donné ou pour tous les pads et notifie le moteur temps réel"""
        with self._cache_lock:
            if pad_id:
                self._pad_audio_cache.pop(pad_id, None)
                self._pad_cache_keys.pop(pad_id, None)
            else:
                self._pad_audio_cache.clear()
                self._pad_cache_keys.clear()
        try:
            from core.audio_engine import get_global_audio_engine
            engine = get_global_audio_engine()
            if engine is not None and hasattr(engine, "notify_plugin_modified"):
                engine.notify_plugin_modified(self)
        except Exception:
            pass

    @property
    def cache_status(self) -> Tuple[int, int]:
        """Retourne (nombre de pads en tampon RAM, nombre total de pads)"""
        with self._cache_lock:
            valid_count = sum(
                1 for p in self.pads
                if p.pad_id in self._pad_audio_cache
                and self._pad_cache_keys.get(p.pad_id) == self._compute_pad_cache_key(p)
            )
            return valid_count, len(self.pads)

    def render_note(self, pitch: int, duration_sec: float = 0.5, sample_rate: int = 44100, velocity: int = 100) -> np.ndarray:
        """
        Rend immédiatement le son d'un pad (utilisé pour les aperçus Piano Roll ou les clics de pad).
        Bénéficie de la mise en tampon RAM ultra-rapide (0 ms de calcul lors du clic).
        """
        pad = self.find_pad_by_pitch(pitch)
        if not pad:
            return np.zeros((max(1, int(duration_sec * sample_rate)), 2), dtype=np.float32)

        return self.get_cached_pad_audio(pad.pad_id, velocity=velocity)


    def render_slice(
        self,
        notes: List[Any],
        start_b: float,
        end_b: float,
        beats_per_sec: float,
        frames: int,
        sample_rate: int
    ) -> np.ndarray:
        """
        Rend de manière ultra-rapide et sans coupure les notes de batterie situées dans l'intervalle [start_b, end_b).
        Gère le choke group (charleston fermé coupe charleston ouvert) et la réverbération.
        """
        output = np.zeros((frames, 2), dtype=np.float32)
        reverb_in = np.zeros((frames, 2), dtype=np.float32)

        has_any_solo = any(p.soloed for p in self.pads)

        with self._voices_lock:
                # 1. Vérifier chaque note du clip
            for note in notes:
                abs_start = getattr(note, "start_beat", 0.0)
                if not (start_b <= abs_start < end_b):
                    continue

                pitch = getattr(note, "pitch", 36)
                vel = getattr(note, "velocity", 100)
                pad = self.find_pad_by_pitch(pitch)
                if not pad:
                    continue

                if pad.muted:
                    continue
                if has_any_solo and not pad.soloed:
                    continue

                # Gestion Choke Group : Si charleston fermé (choke_group=1), étouffer les voix actives du choke_group 1
                if pad.choke_group > 0:
                    for voice in self._active_voices:
                        if voice.get("choke_group") == pad.choke_group:
                            voice["choked"] = True

                # Calcul du décalage en samples dans le buffer actuel
                offset_sec = max(0.0, (abs_start - start_b) / beats_per_sec)
                start_frame = int(offset_sec * sample_rate)

                # Préparation des données audio du pad via le tampon RAM pré-calculé (tune, decay, pan, gain et réverbe inclus)
                cached_data = self.get_cached_pad_audio(pad.pad_id, vel)

                # Enregistrement de la voix active
                self._active_voices.append({
                    "data": cached_data,
                    "cursor": 0,
                    "start_offset": start_frame,
                    "choke_group": pad.choke_group,
                    "choked": False,
                    "choke_fade": 1.0,
                })

            # 2. Rendu de toutes les voix actives dans le bloc audio
            surviving_voices = []
            for voice in self._active_voices:
                data = voice["data"]
                cur = voice["cursor"]
                st_off = voice["start_offset"]
                is_choked = voice["choked"]

                # Déterminer la fenêtre d'écriture
                buf_start = max(0, st_off)
                if buf_start >= frames:
                    # La voix commencera au prochain bloc
                    voice["start_offset"] -= frames
                    surviving_voices.append(voice)
                    continue

                sample_start = cur
                avail_in_data = len(data) - sample_start
                to_render = min(frames - buf_start, avail_in_data)

                if to_render > 0:
                    chunk = data[sample_start:sample_start + to_render]

                    if is_choked:
                        # Fondu d'étouffement rapide (choke fade out)
                        fade_len = min(to_render, int(0.008 * sample_rate))
                        fade = np.linspace(voice["choke_fade"], 0.0, fade_len, dtype=np.float32)[:, None]
                        output[buf_start:buf_start + fade_len] += chunk[:fade_len] * fade
                        voice["choke_fade"] = 0.0
                    else:
                        output[buf_start:buf_start + to_render] += chunk

                    voice["cursor"] += to_render
                    voice["start_offset"] = 0

                # Garder la voix si non terminée et non étouffée à zéro
                if voice["cursor"] < len(data) and (not is_choked or voice["choke_fade"] > 0.01):
                    surviving_voices.append(voice)

            self._active_voices = surviving_voices
        return output

    def process(self, audio: np.ndarray, sample_rate: int) -> np.ndarray:
        """Méthode requise par BasePlugin si inséré sur une piste audio"""
        if not self.enabled:
            return audio
        # Si audio entrant, on lui applique la réverbération générale de la drum machine
        if self.reverb.enabled and audio is not None:
            return self.reverb.process(audio)
        return audio

    def reset(self) -> None:
        """Réinitialise les voix et les mémoires de réverbération lors d'un arrêt de lecture"""
        with self._voices_lock:
            self._active_voices.clear()
        self.reverb.reset()

    FACTORY_PRESETS: Dict[str, Dict[str, Any]] = {
        "Studio Acoustic": {"master_volume": 1.0, "reverb": {"enabled": True, "room_size": 0.45, "damping": 0.50, "width": 1.0, "wet_mix": 0.25}},
        "Punchy Rock": {"master_volume": 1.15, "reverb": {"enabled": True, "room_size": 0.55, "damping": 0.35, "width": 1.0, "wet_mix": 0.30}},
        "Trap / Modern": {"master_volume": 1.10, "reverb": {"enabled": True, "room_size": 0.30, "damping": 0.20, "width": 1.0, "wet_mix": 0.15}},
        "Big Hall Ambience": {"master_volume": 0.95, "reverb": {"enabled": True, "room_size": 0.85, "damping": 0.30, "width": 1.0, "wet_mix": 0.55}},
        "Tight & Dry": {"master_volume": 1.05, "reverb": {"enabled": True, "room_size": 0.10, "damping": 0.50, "width": 1.0, "wet_mix": 0.02}},
    }

    def get_factory_presets(self) -> Dict[str, Dict[str, Any]]:
        return dict(self.FACTORY_PRESETS)

    def _reset_pad_defaults(self) -> None:
        defaults = {
            "kick": (1.0, 0.0, 0.0, 1.0, 0.08),
            "snare": (0.95, 0.0, 0.0, 1.0, 0.35),
            "hihat_c": (0.85, -0.25, 0.0, 1.0, 0.15),
            "hihat_o": (0.85, -0.30, 0.0, 1.0, 0.25),
            "tom_l": (0.90, -0.40, 0.0, 1.0, 0.28),
            "tom_m": (0.90, 0.20, 0.0, 1.0, 0.28),
            "tom_h": (0.90, 0.45, 0.0, 1.0, 0.28),
            "crash": (0.80, -0.35, 0.0, 1.0, 0.40),
            "ride": (0.80, 0.35, 0.0, 1.0, 0.30),
        }
        for p in self.pads:
            if p.pad_id in defaults:
                p.volume, p.pan, p.tune, p.decay, p.reverb_send = defaults[p.pad_id]

    def apply_preset(self, preset_name: str) -> bool:
        """Applique un preset d'usine ou personnalisé via PresetManager."""
        if not preset_name:
            return False
        name = preset_name.strip().lower()
        matched_canonical = None

        if name in ("studio acoustic", "acoustic", "studio"):
            matched_canonical = "Studio Acoustic"
            self._reset_pad_defaults()
            self.master_volume = 1.0
            self.reverb.enabled = True
            self.reverb.room_size = 0.45
            self.reverb.damping = 0.50
            self.reverb.wet_mix = 0.25
        elif name in ("punchy rock", "rock", "punch"):
            matched_canonical = "Punchy Rock"
            self._reset_pad_defaults()
            self.master_volume = 1.15
            self.reverb.enabled = True
            self.reverb.room_size = 0.55
            self.reverb.damping = 0.35
            self.reverb.wet_mix = 0.30
            for p in self.pads:
                if "kick" in p.pad_id:
                    p.tune = -1.5
                    p.volume = 1.2
                elif "snare" in p.pad_id:
                    p.tune = 0.5
                    p.volume = 1.15
                    p.reverb_send = 0.45
        elif name in ("trap / modern", "trap", "modern"):
            matched_canonical = "Trap / Modern"
            self._reset_pad_defaults()
            self.master_volume = 1.10
            self.reverb.enabled = True
            self.reverb.room_size = 0.30
            self.reverb.damping = 0.20
            self.reverb.wet_mix = 0.15
            for p in self.pads:
                if "hihat" in p.pad_id:
                    p.tune = 2.0
                elif "kick" in p.pad_id:
                    p.tune = -2.0
                    p.decay = 1.3
        elif name in ("big hall ambience", "hall", "ambient"):
            matched_canonical = "Big Hall Ambience"
            self._reset_pad_defaults()
            self.master_volume = 0.95
            self.reverb.enabled = True
            self.reverb.room_size = 0.85
            self.reverb.damping = 0.30
            self.reverb.wet_mix = 0.55
            for p in self.pads:
                p.reverb_send = 0.50
        elif name in ("tight & dry", "dry", "tight"):
            matched_canonical = "Tight & Dry"
            self._reset_pad_defaults()
            self.master_volume = 1.05
            self.reverb.enabled = True
            self.reverb.room_size = 0.10
            self.reverb.damping = 0.50
            self.reverb.wet_mix = 0.02
            for p in self.pads:
                p.decay = 0.80
                p.reverb_send = 0.02

        if matched_canonical is not None:
            self.preset_name = matched_canonical
            self.invalidate_cache()
            self.warm_up_cache(async_bg=False)
            return True

        try:
            from core.preset_manager import global_preset_manager
            if global_preset_manager.load_preset(self, preset_name):
                return True
        except Exception:
            pass
        return False

    def get_state(self) -> Dict[str, Any]:
        return {
            "preset_name": self.preset_name,
            "master_volume": self.master_volume,
            "reverb": {
                "enabled": self.reverb.enabled,
                "room_size": self.reverb.room_size,
                "damping": self.reverb.damping,
                "width": self.reverb.width,
                "wet_mix": self.reverb.wet_mix,
                "dry_mix": self.reverb.dry_mix,
            },
            "pads": [p.to_dict() for p in self.pads],
        }

    def set_state(self, state: Dict[str, Any]) -> None:
        if "enabled" in state:
            self.enabled = bool(state["enabled"])
        self.preset_name = state.get("preset_name", self.preset_name)
        self.master_volume = float(state.get("master_volume", self.master_volume))

        rev_data = state.get("reverb", {})
        if rev_data:
            self.reverb.enabled = bool(rev_data.get("enabled", self.reverb.enabled))
            self.reverb.room_size = float(rev_data.get("room_size", self.reverb.room_size))
            self.reverb.damping = float(rev_data.get("damping", self.reverb.damping))
            self.reverb.width = float(rev_data.get("width", self.reverb.width))
            self.reverb.wet_mix = float(rev_data.get("wet_mix", self.reverb.wet_mix))
            self.reverb.dry_mix = float(rev_data.get("dry_mix", self.reverb.dry_mix))

        pads_data = state.get("pads", [])
        pads_map = {d.get("pad_id"): d for d in pads_data if "pad_id" in d}
        dirs = self.get_sample_dirs()
        for pad in self.pads:
            if pad.pad_id in pads_map:
                pad.from_dict(pads_map[pad.pad_id], base_dirs=dirs)

        self.invalidate_cache()
        self.warm_up_cache(async_bg=False)


    def create_editor(self, parent=None):
        from plugins.drum_machine.drum_gui import DrumMachineWidget
        return DrumMachineWidget(self, parent)
