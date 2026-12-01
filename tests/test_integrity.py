"""完整性验证：延迟（缓冲）不足时，不完整帧绝不能被记为成功。

可直接运行：python3 tests/test_integrity.py
也可被 pytest 收集。
"""
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from pointwise import (  # noqa: E402
    AdaptivePolicy, ChannelConfig, FixedPolicy, RetxConfig, StreamConfig,
    audit_delivery, run_simulation,
)

FULL = ChannelConfig()                                  # 漂移+丢包+恢复集中到达
TINY = StreamConfig(frames=600, keyframe_every=60)      # 测试用小码流，跑得快
RC = RetxConfig()


def _run(policy, cc=FULL, seed=7, sc=TINY):
    return run_simulation(sc, cc, RC, policy, seed, policy_name=policy.name)


def _aggregate_retx(make_policy, seeds=(7, 13, 21)):
    """跨多种子聚合重传统计，避免小样本噪声。make_policy 为策略工厂（每次需全新实例）。"""
    total = useless = 0
    for s in seeds:
        m = _run(make_policy(), seed=s).metrics
        total += m.retx_total
        useless += m.retx_useless
    return total, useless


def _audit(res, sc=TINY):
    return audit_delivery(sc.frames, sc.segments_per_frame, sc.keyframe_every,
                          res.arrival_log, res.playout_t)


def test_incomplete_frames_never_counted_as_delivered():
    """缓冲严重不足（D=5ms）：大量帧在截止时缺片段，必须全部计为失败。"""
    res = _run(FixedPolicy(5.0), seed=7)
    m = res.metrics
    # 1) 独立复核与接收端交付集合完全相等
    ok = _audit(res)
    assert ok == res.delivered_ids, "交付集合与独立复核不一致：存在注水或漏计"
    # 2) 每个帧非交付即死亡，无第三种状态
    assert len(res.delivered_ids) + len(res.dead) == TINY.frames
    assert not (res.delivered_ids & set(res.dead))
    # 3) 逐帧核对：任何交付的帧，其全部片段都在截止前到达（直接验证"不拿不完整帧当成功"）
    first_arrival = {}
    for seq, t in res.arrival_log:  # 日志按时间有序，保留每个片段的最早到达
        slot = first_arrival.setdefault(seq // TINY.segments_per_frame, {})
        slot.setdefault(seq % TINY.segments_per_frame, t)
    for f in res.delivered_ids:
        got = first_arrival.get(f, {})
        assert len(got) == TINY.segments_per_frame, f"帧 {f} 缺片段却被交付"
        assert all(t <= res.playout_t[f] + 1e-9 for t in got.values()), f"帧 {f} 超时却被交付"
    # 4) 缓冲不足确实造成了大量不完整死亡帧（场景是有效的）
    assert m.incomplete > 0
    assert m.delivery_ratio < 0.9


def test_audit_has_teeth():
    """复核器本身必须有鉴别力：人为注水一个不完整帧，必须被识破。"""
    sc = StreamConfig(frames=1, segments_per_frame=4, keyframe_every=60)
    arrival_log = [(0, 10.0), (1, 10.5), (2, 11.0)]   # 片段 3 缺失
    playout_t = {0: 50.0}
    ok = audit_delivery(1, 4, 60, arrival_log, playout_t)
    assert ok == set(), "复核器把不完整帧当成了成功"
    inflated = {0}
    assert ok != inflated, "复核器无法识别注水交付"
    # 晚到的片段同样不能算数
    late_log = [(0, 10.0), (1, 10.5), (2, 11.0), (3, 60.0)]  # 片段3在截止后到达
    assert audit_delivery(1, 4, 60, late_log, playout_t) == set()


def test_useless_retx_accounting():
    """无用重传统计：守恒、非负；缓冲越不足，重传错过截止的比例越高。"""
    for res in (_run(FixedPolicy(40.0), seed=13), _run(FixedPolicy(200.0), seed=13)):
        m = res.metrics
        assert m.retx_total > 0, "有损场景应触发重传"
        assert 0 <= m.retx_useless <= m.retx_total
    t40, u40 = _aggregate_retx(lambda: FixedPolicy(40.0))
    t200, u200 = _aggregate_retx(lambda: FixedPolicy(200.0))
    assert t40 > 0 and t200 > 0
    # 小缓冲：重传还在路上帧就已死亡，几乎全部作废
    assert u40 / t40 > 0.5
    # 大缓冲：重传大多能在截止前救回帧
    assert u200 / t200 < 0.5
    assert u200 / t200 < u40 / t40


def test_adaptive_outperforms_small_fixed_under_bursts():
    """自适应策略：交付率高于小固定缓冲，缓冲在压力下长大、平稳后回落，
    且重传的无用占比更低（小缓冲下重传几乎必然赶不上截止）。"""
    fixed = _run(FixedPolicy(40.0), seed=21)
    adap = _run(AdaptivePolicy(), seed=21)
    assert adap.metrics.delivery_ratio > fixed.metrics.delivery_ratio
    assert adap.metrics.d_max > 100.0, "压力下缓冲应上调"
    assert adap.d_log[-1] < adap.metrics.d_max, "平稳后缓冲应回落"
    t_f, u_f = _aggregate_retx(lambda: FixedPolicy(40.0))
    t_a, u_a = _aggregate_retx(AdaptivePolicy)
    assert u_a / t_a < u_f / t_f, "自适应的重传无用占比应低于小固定缓冲"
    # 两种策略的交付集合都必须通过独立复核
    assert _audit(fixed) == fixed.delivered_ids
    assert _audit(adap) == adap.delivered_ids


def test_dependency_chain_enforced():
    """帧依赖：前一帧未交付时，后继帧即使完整也不能交付（直到关键帧重置）。"""
    res = _run(FixedPolicy(40.0), seed=33)
    for f, reason in res.dead.items():
        if reason != "incomplete":
            continue
        nxt = f + 1
        while nxt in res.dead and res.dead[nxt] == "blocked":
            assert nxt % TINY.keyframe_every != 0, "关键帧不应被依赖阻塞"
            nxt += 1
    # 交付集合里不存在"前帧死亡但本帧交付"的非关键帧
    for f in res.delivered_ids:
        if f % TINY.keyframe_every != 0 and f > 0:
            assert (f - 1) in res.delivered_ids


ALL_TESTS = [v for k, v in sorted(globals().items()) if k.startswith("test_")]

if __name__ == "__main__":
    failed = 0
    for fn in ALL_TESTS:
        try:
            fn()
            print(f"PASS {fn.__name__}")
        except AssertionError as e:
            failed += 1
            print(f"FAIL {fn.__name__}: {e}")
    sys.exit(1 if failed else 0)
