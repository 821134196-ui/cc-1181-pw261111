"""接收端：抖动缓冲 + 两种缓冲策略（固定 / 按迟到分布自适应）+ NACK 重传请求。"""
from __future__ import annotations

import math
from collections import deque


def percentile(sorted_vals, pct: float) -> float:
    """sorted_vals 已升序；最近秩方法。"""
    if not sorted_vals:
        return 0.0
    k = math.ceil(pct / 100.0 * len(sorted_vals)) - 1
    return sorted_vals[max(0, min(len(sorted_vals) - 1, k))]


class FixedPolicy:
    """固定缓冲长度。"""
    name = "fixed"

    def __init__(self, buffer_ms: float):
        self.D = buffer_ms

    def buffer(self) -> float:
        return self.D

    def observe(self, lateness: float) -> None:
        pass

    def on_playout(self, complete: bool) -> None:
        pass


class AdaptivePolicy:
    """按迟到分布调节：跟踪到达时延（相对最小估计）的高分位数，留余量；
    帧在截止时仍不完整则快速上调，平稳期缓慢回落。

    下限 d_min 的取值原则：必须覆盖"重传生还窗口"（NACK 回程 + 重传前向时延），
    否则丢包时重传必然赶不上截止，重传机制形同虚设。"""

    name = "adaptive"

    def __init__(self, d_min: float = 60.0, d_max: float = 250.0, d_init: float = 60.0,
                 margin: float = 8.0, window: int = 240, pct: float = 98.0,
                 bump: float = 60.0, decay: float = 0.99):
        self.D = d_init
        self.d_min, self.d_max = d_min, d_max
        self.margin, self.pct = margin, pct
        self.bump, self.decay = bump, decay
        self.samples: deque[float] = deque(maxlen=window)

    def buffer(self) -> float:
        return self.D

    def observe(self, lateness: float) -> None:
        self.samples.append(lateness)

    def on_playout(self, complete: bool) -> None:
        if not complete:
            # 缓冲不足的直接证据：快升
            self.D = min(self.D + self.bump, self.d_max)
            return
        if not self.samples:
            return
        target = percentile(sorted(self.samples), self.pct) + self.margin
        target = min(max(target, self.d_min), self.d_max)
        if target > self.D:
            self.D = target                      # 快升
        else:
            self.D = max(target, self.D * self.decay)  # 慢降


