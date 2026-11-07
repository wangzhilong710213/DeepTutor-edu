"""IAE — Intelligent Attribution Engine（五层智能学科归因引擎）。

五层结构：

* Layer 0 :layer0_quality: — 信号质量评估（动态权重）
* Layer 1 :layer1_signals: — 五路信号并行提取（50ms 预算内）
* Layer 2 :layer2_fusion:  — 条件融合（KB 主导 / 平等投票）
* Layer 3 :layer3_decision: — 三路决策（auto_tag/confirm/multi_label）
* Layer 4 :layer4_evolution: — 自进化（教师反馈闭环）

IAE 是教师/家长数据的**唯一学科裁判**（铁律②）：所有学情数据必须携带
``{subject_id, confidence, method}``。统一入口见 :mod:`deeptutor.edu.iae.engine`。
"""
