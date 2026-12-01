"""配置与基本数据结构。时间单位统一为毫秒 (float)。"""
from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class StreamConfig:
    """码流结构：帧被切成等长片段，帧间存在解码依赖（周期性关键帧重置依赖链）。"""
    frames: int = 1800                 # 60 s @ 30 fps
    frame_interval: float = 1000.0 / 30.0
    segments_per_frame: int = 4
    seg_spacing: float = 0.5           # 同一帧内相邻片段的发送间隔
    keyframe_every: int = 60           # 每 60 帧一个关键帧（无依赖）


@dataclass(frozen=True)
class ChannelConfig:
    """信道损伤：计时漂移 + 成段丢包 + 恢复后集中到达。"""
    base_delay: float = 20.0
    jitter_sigma: float = 3.0
    # —— 计时漂移：两个不同周期的慢漂 + 微小时钟偏移 ——
    drift: bool = True
    drift_amp1: float = 12.0
    drift_period1: float = 8000.0
    drift_amp2: float = 5.0
    drift_period2: float = 2300.0
    skew_ms_per_s: float = 0.05        # 50ppm 时钟偏移
    # —— 成段丢包：Gilbert-Elliott 两态模型 ——
    loss: bool = True
    p_gb: float = 0.002                # 好->坏 转移概率（平均每 500 包一次故障）
    p_bg: float = 0.04                 # 坏->好 转移概率（平均故障长度 25 包 ≈ 208ms）
    drop_in_bad: float = 0.75          # 故障期内丢弃概率
    drop_in_good: float = 0.0005
    # —— 恢复后集中到达：故障期未丢弃的包被滞留，恢复瞬间成批泄放 ——
    hold_and_flush: bool = True
    flush_spacing: float = 0.2


@dataclass(frozen=True)
class RetxConfig:
    """重传（NACK）机制参数。"""
    feedback_delay: float = 10.0       # NACK 回程时延
    nack_cooldown: float = 60.0        # 同一片段重传请求的基础间隔（覆盖重传往返）
    nack_backoff: float = 1.5          # 持续丢失时请求间隔的退避倍率
    nack_max_window: float = 300.0     # 退避上限
    scan_back: int = 16                # 到达时向前扫描缺口的长度


@dataclass(frozen=True)
class Segment:
    seq: int                           # 全局序号 = frame * S + idx
    frame: int
    idx: int                           # 帧内序号
    send_time: float                   # 实际发送时刻（重传时为重发时刻）
    frame_ts: float                    # 所属帧的采集时间戳（不随重传改变）
    is_retx: bool = False
