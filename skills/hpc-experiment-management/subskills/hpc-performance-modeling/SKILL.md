---
name: hpc-performance-modeling
description: Build, validate or audit execution-cost models as the internal modeling stage dispatched by hpc-experiment-management. Analyze branch execution graphs, calibration domains, candidate ranking and validated reversible pruning when requested by the experiment.
---

# 执行成本与性能建模

由主入口 `$hpc-experiment-management` 在实验需要成本分析、预测或剪枝研究时调度。分析目标结构实际命中的路径和配置，输出可以核证的成本、资源限制和竞争假设。模型证据与实测证据分别保存；可委派同一模型配置的子 agent 核对采集、执行图或校准域。

## 主控交接

| 项目 | 要求 |
|---|---|
| 输入 | `task_id`、阶段、目标结构、父版本及实际配置、后端与物理设备、计时范围、已有观测和模型、获派问题及输出目录 |
| 动作 | 绑定执行图，复核已有模型或执行获派校准，验证有效域与不确定性，生成诊断、排序或准入审计 |
| 验收 | 单位、范围及证据来源一致，行动前预测已冻结，支持域与未知项明确，暂缓决策具有登记的准入、探索、审计及撤销依据 |
| 返回 | `execution_graph`、`model_binding`、`support_domain`、`validation_results`、`predictions`、`decision_evidence`、`costs`、`unresolved`、`suggested_next_action` |

完成后返回主控，由主控选择后续测量并登记实验阶段。普通实验可直接使用实测结果与分析流程；模型构建及硬件校准按当前任务需要安排。

新设备或 ISA 使用独立环境和模型身份，校准单位、组件和上下文符合实际后端。运行前估计沿用已验证的本机支持域，跨架构只迁移观察和待检验的机制。使用[平台证据模板](references/platform-record.yaml)登记实际架构、构建路径、运行后端和探针。

## 操作步骤

1. 绑定目标、源码、真实配置、后端、设备、计时范围及模型。分开记录源代码、编译器、实际 Profile 和时延来源。
2. 绘制当前执行图，含 CTA 分解、有效计算与掩码、访存、寄存器/共享内存、同步、阶段依赖、真实主机与辅助成本。共享组件各自匹配工作单位和约束。
3. 校准需要的新组件或复核已登记的相容证据。用独立样本核对覆盖、误差与排序。记录未知项、超域以及适合区分竞争解释的下一测量。
4. 候选实测前保存预测和使用依据。缺独立准入时仅建议优先级。正式暂缓依赖已登记的环境与支持域、风险、探索、审计和撤销规则。实际少测与全池影子判断分别登记。
5. 移交能够验证的机制、原合法池、待测配置和优先级。之后用同范围观测更新诊断。用于接纳的时延和正确性来自真实运行。

[分支成本、校准和剪枝手册](references/cost-model-and-pruning.md)描述证据来源、资源与时延的关系、联合服务、准入门槛和审计。输出绑定执行图、支持域、预测及决策收据。
