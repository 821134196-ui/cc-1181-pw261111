"""对照实验：固定缓冲 vs 按迟到分布自适应，在三种损伤场景下比较。

运行：python3 -m pointwise.experiment
"""
from __future__ import annotations

import os

from .audit import audit_delivery
from .model import ChannelConfig, RetxConfig, StreamConfig
from .receiver import AdaptivePolicy, FixedPolicy
from .sim import RunResult, run_simulation

SC = StreamConfig()
RC = RetxConfig()
SEEDS = (11, 22, 33)

SCENARIOS = {
    "S1 仅计时漂移": ChannelConfig(loss=False, hold_and_flush=False),
    "S2 漂移+成段丢包": ChannelConfig(hold_and_flush=False),
    "S3 漂移+丢包+恢复集中到达": ChannelConfig(),
}

POLICIES = {
    "固定 40ms": lambda: FixedPolicy(40.0),
    "固定 70ms": lambda: FixedPolicy(70.0),
    "固定 120ms": lambda: FixedPolicy(120.0),
    "自适应(p98)": lambda: AdaptivePolicy(),
}


def run_one(scenario_name: str, cc: ChannelConfig, policy_name: str, seed: int) -> RunResult:
    res = run_simulation(SC, cc, RC, POLICIES[policy_name](), seed,
                         scenario=scenario_name, policy_name=policy_name)
    # 每次运行都做独立复核：交付集合必须与原始到达日志推导一致
    ok = audit_delivery(SC.frames, SC.segments_per_frame, SC.keyframe_every,
                        res.arrival_log, res.playout_t)
    res.metrics.audit_ok = (ok == res.delivered_ids)
    return res


def aggregate(results: list[RunResult]):
    """跨种子取均值；audit_ok 要求全部通过。"""
    ms = [r.metrics for r in results]
    n = len(ms)

    def avg(f):
        return sum(f(m) for m in ms) / n

    return {
        "delivered": avg(lambda m: m.delivered),
        "delivery_ratio": avg(lambda m: m.delivery_ratio),
        "incomplete": avg(lambda m: m.incomplete),
        "blocked": avg(lambda m: m.blocked),
        "late": avg(lambda m: m.late),
        "wait_mean": avg(lambda m: m.wait_mean),
        "wait_p95": avg(lambda m: m.wait_p95),
        "lat_mean": avg(lambda m: m.lat_mean),
        "retx_total": avg(lambda m: m.retx_total),
        "retx_useless": avg(lambda m: m.retx_useless),
        "useless_ratio": avg(lambda m: m.useless_ratio),
        "d_mean": avg(lambda m: m.d_mean),
        "d_max": avg(lambda m: m.d_max),
        "audit_ok": all(m.audit_ok for m in ms),
    }


def main() -> str:
    lines = []
    out = lines.append
    out("# 缓冲策略对照实验报告")
    out("")
    out(f"码流：{SC.frames} 帧 @30fps，每帧 {SC.segments_per_frame} 片段，"
        f"关键帧间隔 {SC.keyframe_every} 帧；种子 {list(SEEDS)} 取均值。")
    out("交付判定：帧完整（全部片段在播放截止前到达）且依赖链满足；"
        "每次运行均经独立复核器从原始到达日志重新推导验证。")
    out("")
    all_ok = True
    for sc_name, cc in SCENARIOS.items():
        out(f"## {sc_name}")
        out("")
        out("| 策略 | 交付帧 | 交付率 | 等待均值ms | 等待p95ms | 端到端ms | "
            "重传总数 | 无用重传 | 无用占比 | 不完整帧 | 依赖阻塞 | 过晚帧 | 缓冲D均值/峰值 | 复核 |")
        out("|---|---|---|---|---|---|---|---|---|---|---|---|---|---|")
        for p_name in POLICIES:
            results = [run_one(sc_name, cc, p_name, s) for s in SEEDS]
            a = aggregate(results)
            all_ok &= a["audit_ok"]
            out(f"| {p_name} | {a['delivered']:.0f}/{SC.frames} "
                f"| {a['delivery_ratio'] * 100:.1f}% "
                f"| {a['wait_mean']:.1f} | {a['wait_p95']:.1f} | {a['lat_mean']:.1f} "
                f"| {a['retx_total']:.0f} | {a['retx_useless']:.0f} "
                f"| {a['useless_ratio'] * 100:.1f}% "
                f"| {a['incomplete']:.0f} | {a['blocked']:.0f} | {a['late']:.0f} "
                f"| {a['d_mean']:.0f}/{a['d_max']:.0f} "
                f"| {'✅' if a['audit_ok'] else '❌'} |")
        out("")
    out("## 完整性校验")
    out("")
    out(f"- 独立复核（交付集合 == 原始日志重推导集合）：**{'全部通过' if all_ok else '存在失败'}**")
    out("- 专项验证见 `tests/test_integrity.py`：缓冲不足（D=5ms）时，"
        "缺片段的帧一律计入死亡帧，交付集合与复核集合完全相等，不存在拿不完整帧当成功。")

    report = "\n".join(lines)
    print(report)
    os.makedirs("results", exist_ok=True)
    with open(os.path.join("results", "comparison.md"), "w", encoding="utf-8") as fh:
        fh.write(report + "\n")
    return report


if __name__ == "__main__":
    main()
