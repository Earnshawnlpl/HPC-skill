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
| `gpu-resource-scheduling` | Linux／NVIDIA 共享 GPU 的预约、等待、设备核验和及时释放 | [资源调度](skills/gpu-resource-scheduling/SKILL.md) |
| `adtuner-tuning-model` | ADTuner 数据采集、泛化性能模型训练及 strategy 0／2 验证 | [ADTuner 工作流](skills/adtuner-tuning-model/SKILL.md) |
| `gpu-kernel-cost-model` | 分支执行图、硬件成本校准、预测与剪枝准入研究 | [成本建模](skills/gpu-kernel-cost-model/SKILL.md) |
| `gpu-kernel-ablation-study` | 对照组、消融设计、性能与优化成本分析 | [消融研究](skills/gpu-kernel-ablation-study/SKILL.md) |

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

专用工具按同样方式安装各自目录，并使用对应名称调用。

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

Grouped GEMM 的结构与任务映射算例迁入[特化分支算例](skills/kspecflow/subskills/kernel-branch-optimization/references/grouped-gemm-case-study.md)，平台证据模板保存在[成本模型资料](skills/gpu-kernel-cost-model/references/platform-record.yaml)中。

## 仓库结构

```text
skills/
  kspecflow/
    SKILL.md
    subskills/
    references/
    scripts/
    examples/
    tests/
  gpu-resource-scheduling/
  adtuner-tuning-model/
  gpu-kernel-cost-model/
  gpu-kernel-ablation-study/
```

新增 Skill 使用独立目录，名称与 `SKILL.md` 的 `name` 一致。可执行辅助程序、参考手册和平台模板分别置于对应 Skill 内。
