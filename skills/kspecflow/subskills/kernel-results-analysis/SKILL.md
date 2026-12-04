---
name: kernel-results-analysis
description: Reconcile target-bound results, experience comparisons and complete optimization costs. Execute the reporting stage dispatched by kspecflow and return traceable reports.
---

# 实验结果、经验贡献与成本

由主入口 `$kspecflow` 调度，按阶段表完成获派动作并返回证据。主控通过控制器登记接纳、状态转换及冻结。[交接信封](../../references/interfaces.md#主控交接信封)统一任务、阶段、目标、父版本及证据字段。

从[总控](../../SKILL.md)读取任务清单、冻结提交、测量收据、经验快照和成本账本。输出逐目标对照、总体结果、实际支持范围和可追溯的成本。

## 阶段交接

| 项目 | 本阶段要求 |
|---|---|
| 输入 | 主控交接身份，以及任务分母、冻结提交、允许读取的阶段收据、经验快照、统计政策和成本账本 |
| 动作 | 核对分母及绑定，重算逐目标与总体结果，生成匹配比较、支持范围和成本报告 |
| 验收 | 数值可追溯，失败与缺失保留，计时和 token 口径明确，经验或平台结论符合实际证据 |
| 返回字段 | `report_artifacts`、`target_results`、`aggregates`、`failure_counts`、`experience_effects`、`platform_support`、`wall_time`、`usage`、`unresolved` |

本阶段提供进度及终态报告材料，是否结束任务以及报告发布由主控决定。

## 结果汇总

1. 核对全部登记目标、权重及 A 收据，验证源码、配置、平台和计时范围一致。
2. 每个目标列出结构摘要、命中分支、基线及候选时延、配对加速比、区间、正确性和后备。
3. 分别汇总已知目标、未见结构、来源类型及实际 Prefill／Decode 等登记分组。
4. 保存登记数、正确数、有效配对数、失败、缺失、后备和未达标数。
5. 报告中位数、加权几何均值及达到任务政策的目标数，标明有效样本范围。
6. 根据本次比较设计解释经验迁移效果，并给出优化成本及局限。

统计与消融细节见[比较和成本手册](references/comparison-and-costs.md)。

## 进度与完成

每 900 秒输出目标、当前版本、配置进度、排队状态、已接纳分支、失败、累计时间及下一项动作。结束报告分别说明流程完成、正确性、性能达标、经验迁移和平台支持。

示例的 CPU、CUDA 和 DCU 结果各自保存物理设备与工具链。CPU 控制测试、编译成功、实际设备执行、性能测量和最终独立验收具有各自状态。

## 交付

提供机器可读 JSON 及可直接阅读的表格报告，关联原始工件。活动展示可用同一记录生成逐目标表、成本表和跨平台支持矩阵。公开结果只引用实际完成的测量和验证。
