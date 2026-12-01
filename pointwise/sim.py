"""离散事件仿真内核：发送端、事件循环、指标汇总。"""
from __future__ import annotations

import heapq
import itertools
import random
from dataclasses import dataclass, field

from .channel import Channel
from .model import ChannelConfig, RetxConfig, Segment, StreamConfig
from .receiver import Receiver, percentile


class Sim:
    """事件堆：(time, priority, counter, kind, payload)。priority 保证同一时刻
    arrival(0) 先于 playout(1) 处理——恰好在截止时刻到达的片段算"及时"。"""

    def __init__(self):
        self.now = 0.0
        self._pq: list[tuple] = []
        self._ctr = itertools.count()

    def schedule(self, t: float, prio: int, kind: str, payload) -> None:
        heapq.heappush(self._pq, (t, prio, next(self._ctr), kind, payload))

    def pop(self):
        return heapq.heappop(self._pq)

    def __bool__(self):
        return bool(self._pq)


class Sender:
    def __init__(self, sim: Sim, sc: StreamConfig, channel: Channel):
        self.sim, self.sc, self.channel = sim, sc, channel
        self.segments: dict[int, Segment] = {}

    def start(self, n_frames: int) -> None:
        for f in range(n_frames):
            fts = f * self.sc.frame_interval
            for i in range(self.sc.segments_per_frame):
                seg = Segment(seq=f * self.sc.segments_per_frame + i, frame=f, idx=i,
                              send_time=fts + i * self.sc.seg_spacing, frame_ts=fts)
                self.segments[seg.seq] = seg
                self.sim.schedule(seg.send_time, 0, "send", seg)

    def on_send(self, seg: Segment, t: float) -> None:
        self.channel.send(seg, t)

    def on_nack(self, seq: int, t: float) -> None:
        orig = self.segments.get(seq)
        if orig is None:
            return
        self.channel.send(Segment(seq=orig.seq, frame=orig.frame, idx=orig.idx,
                                  send_time=t, frame_ts=orig.frame_ts, is_retx=True), t)


@dataclass
class Metrics:
    policy: str
    scenario: str
    frames: int
    delivered: int
    incomplete: int
    blocked: int
    late: int
    wait_mean: float
    wait_p95: float
    lat_mean: float
    lat_p95: float
    retx_total: int
    retx_useless: int
    nacks_sent: int
    late_segments: int
    d_mean: float
    d_max: float
    dropped: int
    held: int
    audit_ok: bool = False

    @property
    def delivery_ratio(self) -> float:
        return self.delivered / self.frames if self.frames else 0.0

    @property
    def useless_ratio(self) -> float:
        return self.retx_useless / self.retx_total if self.retx_total else 0.0


@dataclass
class RunResult:
    metrics: Metrics
    delivered_ids: set
    dead: dict
    playout_t: dict
    arrival_log: list           # [(seq, t)] 所有到达事件（地面真值，供独立复核）
    d_log: list


def run_simulation(sc: StreamConfig, cc: ChannelConfig, rc: RetxConfig,
                   policy, seed: int, scenario: str = "", policy_name: str = "") -> RunResult:
    sim = Sim()
    rng = random.Random(seed)
    channel = Channel(cc, sim, rng)
    sender = Sender(sim, sc, channel)
    receiver = Receiver(sim, sc, rc, policy, sc.frames)
    arrival_log: list[tuple] = []

    sender.start(sc.frames)
    t_end = sc.frames * sc.frame_interval + 3000.0
    while sim:
        t, _, _, kind, payload = sim.pop()
        if t > t_end:
            break
        sim.now = t
        if kind == "send":
            sender.on_send(payload, t)
        elif kind == "arrival":
            arrival_log.append((payload.seq, t))
            receiver.on_arrival(payload, t)
        elif kind == "playout":
            receiver.on_playout(payload, t)
        elif kind == "nack":
            sender.on_nack(payload, t)

    # 收尾：没有任何播放时刻的帧（理论上不发生）记为未调度，绝不计入交付
    for f in range(sc.frames):
        if f not in receiver.delivered and f not in receiver.dead:
            receiver.dead[f] = "unscheduled"

    waits = [v[1] for v in receiver.delivered.values()]
    lats = [v[2] for v in receiver.delivered.values()]
    incomplete = sum(1 for r in receiver.dead.values() if r == "incomplete")
    blocked = sum(1 for r in receiver.dead.values() if r == "blocked")
    late = sum(1 for r in receiver.dead.values() if r in ("late", "unscheduled"))
    m = Metrics(
        policy=policy_name or policy.name, scenario=scenario, frames=sc.frames,
        delivered=len(receiver.delivered), incomplete=incomplete, blocked=blocked,
        late=late,
        wait_mean=sum(waits) / len(waits) if waits else 0.0,
        wait_p95=percentile(sorted(waits), 95) if waits else 0.0,
        lat_mean=sum(lats) / len(lats) if lats else 0.0,
        lat_p95=percentile(sorted(lats), 95) if lats else 0.0,
        retx_total=receiver.retx_total, retx_useless=receiver.retx_useless,
        nacks_sent=receiver.nacks_sent, late_segments=receiver.late_segments,
        d_mean=sum(receiver.d_log) / len(receiver.d_log) if receiver.d_log else 0.0,
        d_max=max(receiver.d_log) if receiver.d_log else 0.0,
        dropped=channel.dropped, held=channel.held_total,
    )
    return RunResult(metrics=m, delivered_ids=set(receiver.delivered), dead=dict(receiver.dead),
                     playout_t=dict(receiver.playout_t), arrival_log=arrival_log,
                     d_log=list(receiver.d_log))
