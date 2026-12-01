"""pointwise：本地收发器缓冲策略对照实验。

帧被切成片段传输，帧间有解码依赖；信道引入计时漂移、成段丢包、
恢复后集中到达；接收端在"低延迟"与"完整帧"之间选择缓冲长度。
"""
from .audit import audit_delivery
from .model import ChannelConfig, RetxConfig, Segment, StreamConfig
from .receiver import AdaptivePolicy, FixedPolicy
from .sim import Metrics, RunResult, run_simulation

__all__ = [
    "AdaptivePolicy", "ChannelConfig", "FixedPolicy", "Metrics", "RetxConfig",
    "RunResult", "Segment", "StreamConfig", "audit_delivery", "run_simulation",
]
