# HPC Experiment Management：HPC实验管理

以一个主入口组织实验设计与分析、性能建模和资源调度。主模型根据任务选择子流程，统一记录输入、环境、实际执行及优化成本。

## 整体流程

```mermaid
flowchart TD
    U["调用 $hpc-experiment-management"] --> P["读取目标、平台与已有证据"]
    P --> T{"选择任务子流程"}
    T -- "对照或消融" --> A["实验协议、方法与固定目标"]
    T -- "建模或预测验证" --> M["执行图、采集计划与验证域"]
    T -- "设备批次" --> R["CPU核验就绪批次"]
    A -- "需要实测" --> R
    M -- "需要实测" --> R
    A -- "已有测量" --> V["验证、比较与成本分析"]
    M -- "已有观测" --> V
    R --> S["预约或提交作业<br/>等待冲突结束并复核设备"]
    S --> E["执行批次、保存收据与检查点"]
    E --> F["同步退出、释放本任务资源"]
    F --> V
    V --> D["汇总结果、支持范围与待完成项"]
```

## 开始使用

安装完整的`hpc-experiment-management/`目录，调用主入口。`HPC_EXPERIMENT_SKILL_ROOT`为安装后主包的绝对路径。

> 使用 `$hpc-experiment-management` 管理这次实验。目标为【问题】，输入／代码位于【路径】，平台为【设备或集群】，工作目录为【绝对路径】，已有结果为【引用】。按任务组织比较、建模或设备批次，并记录结果和总成本。

恢复任务：

> 使用 `$hpc-experiment-management` 继续【实验目录】，先核对原作业、预约和完成收据。

## 三个内部子流程

| 子流程 | 负责内容 | 交付 |
|---|---|---|
| [实验设计与分析](subskills/hpc-experiment-analysis/SKILL.md) | 比较组、消融、配对、统计和用量 | 冻结协议、逐目标结果、完整成本 |
| [性能建模](subskills/hpc-performance-modeling/SKILL.md) | 执行图、组件校准、预测、有效域及风险验证 | 模型和校准版本、误差及决策依据 |
| [资源调度](subskills/hpc-resource-scheduling/SKILL.md) | 就绪核验、预约、等待、执行和释放 | 预约／作业及物理执行收据 |

分析已有结果直接进入相应分析流程；设备实测在批次准备完成后安排。建模任务使用项目实际的校准、拟合和验证工具，并将产物接入共同记录。

## 预约脚本

`scripts/gpu_reservation.py`与同级`gpu_pulse.py`提供Linux／NVIDIA设备预约。它们保留原CLI、默认运行根、租约身份及环境变量接口。按批次估算占用时间，预约上限为一小时，完成后立即释放。集群任务通过配置的Slurm等调度器取得计算资源。

```bash
python "$HPC_EXPERIMENT_SKILL_ROOT/scripts/gpu_reservation.py" --help
python "$HPC_EXPERIMENT_SKILL_ROOT/scripts/gpu_reservation.py" run \
  --root "$RESERVATION_ROOT" \
  --gpu-uuid "$SELECTED_GPU_UUID" \
  --owner-name "$RESERVATION_OWNER" \
  --task-id "$READY_BATCH_ID" \
  --purpose tuning \
  --estimate-seconds "$GPU_BATCH_ESTIMATE_SECONDS" \
  -- python -B run_ready_batch.py
```

GPU Pulse地址、按物理卡排队及恢复方式见[资源接入](subskills/hpc-resource-scheduling/references/integration.md)。既有任务继续读取原预约根，源码安装路径与运行记录独立登记。

## 共同记录和成本

实验清单连接协议、输入、环境、模型、批次和结果，实际执行器各自保存原始收据。所有时间记录实际口径：端到端墙时、阶段时间、队列等待、锁等待、设备占用、编译、采集、实测、失败和恢复。模型输入／输出／缓存token按请求去重，未知值保存为未报告。

字段与完成条件见[公共记录](references/experiment-records.md)，模型研究见[建模手册](subskills/hpc-performance-modeling/references/cost-model-and-pruning.md)，对照设计见[分析手册](subskills/hpc-experiment-analysis/references/ablation-and-cost.md)。

```text
hpc-experiment-management/
  SKILL.md
  README.md
  agents/
  subskills/
    hpc-experiment-analysis/
    hpc-performance-modeling/
    hpc-resource-scheduling/
  references/
    experiment-records.md
  scripts/
    gpu_reservation.py
    gpu_pulse.py
  tests/
```

## 验证

Linux CPU模拟验证覆盖迁移后的导入与CLI、完整租约生命周期、子进程环境接口以及非零退出后的释放，3项检查全部通过。测试使用模拟设备、网络和子进程，保留真实文件收据及Linux锁行为。

```bash
python -B -m unittest discover -s tests -v
```

测试源码见[资源接口检查](tests/test_resource_scheduling.py)。
