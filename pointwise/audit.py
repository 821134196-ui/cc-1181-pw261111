"""独立复核器：不经过接收端账本，直接从原始到达日志 + 播放时刻表
重新推导"哪些帧完整且按时且依赖满足"，用于验证交付集合没有注水。"""
from __future__ import annotations


def audit_delivery(n_frames: int, segments_per_frame: int, keyframe_every: int,
                   arrival_log: list, playout_t: dict) -> set:
    """返回"真正应交付"的帧集合。判定三条件，缺一不可：
    1) 完整：帧的全部片段都在播放截止前到达；
    2) 按时：以播放时刻表为准；
    3) 依赖：是关键帧，或前一帧也在集合内。
    """
    by_frame: dict[int, dict[int, float]] = {}
    for seq, t in arrival_log:
        f, i = divmod(seq, segments_per_frame)
        slot = by_frame.setdefault(f, {})
        if i not in slot or t < slot[i]:
            slot[i] = t

    ok: set[int] = set()
    for f in range(n_frames):
        pt = playout_t.get(f)
        if pt is None:
            continue
        arr = by_frame.get(f, {})
        complete = len(arr) == segments_per_frame and all(t <= pt + 1e-9 for t in arr.values())
        dep_ok = (f % keyframe_every == 0) or ((f - 1) in ok)
        if complete and dep_ok:
            ok.add(f)
    return ok
