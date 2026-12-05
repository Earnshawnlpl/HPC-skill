# KSpecFlow：经验驱动的核函数特化优化工作流

**KSpecFlow（Kernel Specialization Workflow）是一个用于核函数特化优化的 Skill。** 它从已有算子代码和目标负载出发，让主模型检索专家经验、选择算法路线、修改代码并实际调参，为不同输入结构保留经过验证的专用分支，最终集成为一个统一调用入口。

同一算子的不同shape、数据布局、长度分布或稀疏索引，往往需要不同的任务划分和参数。KSpecFlow围绕这些结构差异同时推进算法级和参数级优化：例如，为Grouped GEMM的均匀分组、空expert或长尾分组比较任务映射和配置，再用运行时守卫选择对应路径。

用户通过 `$kspecflow` 启动任务，主模型按固定流程调度八个子 Skill，完成代码迭代、实测选择和结果交付。优化过程中积累的机制、适用条件和反例可供后续负载及其他kernel检索、重新应用和验证。

## 输入与交付

| 项目 | 内容 |
|---|---|
| 任务输入 | 算子源码、数学语义及精度契约、目标负载或生成方式、独立参考及比较基线 |
| 运行条件 | 目标设备与工具链、执行环境、绝对工作目录和收益目标；主控据此接入适配器及测量入口 |
| 优化工作 | 按结构检索经验，比较算法与代码变换，对每个新版本实际搜索参数并独立复测 |
| 实现交付 | 一个覆盖目标负载的完整callable，包含各目标保留分支、运行时守卫、后备路径及最终参数映射 |
| 验证交付 | 逐版本优化轨迹、最终调参和独立验收结果，以及逐目标性能、总耗时、实际模型用量和经验记录 |

## 整体流程

```mermaid
flowchart TD
    U["调用 $kspecflow"] --> A["确定算子契约、目标平台与负载"]
    A --> B["冻结负载清单与测量政策<br/>独立参考 · 基线实际调参"]
    B --> C["选择当前目标<br/>检索经验 · 分析源码与观测"]
    C --> D["选择算法路线<br/>实现特化分支 · 审查源码与参数域"]
    D --> E["本版本正确性检查与实际调参"]
    E --> F["独立复测候选的完整调用"]
    F --> G["接纳候选或保留当前最佳<br/>记录配置、收益、反例及经验"]
    G --> H{"当前目标满足停止条件？"}
    H -- "继续迭代" --> C
    H -- "关闭目标" --> I{"全部目标已关闭？"}
    I -- "选择下一目标" --> C
    I -- "是" --> J["集成并固定统一分派入口"]
    J --> K["最终调参 T<br/>同入口 O/T 参数确认 · 联合检查"]
    K --> L["冻结源码、依赖、守卫与配置"]
    L --> M["独立验收 A"]
    M --> N["逐目标性能与成本报告<br/>实现交付 · 经验归档"]
```

O 是代码优化阶段，T 是冻结实现后的最终参数选择，A 是冻结提交后的独立验收。每个目标在 O 中使用自己的候选完整调用进行调参和复测；全部目标关闭后，最佳分支组成统一入口，继续完成 T 和 A。

目标在达到登记收益目标或登记路线完成后关闭，保留实际收益、失败及后备记录。主控随后选择下一个目标。

## 如何优化特化分支

| 环节 | 具体工作 |
|---|---|
| 建立结构画像 | 读取 shape、dtype、布局、offsets／索引、任务长度、空任务、长尾及访问局部性 |
| 选择算法路线 | 结合经验、源码、编译信息和实测，比较任务融合、分桶、拆分、有效 tile 映射、向量化及访存重排等机制 |
| 实现专用路径 | 为当前结构实现算法、必要辅助阶段、运行时守卫和后备，保存实际源码及完整依赖 |
| 优化参数 | 对该版本的合法参数池实际搜索，例如 tile、线程组织、流水阶段、向量宽度和分派阈值 |
| 独立复测 | 用新的数值实例及计时样本比较候选与当前最佳，计入预处理、分配、启动、同步及合并 |
| 局部接纳 | 为获得稳定收益的结构保留分支，其他结构继续使用各自最佳实现；登记共享依赖的回归清单 |
| 统一交付 | 按真实结构选择分支，在最终入口重新调参、检查全部目标并完成独立验收 |

算法优化和参数优化交替进行：源码、依赖或合法参数域变化产生新版本，新版本建立自己的搜索及复测记录。一次局部改进可作为后续路线或其他负载的起点。

## 四角色协作

一个主模型负责选路、汇合证据和推进任务，按依赖调用同一模型配置的子 agent。

```mermaid
flowchart LR
    M["主控下发目标、父版本与经验"] --> R["Researcher<br/>论文、源码与机制"]
    M --> A["Analyst<br/>结构、计时与 Profile"]
    R --> P["主控选定路线"]
    A --> P
    P --> O["Optimizer<br/>源码、守卫与参数池"]
    O --> V["Reviewer<br/>语义、参数生效与完整调用"]
    V -- "修订" --> O
    V -- "通过" --> T["主控提交候选<br/>调参与独立复测"]
```

Researcher 与 Analyst 可并行；Optimizer 根据选定路线实现候选，Reviewer 审查实际差异。每个子流程返回工件、证据和待解决项，由主控决定下一动作。

