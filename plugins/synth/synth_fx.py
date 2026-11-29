"""NovaSynth post-voice effects and the history of one stereo render stream."""

from math import ceil, log, tau

import numpy as np

from plugins.equalizer.equalizer_plugin import EqualizerBand
from plugins.synth.synth_dsp import StereoPingPongDelay, StereoStudioReverb


DELAY_DIVISIONS = {
    "free": None,
    "1/2": 2.0,
    "1/4": 1.0,
    "1/8D": 0.75,
    "1/8": 0.5,
    "1/8T": 1.0 / 3.0,
    "1/16": 0.25,
}

CHORUS_DEFAULTS = {"enabled": False, "rate_hz": 0.35, "depth": 0.55, "mix": 0.35}
EQ_DEFAULTS = {"enabled": False, "low_db": 0.0, "mid_db": 0.0, "high_db": 0.0}


def delay_seconds(time_sec, division, beats_per_sec):
    beats = DELAY_DIVISIONS[division]
    return time_sec if beats is None else min(2.0, beats / max(0.2, beats_per_sec))


def spatial_tail_seconds(delay, division, reverb, beats_per_sec):
    tail = 0.0
    if delay.enabled and delay.mix > 0.001:
        repeats = 1 + ceil(log(0.001) / log(delay.feedback)) if delay.feedback > 0.0 else 1
        tail += min(12.0, repeats * delay_seconds(delay.time_sec, division, beats_per_sec))
    if reverb.enabled and reverb.mix > 0.001:
        feedback = 0.72 + reverb.room_size * 0.25
        tail += 0.04 * ceil(log(0.001) / log(feedback))
    return tail


class SynthRenderContext:
    """Filter and effect memory for one output and one sample rate."""

    def __init__(self, sample_rate):
        self.sample_rate = sample_rate
        self.voice_svfs = {}
        self.live_oscillators = {}
        self.end_beat = None
        self.has_input = False
        self.delay = None
        self.reverb = None
        self.chorus_history = None
        self.chorus_phase = 0.0
        self.saturation_previous = None
        self.eq_bands = None

    def reset(self):
        self.voice_svfs.clear()
        self.live_oscillators.clear()
        self.end_beat = None
        self.has_input = False
        if self.delay is not None:
            self.delay.reset()
        if self.reverb is not None:
            self.reverb.reset()
        self.chorus_history = None
        self.chorus_phase = 0.0
        self.saturation_previous = None
        self.eq_bands = None

    def _saturate(self, audio, drive_db, mix):
        driven = audio * np.float32(10.0 ** (drive_db / 20.0))
        previous = np.empty_like(driven)
        previous[0] = driven[0] if self.saturation_previous is None else self.saturation_previous
        previous[1:] = driven[:-1]
        self.saturation_previous = driven[-1].copy()
        # First-order antiderivative anti-aliasing of x / sqrt(1 + x²).
        wet = (driven + previous) / (np.hypot(1.0, driven) + np.hypot(1.0, previous))
        return audio + (wet - audio) * np.float32(mix)

    def _chorus(self, audio, rate_hz, depth, mix):
        sr = self.sample_rate
        if self.chorus_history is None:
            self.chorus_history = np.zeros((ceil(0.026 * sr) + 2, 2), dtype=np.float32)
        history_len = len(self.chorus_history)
        signal = np.concatenate((self.chorus_history, audio))
        frames = np.arange(len(audio))
        phase_step = tau * rate_hz / sr
        phase = self.chorus_phase + phase_step * frames
        self.chorus_phase = (self.chorus_phase + phase_step * len(audio)) % tau
        wet = np.empty_like(audio)
        for channel, offset in enumerate((0.0, tau / 3.0)):
            delay = sr * (0.016 + 0.008 * depth * np.sin(phase + offset))
            position = history_len + frames - delay
            index = position.astype(np.intp)
            fraction = (position - index).astype(np.float32)
            a = signal[index, channel]
            wet[:, channel] = a + (signal[index + 1, channel] - a) * fraction
        self.chorus_history[:] = signal[-history_len:]
        return audio + (wet - audio) * np.float32(mix)

    def process(self, audio, plugin, beats_per_sec, start_sec=None):
        if plugin.saturation_enabled and plugin.saturation_mix > 0.0:
            audio = self._saturate(audio, plugin.saturation_drive, plugin.saturation_mix)
        else:
            self.saturation_previous = None

        chorus = plugin.chorus
        if chorus["enabled"] and chorus["mix"] > 0.0:
            if self.chorus_history is None and start_sec is not None:
                self.chorus_phase = (tau * chorus["rate_hz"] * start_sec) % tau
            audio = self._chorus(audio, chorus["rate_hz"], chorus["depth"], chorus["mix"])
        else:
            self.chorus_history = None
            self.chorus_phase = 0.0

        eq = plugin.eq
        if eq["enabled"]:
            if self.eq_bands is None:
                self.eq_bands = (
                    EqualizerBand(0, 180.0, q=0.707, filter_type="low_shelf"),
                    EqualizerBand(1, 1000.0),
                    EqualizerBand(2, 4200.0, q=0.707, filter_type="high_shelf"),
                )
            for band, key in zip(self.eq_bands, ("low_db", "mid_db", "high_db")):
                band.gain_db = eq[key]
                audio = band.process(audio, self.sample_rate)
        else:
            self.eq_bands = None

        delay = plugin.delay
        if delay.enabled and delay.mix > 0.001:
            if self.delay is None:
                self.delay = StereoPingPongDelay(self.sample_rate)
            self.delay.enabled = True
            self.delay.time_sec = delay_seconds(delay.time_sec, plugin.delay_division, beats_per_sec)
            self.delay.feedback = delay.feedback
            self.delay.ping_pong = delay.ping_pong
            self.delay.mix = delay.mix
            audio = self.delay.process(audio)
        elif self.delay is not None and self.delay.enabled:
            self.delay.reset()
            self.delay.enabled = False

        reverb = plugin.reverb
        if reverb.enabled and reverb.mix > 0.001:
            if self.reverb is None:
                self.reverb = StereoStudioReverb(self.sample_rate)
            self.reverb.enabled = True
            self.reverb.room_size = reverb.room_size
            self.reverb.damping = reverb.damping
            self.reverb.mix = reverb.mix
            result = self.reverb.process(audio)
            if reverb.width < 1.0:
                # The legacy processor returns dry + wet. Narrow only the wet side signal.
                wet = result - audio * np.float32(1.0 - 0.45 * reverb.mix)
                side = (wet[:, 0] - wet[:, 1]) * np.float32(0.5 * (1.0 - reverb.width))
                result[:, 0] -= side
                result[:, 1] += side
            audio = result
        elif self.reverb is not None and self.reverb.enabled:
            self.reverb.reset()
            self.reverb.enabled = False
        return audio
