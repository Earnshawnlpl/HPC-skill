# HPC Skill

高性能计算工作流与工具集合，提供实验设计与分析、性能建模、资源调度，以及ADTuner专用调优模型流程。

## Skill目录

| Skill | 使用场景 | 入口 |
|---|---|---|
| `hpc-experiment-management` | 实验对照与消融、性能建模、资源预约及完整成本 | [实验管理主控](skills/hpc-experiment-management/SKILL.md) |
| `adtuner-tuning-model` | ADTuner数据采集、泛化性能模型训练及strategy 0／2验证 | [ADTuner工作流](skills/adtuner-tuning-model/SKILL.md) |

## 安装与调用

将完整Skill目录复制到宿主的技能目录，内部子流程随主包携带。

```powershell
git clone https://github.com/Earnshawnlpl/HPC-skill.git
Copy-Item -Recurse -Force `
  .\HPC-skill\skills\hpc-experiment-management `
  "$HOME\.codex\skills\hpc-experiment-management"
```

启动实验管理：

> 使用 `$hpc-experiment-management` 管理这次实验。目标为【问题】，输入／代码位于【路径】，平台为【设备或集群】，工作目录为【绝对路径】，已有结果为【引用】。按任务组织比较、建模或设备批次，并记录结果和总成本。

恢复任务：

> 使用 `$hpc-experiment-management` 继续【实验目录】，先核对原作业、预约和完成收据。

实验管理的三个内部子流程按任务需要调用，流程图与记录方式见[实验管理README](skills/hpc-experiment-management/README.md)。ADTuner专用任务按同样方式安装并调用 `adtuner-tuning-model`。

## 实验工具

| 子流程 | 负责内容 |
|---|---|
| [实验设计与分析](skills/hpc-experiment-management/subskills/hpc-experiment-analysis/SKILL.md) | 比较组、消融、配对结果、覆盖和成本 |
| [性能建模](skills/hpc-experiment-management/subskills/hpc-performance-modeling/SKILL.md) | 执行图、组件校准、预测验证和适用范围 |
| [资源调度](skills/hpc-experiment-management/subskills/hpc-resource-scheduling/SKILL.md) | 就绪批次预约、等待、设备核验、释放和恢复 |

预约程序位于 `skills/hpc-experiment-management/scripts/`，保留原命令、运行根和租约身份。调用方更新程序路径后继续关联原预约记录。平台环境及能力证据可用[平台模板](skills/hpc-experiment-management/subskills/hpc-performance-modeling/references/platform-record.yaml)登记。

## 仓库结构

```text
skills/
  hpc-experiment-management/
    SKILL.md
    subskills/
    scripts/
    references/
    tests/
  adtuner-tuning-model/
    SKILL.md
    profiles/
    scripts/
    references/
```

顶层目录对应主入口，内部子流程随所属主包携带。新Skill的目录名与 `SKILL.md` 的 `name` 一致；脚本、参考手册和模板置于对应Skill内。
