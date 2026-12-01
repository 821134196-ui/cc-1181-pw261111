"""损伤信道：计时漂移、成段丢包、恢复后滞留包集中泄放。"""
from __future__ import annotations

import math

from .model import ChannelConfig, Segment


class Channel:
    def __init__(self, cfg: ChannelConfig, sim, rng):
        self.cfg = cfg
        self.sim = sim
        self.rng = rng
        self.bad = False
        self.held: list[Segment] = []     # 故障期滞留、等待泄放的包
        self.dropped = 0
        self.held_total = 0
        self.flushes = 0

    def _drift(self, t: float) -> float:
        c = self.cfg
        if not c.drift:
            return 0.0
        return (
            c.drift_amp1 * math.sin(2.0 * math.pi * t / c.drift_period1)
            + c.drift_amp2 * math.sin(2.0 * math.pi * t / c.drift_period2 + 1.3)
            + c.skew_ms_per_s * t / 1000.0
        )

    def _delay(self, t: float) -> float:
        c = self.cfg
        d = c.base_delay + self._drift(t)
        if c.jitter_sigma > 0.0:
            d += self.rng.gauss(0.0, c.jitter_sigma)
        return max(1.0, d)

    def _flip_state(self, t: float) -> None:
        c = self.cfg
        if self.bad:
            if self.rng.random() < c.p_bg:
                self.bad = False
                self._flush(t)
        elif self.rng.random() < c.p_gb:
            self.bad = True

    def _flush(self, t: float) -> None:
        """故障恢复：滞留的包在极短窗口内集中到达。"""
        if not self.held:
            return
        self.flushes += 1
        for i, seg in enumerate(self.held):
            self.sim.schedule(t + i * self.cfg.flush_spacing, 0, "arrival", seg)
        self.held.clear()

    def send(self, seg: Segment, t: float) -> None:
        c = self.cfg
        if c.loss:
            self._flip_state(t)
        if self.bad:
            if self.rng.random() < c.drop_in_bad:
                self.dropped += 1
                return
            if c.hold_and_flush:
                self.held.append(seg)
                self.held_total += 1
                return
        elif c.loss and self.rng.random() < c.drop_in_good:
            self.dropped += 1
            return
        self.sim.schedule(t + self._delay(t), 0, "arrival", seg)
