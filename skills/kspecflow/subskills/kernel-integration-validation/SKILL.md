---
name: kernel-integration-validation
description: Integrate one callable, validate guards and final configurations, and collect independent acceptance results. Execute the integration or acceptance stage dispatched by kspecflow.
---

# 统一入口、分派回归与独立验收

由主入口 `$kspecflow` 调度，按阶段表完成获派动作并返回证据。主控通过控制器登记接纳、状态转换及冻结。[交接信封](../../references/interfaces.md#主控交接信封)统一任务、阶段、目标、父版本及证据字段。

全部目标关闭后，从[总控](../../SKILL.md)接收保留分支、实际配置、守卫、后备和独立复测，集成为一个完整 callable，并交付最终配置映射和全目标验收记录。

## 阶段交接

| 项目 | 本阶段要求 |
|---|---|
| 输入 | 主控交接身份，以及已接受分支、精确配置、守卫及依赖、后备、受影响目标和已冻结的 A 请求 |
| 动作 | 生成或核对统一入口，回归守卫与依赖，执行主控获派的联合配置检查和独立验收 |
| 验收 | 可达分支及后备满足契约，完整入口包含辅助开销，最终配置一致，A 保留全目标分母及一次性身份 |
| 返回字段 | `entry_artifacts`、`entry_revision`、`affected_targets`、`guard_checks`、`integration_replay`、`configuration_checks`、`acceptance_results`、`costs`、`unresolved` |

主控调度最终 T 并冻结提交，本阶段使用交接的冻结身份执行 A 后返回结果，验收状态由主控确认。

## 集成步骤

1. 收集分支的源码及完整依赖，按合法运行时条件构造分派。
2. 核对守卫的命中、排斥、重叠优先级和边界。共享代码、缓冲及元数据缓存列出消费者。
3. 汇总 O 阶段保存的依赖影响及回归清单，核对全部登记目标的可达路径。
4. 使用实际统一入口验证全部目标、边界、后备和动态结构变化，计入分派及必要辅助成本。
5. 将已验证入口交回主控，由主控调用[调参 Skill](../kernel-parameter-tuning/SKILL.md)完成最终 T。
6. 接收主控交接的 O／T 参数确认及联合路由配置，检查后返回冻结资格材料，由主控冻结源码、配置、依赖及环境。
7. 主控交接冻结的独立 A 请求后，覆盖全部登记目标并返回正确性、性能、命中、后备和失败。

详细检查使用[集成与 A 手册](references/integration-and-acceptance.md)。

## 可调用交付

统一入口接收用户契约规定的输入，内部识别结构并选择分支。必要的扫描、分配、pack、主计算和合并均进入实际执行。输出满足同一契约。

兼容现有库 API 时，逐项核对参数、输出对象、预分配、dtype、布局、stream、图捕获和错误行为。目标子域使用已验证专用路径，其余合法输入进入明确的正确后备。

## 返回主控

返回入口版本、完整配置、已检查目标、依赖影响范围及冻结摘要。A 报告保留原目标分母，分别给出完成、正确、达标、后备和失败。需要依据 A 修改时登记新开发身份。
