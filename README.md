# pointwise-delivery：本地收发器缓冲策略对照实验

模拟本地收发器在"低延迟"与"完整帧"之间选择缓冲长度的问题：

- 码流：帧被切成等长片段发送，帧间存在解码依赖（周期性关键帧重置依赖链）；
- 信道损伤：**计时漂移**（双周期慢漂 + 时钟偏移 + 抖动）、**成段丢包**
  （Gilbert-Elliott 两态模型）、**恢复后集中到达**（故障期滞留包在恢复瞬间成批泄放）；
- 接收端：抖动缓冲 + NACK 重传请求（缺口触发 + 周期扫描，逾期判定基于当前时延
  估计，请求带退避）；晚到片段无播放价值——截止已过的帧直接判死，绝不交付；
- 策略对照：固定缓冲（40/70/120ms） vs 按迟到分布调节（跟踪到达时延 p98 + 余量，
  下限覆盖重传生还窗口，帧死亡时快升、平稳期慢降）。

## 运行

```bash
python3 -m pointwise.experiment   # 对照实验，输出并写入 results/comparison.md
python3 tests/test_integrity.py   # 完整性验证（无需 pytest）
```

## 完整性验证（不拿不完整帧当成功）

每次运行都用独立复核器 `pointwise/audit.py` 从原始到达日志重新推导"真正应交付"
的帧集合（完整 + 按时 + 依赖满足），与接收端上报的交付集合逐一比对；
`tests/test_integrity.py` 另含：缓冲不足（D=5ms）时缺片段帧全部计入死亡帧、
复核器鉴别力（人为注水必被识破）、依赖链约束、无用重传统计守恒等专项断言。

## 目录

- `pointwise/model.py` — 配置与数据结构
- `pointwise/channel.py` — 损伤信道
- `pointwise/receiver.py` — 接收端与两种缓冲策略
- `pointwise/sim.py` — 离散事件仿真与指标汇总
- `pointwise/audit.py` — 独立复核器
- `pointwise/experiment.py` — 场景定义与对照报告
- `tests/test_integrity.py` — 完整性验证