## 跨负载与跨 kernel 经验

经验库保存机制卡、应用记录、适用条件、来源、正例和反例。主控根据当前结构、数值契约及实际平台条件检索并冻结本轮快照，把采用的经验绑定到候选版本。

- **跨负载**：复用同一算子的分支设计、任务组织和已验证变换，在新目标重新调参及复测。
- **跨 kernel**：迁移分桶、紧凑任务列表、分层归约、长任务拆分等机制，按目标算子的依赖关系实现。
- **跨平台**：复用数学语义、独立参考与逻辑机制，在目标后端建立合法参数池和性能记录。

每轮 O 的实际结果经过审查后入库，供后续目标检索；最终 A 的结果随冻结提交归档。

## 开始使用

将整个目录安装到宿主技能目录的 `kspecflow/`，或让宿主读取[主 Skill](SKILL.md)。主 Skill 按阶段加载 `subskills/` 中的详细流程，并通过 Python 控制器执行工具阶段。

> 使用 `$kspecflow` 优化这个算子。源码位于【路径】，契约及参考实现位于【路径】，目标平台为【设备及工具链】，工作目录为【绝对路径】。按完整流程完成特化优化、逐版本调参、统一入口、独立验收和成本报告。

恢复任务：

> 使用 `$kspecflow` 继续【绝对任务目录】。

控制器返回 `needs_agent` 时，主模型完成研究、选路、修改和审查，提交候选后自动继续。恢复时核对原状态、已完成收据及在途作业，从下一个合法动作推进。

运行需要 Python 3.10+ 及目标平台的编译器、运行库和执行权限。CPU、CUDA、HIP 和 SSH／Slurm 通过平台适配器接入。曙光8000工作目录使用 `/public/home/acfyhftd5d/lpl` 下的任务目录，分区、账户、模块及资源在平台档案中配置。

## 主 Skill 与八个子 Skill

| 入口／子流程 | 交付内容 |
|---|---|
| [主控](SKILL.md) | 统一任务身份、阶段调度、接纳、停止和恢复 |
| [平台适配](subskills/kernel-platform-adaptation/SKILL.md) | 设备及工具链档案、后端适配器、通用设备实现 |
| [负载与基线](subskills/kernel-workload-baselines/SKILL.md) | 契约、可重建结构、独立参考、共同起点和已调参基线 |
| [经验库](subskills/kernel-experience-library/SKILL.md) | 检索快照、机制来源、目标应用及验证后经验 |
| [特化优化](subskills/kernel-branch-optimization/SKILL.md) | 算法路线、候选分支、运行时守卫和合法参数域 |
| [参数调优](subskills/kernel-parameter-tuning/SKILL.md) | 每版本真实搜索、独立复测和最终 T 配置 |
| [执行与恢复](subskills/kernel-experiment-execution/SKILL.md) | 编译与测量、作业收据、检查点、排队及执行成本 |
| [集成与验收](subskills/kernel-integration-validation/SKILL.md) | 单一 callable、分派及后备检查、冻结提交和全目标 A |
| [结果分析](subskills/kernel-results-analysis/SKILL.md) | 逐目标性能、失败、经验效果、总墙时和用量账本 |

```text
kspecflow/
  SKILL.md          主入口与阶段调度
  subskills/        八个子 Skill 及详细手册
  references/       阶段契约、接口、示例与验证记录
  scripts/          控制器、执行、经验和成本工具
  examples/         两种算子与三种平台档案
  tests/            流程、数值及恢复测试
  agents/           主 Skill 展示信息
```

## 可执行示例与验证

示例包含 Grouped GEMM 和 Segmented Reduction，使用 FP32 输入、预先编写的候选及随包可移植标量基线。两个算子已在 CPU、RTX 5090 CUDA 和曙光 DCU HIP 上完成全流程，共18个目标通过正确性验收，11个达到登记收益目标。当前版本通过48项回归，单主入口流程另完成6个CPU目标验收。

在已配置的 Linux 环境中运行示例：

```bash
python examples/run_demo.py --root /absolute/task-directory --backend cpu
```

示例分别生成`grouped_gemm/run`和`segmented_reduction/run`两个控制器目录。主模型可查看其中一个任务并继续推进：

```bash
python scripts/kernel_opt.py flow --run-root /absolute/task-directory/grouped_gemm/run
python scripts/kernel_opt.py run --run-root /absolute/task-directory/grouped_gemm/run --auto --freeze
```

详细用法见[示例运行](references/example-runs.md)，特化算法见[分支优化手册](subskills/kernel-branch-optimization/references/specialization-procedure.md)，设备结果和测试工件见[验证记录](references/validation-status.md)。

[Grouped GEMM结构算例](subskills/kernel-branch-optimization/references/grouped-gemm-case-study.md)展示相同M／N／K下均匀、长尾及顺序变体的任务数分析与代码路线；[平台手册](subskills/kernel-platform-adaptation/references/porting-procedure.md)提供目标架构发现和SDK入口。

## 最终交付

交付统一核函数入口、全部可达分支及依赖、目标到参数的映射、冻结负载和契约、原始测量、经验快照及优化轨迹。`submission.json`标识冻结提交，`report.json`汇总各目标结果、正确性、收益、停止原因、总墙时和已取得的模型用量。
