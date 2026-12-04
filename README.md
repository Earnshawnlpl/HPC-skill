# HPC Skill

高性能计算工作流与工具集合。核函数代码优化从 **KSpecFlow** 主入口开始，按目标负载生成特化分支，完成逐版本调参、统一入口和独立验收。

## 核函数优化

[**KSpecFlow：经验驱动的核函数特化优化工作流**](skills/kspecflow/README.md)

```text
$kspecflow
  → 契约、平台、负载与基线
  → 经验检索、特化分支、审查、逐版本调参与复测
  → 统一分派入口、最终调参、独立验收
  → 性能、经验与成本报告
```

KSpecFlow 使用一个主模型统筹，可调用同一模型配置的 Researcher、Analyst、Optimizer、Reviewer。主 Skill 自动调度八个内部子流程，运行状态和证据由 Python 控制器保存。详细流程图、算例和使用方式见[KSpecFlow README](skills/kspecflow/README.md)。

## Skill 目录

| Skill | 使用场景 | 入口 |
|---|---|---|
| `kspecflow` | 经验驱动的核函数特化、逐版本调参、统一入口和独立验收 | [主 Skill](skills/kspecflow/SKILL.md) |
| `hpc-experiment-management` | 实验对照与消融、性能建模、资源预约及完整成本 | [实验管理主控](skills/hpc-experiment-management/SKILL.md) |
| `adtuner-tuning-model` | ADTuner数据采集、泛化性能模型训练及strategy 0／2验证 | [ADTuner工作流](skills/adtuner-tuning-model/SKILL.md) |

## 安装与调用

把完整的 `skills/kspecflow` 目录安装为宿主的 `kspecflow` Skill，内部子流程随主入口一起携带。

```powershell
git clone https://github.com/Earnshawnlpl/HPC-skill.git
Copy-Item -Recurse -Force `
  .\HPC-skill\skills\kspecflow `
  "$HOME\.codex\skills\kspecflow"
```

启动任务：

> 使用 `$kspecflow` 优化这个算子。源码位于【路径】，契约及参考实现位于【路径】，目标平台为【设备及工具链】，工作目录为【绝对路径】。完成特化优化、逐版本调参、统一入口、独立验收和成本报告。

恢复任务：

> 使用 `$kspecflow` 继续【绝对任务目录】。

实验管理按同样方式安装完整的 `skills/hpc-experiment-management`，使用 `$hpc-experiment-management` 管理实验协议、建模及设备批次。三个子流程随主包安装，按任务需要调度。流程图与记录方式见[实验管理README](skills/hpc-experiment-management/README.md)。ADTuner专用任务安装并调用 `adtuner-tuning-model`。

## 优化 Skill 合并

原有八个优化入口已合并进 KSpecFlow，后续统一通过 `$kspecflow` 调度。

| 原入口 | 当前职责位置 |
|---|---|
| `gpu-kernel-optimization-workflow` | [KSpecFlow 主控](skills/kspecflow/SKILL.md) |
| `gpu-kernel-platform-porting` | [平台适配](skills/kspecflow/subskills/kernel-platform-adaptation/SKILL.md) |
| `gpu-kernel-workload-design` | [负载与基线](skills/kspecflow/subskills/kernel-workload-baselines/SKILL.md) |
| `gpu-kernel-experience` | [经验库](skills/kspecflow/subskills/kernel-experience-library/SKILL.md) |
| `gpu-kernel-shape-specialization` | [特化优化](skills/kspecflow/subskills/kernel-branch-optimization/SKILL.md) |
| `gpu-kernel-autotuning` | [参数调优](skills/kspecflow/subskills/kernel-parameter-tuning/SKILL.md) |
| `gpu-kernel-experiment-execution` | [执行与恢复](skills/kspecflow/subskills/kernel-experiment-execution/SKILL.md) |
| `gpu-kernel-evaluation` | [集成验收](skills/kspecflow/subskills/kernel-integration-validation/SKILL.md)与[结果分析](skills/kspecflow/subskills/kernel-results-analysis/SKILL.md) |

Grouped GEMM 的结构与任务映射算例迁入[特化分支算例](skills/kspecflow/subskills/kernel-branch-optimization/references/grouped-gemm-case-study.md)，平台证据模板保存在[性能建模资料](skills/hpc-experiment-management/subskills/hpc-performance-modeling/references/platform-record.yaml)中。

## 实验工具合并

三个原工具统一通过 `$hpc-experiment-management` 主入口使用。

| 原入口 | 当前子流程 |
|---|---|
| `gpu-kernel-ablation-study` | [实验设计与分析](skills/hpc-experiment-management/subskills/hpc-experiment-analysis/SKILL.md) |
| `gpu-kernel-cost-model` | [性能建模](skills/hpc-experiment-management/subskills/hpc-performance-modeling/SKILL.md) |
| `gpu-resource-scheduling` | [资源调度](skills/hpc-experiment-management/subskills/hpc-resource-scheduling/SKILL.md) |

预约程序位于 `skills/hpc-experiment-management/scripts/`，保留原命令、运行根和租约身份。调用方更新程序路径后继续关联原预约记录。

## 仓库结构

```text
skills/
  kspecflow/
    SKILL.md
    subskills/
    scripts/
    examples/
  hpc-experiment-management/
    SKILL.md
    subskills/
    scripts/
    references/
  adtuner-tuning-model/
```

顶层目录对应主入口，内部子流程随所属主包携带。新Skill的目录名与 `SKILL.md` 的 `name` 一致；脚本、参考手册和模板置于对应Skill内。