class Receiver:
    def __init__(self, sim, stream_cfg, retx_cfg, policy, n_frames: int):
        self.sim = sim
        self.sc = stream_cfg
        self.rc = retx_cfg
        self.policy = policy
        self.n_frames = n_frames
        self.S = stream_cfg.segments_per_frame

        self.received: dict[int, float] = {}       # seq -> 到达时刻（首份拷贝）
        self.first_arrival: dict[int, float] = {}  # frame -> 首个片段到达时刻
        self.playout_t: dict[int, float] = {}      # frame -> 播放截止时刻
        self.delivered: dict[int, tuple] = {}      # frame -> (playout_t, wait, latency)
        self.dead: dict[int, str] = {}             # frame -> incomplete|blocked|late
        self.last_nack: dict[int, float] = {}      # seq -> 下次允许请求的时刻
        self.nack_attempts: dict[int, int] = {}    # seq -> 已请求次数（退避依据）
        self.min_est: float | None = None          # 最小时延估计（慢速上爬以跟踪偏移）
        self.cur_est: float | None = None        # 当前时延估计（EWMA，逾期判定用）
        self.jitter_est: float | None = None     # 时延偏差估计（EWMA of |d-cur|）
        self._ts_base: float | None = None       # 帧时间戳基准：frame_ts = base + f*interval

        self.retx_total = 0
        self.retx_useless = 0
        self.nacks_sent = 0
        self.late_segments = 0
        self.dup_segments = 0
        self.d_log: list[float] = []

    # ---------- 时间线 ----------

    def _fts(self, f: int) -> float:
        """帧 f 的采集时间戳（发送端严格周期，接收端用首个到达学习基准）。"""
        return self._ts_base + f * self.sc.frame_interval

    def _deadline_est(self, f: int) -> float | None:
        """帧 f 的播放截止：已调度取真实值，未调度按当前缓冲估计。"""
        if f in self.playout_t:
            return self.playout_t[f]
        if self._ts_base is None or self.min_est is None:
            return None
        return self._fts(f) + self.min_est + self.policy.buffer()

    # ---------- 帧判定 ----------

    def frame_complete(self, f: int) -> bool:
        base = f * self.S
        return all(base + i in self.received for i in range(self.S))

    # ---------- 事件 ----------

    def on_arrival(self, seg, t: float) -> None:
        f = seg.frame
        if self._ts_base is None:
            self._ts_base = seg.frame_ts - f * self.sc.frame_interval
        if seg.is_retx:
            self.retx_total += 1
            dl = self._deadline_est(f)
            # 无用重传：重复拷贝 / 帧已交付 / 帧已死亡 / 已错过播放截止
            if (seg.seq in self.received or f in self.delivered or f in self.dead
                    or (dl is not None and t > dl + 1e-9)):
                self.retx_useless += 1
                return
        elif seg.seq in self.received:
            self.dup_segments += 1
            return

        self.received[seg.seq] = t
        self.first_arrival.setdefault(f, t)
        self.nack_attempts.pop(seg.seq, None)      # 到达即重置退避

        d = t - seg.send_time
        self.min_est = d if self.min_est is None else min(self.min_est + 0.0005, d)
        if self.cur_est is None:
            self.cur_est, self.jitter_est = d, 0.0
        else:
            self.jitter_est = 0.95 * self.jitter_est + 0.05 * abs(d - self.cur_est)
            self.cur_est = 0.95 * self.cur_est + 0.05 * d
        self.policy.observe(d - self.min_est)

        if not self.playout_t:          # 首个到达锚定播放时刻表
            self._schedule(0, t)
        dl = self.playout_t.get(f)
        if dl is not None and t > dl + 1e-9:
            self.late_segments += 1
        self._nack_gaps(seg.seq, t)

    def on_playout(self, f: int, t: float) -> None:
        complete = self.frame_complete(f)
        dep_ok = (f % self.sc.keyframe_every == 0) or ((f - 1) in self.delivered)
        if complete and dep_ok:
            wait = t - self.first_arrival[f]
            latency = t - self._fts(f)
            self.delivered[f] = (t, wait, latency)
        else:
            self.dead[f] = "incomplete" if not complete else "blocked"
        self.policy.on_playout(complete)
        self.d_log.append(self.policy.buffer())
        self._schedule(f + 1, t)
        self._nack_scan(f, t)

    # ---------- 播放时刻表 ----------

    def _schedule(self, f: int, now: float) -> None:
        """为帧 f 安排播放截止。若其时刻槽已过去，直接判死（晚到无播放价值），
        级联检查后续帧，直到安排上一个未来事件。"""
        while f < self.n_frames and f not in self.playout_t and f not in self.dead:
            pt = self._fts(f) + (self.min_est or 0.0) + self.policy.buffer()
            if pt <= now + 1e-9:
                self.dead[f] = "late"
                f += 1
                continue
            if f > 0 and (f - 1) in self.playout_t:
                pt = max(pt, self.playout_t[f - 1] + 0.5 * self.sc.frame_interval)
            pt = max(pt, now + 0.05)
            self.playout_t[f] = pt
            self.sim.schedule(pt, 1, "playout", f)
            return

    # ---------- NACK ----------

    def _overdue(self, seq: int, t: float, margin: float) -> bool:
        """片段是否逾期：以其估计发送时刻 + 当前时延估计 + 余量为准。
        用当前时延（而非最小时延）判定，避免把漂移/乱序中仍在飞行的片段误报丢失。"""
        if self._ts_base is None or self.cur_est is None:
            return False
        fr, idx = divmod(seq, self.S)
        due = self._fts(fr) + idx * self.sc.seg_spacing + self.cur_est
        return t > due + margin

    def _maybe_nack(self, seq: int, t: float, urgent: bool) -> None:
        if seq in self.received:
            return
        fr, idx = divmod(seq, self.S)
        if fr >= self.n_frames or fr in self.delivered or fr in self.dead:
            return
        dl = self._deadline_est(fr)
        if dl is not None and t > dl + 1e-9:
            return                              # 截止已过，重传必然无用，不再请求
        if t < self.last_nack.get(seq, 0.0):
            return
        # 两条路径都要求逾期：缺口触发用乱序余量，周期扫描再加半个缓冲
        margin = 3.0 * (self.jitter_est or 0.0) + 2.0
        if not urgent:
            margin += 0.5 * self.policy.buffer()
        if not self._overdue(seq, t, margin):
            return
        att = self.nack_attempts.get(seq, 0)
        window = min(self.rc.nack_cooldown * (self.rc.nack_backoff ** att),
                     self.rc.nack_max_window)
        self.last_nack[seq] = t + window
        self.nack_attempts[seq] = att + 1
        self.nacks_sent += 1
        self.sim.schedule(t + self.rc.feedback_delay, 0, "nack", seq)

    def _nack_gaps(self, arrived_seq: int, t: float) -> None:
        """缺口触发：更晚的片段已到，缺失片段视为逾期（主路径）。"""
        lo = max(0, arrived_seq - self.rc.scan_back)
        for j in range(lo, arrived_seq):
            self._maybe_nack(j, t, urgent=True)

    def _nack_scan(self, played_frame: int, t: float) -> None:
        """播放时周期性扫描近处帧的缺口（兜底路径，需过逾期门限）。"""
        hi = min(self.n_frames, played_frame + 3)
        for g in range(played_frame, hi):
            for i in range(self.S):
                self._maybe_nack(g * self.S + i, t, urgent=False)
