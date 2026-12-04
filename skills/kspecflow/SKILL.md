---
name: kspecflow
description: Orchestrate experience-driven kernel specialization from operator and platform setup through per-version tuning, unified dispatch and independent acceptance. Use KSpecFlow as the main entry point; it routes work to eight internal subskills and a resumable controller.
---

# KSpecFlow：核函数特化优化总控

用户调用 `$kspecflow` 后，主模型按下表调度内部子 Skill，汇合交付并推进控制器。研究、分析、实现和审查可交给同一模型配置的子 agent；Python 负责实际搜索、复测、证据绑定、状态及成本记录。

## 启动与恢复

1. 识别源码、独立参考、算子契约、目标负载、设备、工作目录、精度、基线和优化目标。缺少会改变语义或执行条件的信息时，列出具体待补项并完成其他准备工作。
2. 新任务完成平台和负载接入，冻结任务配置后调用`init`。恢复任务核对原状态、源码摘要、完成收据及在途作业，再使用`flow`定位当前环节。
3. 每次子流程交接携带`task_id`、阶段、目标、父版本、可见证据及工件目录；返回工件路径与摘要、完成项、结果和待解决项。主模型验收交付后调用下一环节。

## 固定流程与子 Skill 调度

| 顺序 | 主控动作及子流程 | 完成条件 |
|---|---|---|
| 0 任务接入 | 读取用户目标、源码与已有状态 | 明确算子语义、输入域、平台、精度、目录与交付范围 |
| 1 契约与平台 | [负载及基线](subskills/kernel-workload-baselines/SKILL.md)＋[平台适配](subskills/kernel-platform-adaptation/SKILL.md) | 独立参考、通用设备实现、后端与实际设备探针就绪 |
| 2 冻结任务 | 负载及基线 | 固定目标清单、权重、共同起点、基线参数域、测量和停止政策，初始化控制器 |
| 3 基线实测 | [参数调优](subskills/kernel-parameter-tuning/SKILL.md)＋[执行与恢复](subskills/kernel-experiment-execution/SKILL.md) | 每目标基线实际搜索、正确性及独立确认通过，进入`optimizing` |
| 4 经验与路线 | [经验库](subskills/kernel-experience-library/SKILL.md)＋[特化优化](subskills/kernel-branch-optimization/SKILL.md) | 取得当前目标交接，冻结经验快照，结合结构、源码、计时及必要Profile选择路线 |
| 5 实现与审查 | 特化优化 | 提交候选源码、完整依赖、运行时守卫和有限参数池，审查绑定实际内容 |
| 6 本版本实测 | 参数调优＋执行与恢复 | 完成本版实际搜索，以新数值实例及计时独立复测候选完整调用，决定接纳或保留原最佳 |
| 7 继续与关闭 | 经验库＋主控决策 | 保存结果、反例与经审查经验；按停止政策关闭当前目标或返回4，继续其他目标 |
| 8 统一入口与T | [集成与验收](subskills/kernel-integration-validation/SKILL.md)＋参数调优＋执行与恢复 | 全部目标关闭后集成统一入口；完成T搜索、同入口O/T参数确认及联合检查 |
| 9 冻结与A | 集成与验收＋执行与恢复 | 冻结源码、依赖、守卫和配置，使用独立输入覆盖全部目标 |
| 10 交付与归档 | [结果分析](subskills/kernel-results-analysis/SKILL.md)＋经验库 | 输出逐目标性能、正确性、收益、失败、成本及经验来源，归档实现与证据 |

O阶段使用各候选自己的完整callable，保留每目标最佳分支及共享依赖的影响清单。统一入口在全部目标关闭后建立，随后完成覆盖全部目标的T及A。源码、依赖、算法或合法参数域变化产生新版本；每个新版本建立自己的调参和复测证据。

## 主控放行条件

| 决策 | 所需证据 | 放行动作 |
|---|---|---|
| 登记候选 | 当前目标／父版本的主控交接，源码、参数池、守卫及依赖匹配的通过审查 | 进入本版本实际搜索 |
| 接纳版本 | 本版搜索完成、选中配置正确，独立配对收益区间下界超过1× | 更新当前目标最佳，保存其他目标的既有分支 |
| 停止路线 | 开放路线达到登记停滞政策，或预声明有限版本域全部完成 | 保存该路线结果与原始区间，继续其他路线 |
| 关闭目标 | 完整候选证据，以及主基线收益目标达到或全部登记路线停止证据齐备 | 保存达标、未达标或后备状态 |
| 进入T | 全部目标合法关闭、待完成版本及经验队列处理完毕，算法和合法参数域已固定 | 集成统一入口并执行最终搜索 |
| 进入A | 全部T搜索、同入口参数确认及联合检查通过，提交身份已冻结 | 独立验收并保留每个目标原始结果 |
| 恢复动作 | 原请求、作业及结果摘要一致 | 复用完成收据；在途或执行不明项先核对原身份 |

默认使用10次预热、30个配对样本、95% bootstrap区间和2000次重采样。路线连续三个完成调参及独立复测且未确认改善的版本后暂停，包含区间跨1×的结果；原始区间随结果保存。错误和未完成搜索分别进入修复或恢复。任务可覆盖数值政策，每900秒报告进度；累计时间、token和总轮次上限按任务显式配置。

## 主模型的执行循环

1. 用`flow`读取当前子流程，再用`run --auto --freeze`推进工具阶段。
2. 收到`needs_agent`时，读取当前目标交接，组织Researcher和Analyst形成路线，选择后交由Optimizer实现及Reviewer审查。
3. 使用`candidate inspect`取得精确绑定，完成审查后`candidate submit`，回到步骤1。每个角色在指定目录交付，主模型汇合决定。
4. 资源等待时保留状态并按平台政策查询；`needs_reconciliation`时核对原作业和收据；`blocked`时定位具体缺项或错误，再以相应新版本或原请求继续。
5. 到达`complete`后检查报告并归档。用户取消或更改目标时，保存当前进度及实际停止原因。

Researcher与Analyst可并行，Optimizer依据已选路线修改独立候选目录，Reviewer核对数学语义、边界、参数生效和完整计时范围。同一物理设备的正式计时串行。详见[角色交接](references/agent-roles.md)。

同任务跨负载复用已验证变换；跨kernel按机制及适用条件检索，在目标算子实现并实测；跨平台复用语义、参考和逻辑机制，在目标后端重建参数池及性能记录。详细停止证据见[阶段契约](references/workflow-contract.md)，新算子和后端接入见[接口](references/interfaces.md)。

## 交付

交付一个完整调用入口、所有可达分支和后备、参数映射、可重建负载、冻结提交、原始测量、经验快照及成本账本。报告分别给出流程完成、正确性和收益目标；模型用量采用宿主提供的实际记录，缺失量标为未报告。

[示例运行](references/example-runs.md)提供可执行命令和交接格式，[验证记录](references/validation-status.md)提供测试及设备工件。
