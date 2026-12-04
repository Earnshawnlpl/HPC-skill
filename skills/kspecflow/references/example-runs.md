# 调用、示例与验证结果索引

## 在宿主智能体中开始

用户通过 `$kspecflow` 提供算子源码、输入契约、目标平台和工作目录。主模型完成平台及负载接入后运行控制器，在 `needs_agent` 交接点组织所需角色，完成候选源码及审查后提交。下文命令由主模型按流程执行。

主模型先用 `flow` 读取由控制器当前状态派生的子流程及下一动作，执行后核对返回工件并继续调度。

```bash
"$PYTHON" "$SKILL_ROOT/scripts/kernel_opt.py" flow --run-root "$RUN_ROOT"
```

同一个主模型可以逐个调用子 Skill，也可以让同配置子 agent 处理相应角色。每次交接保留父版本、经验快照、候选目录和待验证假设。

## 两个真实算例

示例目录位于主 Skill 的 `examples/`。Grouped GEMM 和 Segmented Reduction 都提供基线、候选源码、CPU／CUDA／HIP 可移植运行接口、输入构造及独立 FP64 参考。

示例采用 FP32 输入输出，覆盖规则、空任务与尾部、长尾三个结构。示例基线是随包提供的可移植标量实现。原生库高性能对照由用户任务接入自己的平台 API 和合法搜索空间。

以下命令在目标 Linux 环境执行。`SKILL_ROOT` 为主 Skill 绝对路径，`TASK_INPUT` 与 `RUN_ROOT` 为本任务独立绝对目录，`PYTHON` 为该环境的 Python。

最短的完整示例入口如下。它提交随包预先编写的候选，实际运行逐版本调参、复测、集成、最终T和A；研究与代码生成的新任务由宿主模型处理后文的 `needs_agent` 交接。

```bash
"$PYTHON" "$SKILL_ROOT/examples/run_demo.py" \
  --root "$RUN_ROOT" --backend cpu --platform-json "$PLATFORM_JSON"
```

默认先运行 GEMM，再让 Reduction 检索同一经验库。用 `--operator grouped_gemm` 或 `--operator segmented_reduction` 可选择一个算例。CUDA／HIP分别使用 `--backend cuda`／`--backend hip` 及对应平台档案。该命令在设备已分配的环境执行；Slurm登录节点使用下列批次入口，设备操作在计算作业内完成。

```bash
"$PYTHON" "$SKILL_ROOT/examples/submit_demo.py" \
  --root "$RUN_ROOT" --backend hip --platform-json "$PLATFORM_JSON"
```

`PLATFORM_JSON` 为实际平台档案绝对路径。`examples/platforms/` 提供三份模板，先核对并填入本机Python、模块、分区、账户和资源。SSH档案还需提供 `host`、远端 `work_root` 和可选 `ssh_options`；本地控制器运行根目录与远端工作目录分别登记。

也可逐步操作控制器，观察模型交接点：

```bash
"$PYTHON" "$SKILL_ROOT/examples/prepare_demo.py" \
  --operator grouped_gemm --backend cpu --output "$TASK_INPUT"

"$PYTHON" "$SKILL_ROOT/scripts/kernel_opt.py" init \
  "$TASK_INPUT/task.json" --run-root "$RUN_ROOT"

"$PYTHON" "$SKILL_ROOT/scripts/kernel_opt.py" run \
  --run-root "$RUN_ROOT" --auto
```

`--operator segmented_reduction` 使用第二个算例，`--backend cuda` 或 `--backend hip` 选择设备实现。实际平台档案通过 `--platform-json` 传入，适配器使用的 Python 可以通过 `--python` 指定。

## 在交接点提交候选

控制器返回本目标的 `agent_task` 文件。该文件包含 `parent_candidate_id`、父实现和配置、目标、经验快照以及候选写入目录。

主模型读取交接，按角色分配研究、分析、代码修改和审查。提案 JSON 至少携带以下字段。

```json
{
  "target_id": "empty-and-tail",
  "parent_candidate_id": "从本轮 agent_task 取得的父版本摘要",
  "source": {"path": "候选源码的绝对路径", "sha256": "源码 SHA256"},
  "entry_point": "run",
  "dependencies": {},
  "guard": {"operator_id": "grouped_gemm", "shape": {"n": 65, "k": 31}, "offsets": [0, 0, 1, 8, 41]},
  "parameter_space": {"tile": {"type": "int", "values": [8, 16, 32]}},
  "mechanism_ids": ["tile-reuse", "ragged-boundary-guards"],
  "experience_ids": [],
  "route_id": "tiled-ragged",
  "hypothesis": "在此不规则结构上复用 tile 内数据，并核对完整入口收益",
  "review": {"status": "pending"},
  "finish_target": false
}
```

示意中的路径、源码摘要和父版本由本轮实际工件填入。候选使用的依赖一并带上路径和摘要。示例准备器生成的提案需要在提交前绑定本轮父版本并完成审查。

先使用提案检查命令取得标准化后的精确审查绑定。

```bash
"$PYTHON" "$SKILL_ROOT/scripts/kernel_opt.py" candidate inspect \
  --run-root "$RUN_ROOT" --proposal "$PROPOSAL_JSON"
```

该命令返回 `binding`，包含 `source_sha256`、`pool_sha256`、`guard_sha256` 和 `dependency_sha256`。Reviewer 审查实际源码差异、参数池及守卫后，主控把该对象放入提案的 `review.binding`，并将 `review.status` 写为 `passed`。控制器核对这些值和实测证据后，才将该应用作为已复核共享经验。提案的机制卡放在 `mechanism_cards`，包含机制 ID、版本、变换和条件，控制器在实测结束后补上实际证据及结果状态。

```bash
"$PYTHON" "$SKILL_ROOT/scripts/kernel_opt.py" candidate submit \
  --run-root "$RUN_ROOT" --proposal "$PROPOSAL_JSON"

"$PYTHON" "$SKILL_ROOT/scripts/kernel_opt.py" run \
  --run-root "$RUN_ROOT" --auto
```

控制器继续本版本实际调参和独立复测，再返回下一目标或本目标的后续优化交接。主模型通过 `route_id` 区分竞争路线，停滞按路线累计。主模型只有在路线与停止政策满足时设置 `finish_target` 并填写 `finish_reason`，或显式关闭目标。

## 最终调参与验收

所有目标依据真实停止证据关闭后，主控使用 `run --freeze` 进入集成、完整入口 T、冻结和 A。`freeze --reason` 保存冻结理由并核对已完成的关闭状态，待完成目标由主控继续处理。以下命令由主模型执行。

```bash
"$PYTHON" "$SKILL_ROOT/scripts/kernel_opt.py" run \
  --run-root "$RUN_ROOT" --auto --freeze

"$PYTHON" "$SKILL_ROOT/scripts/kernel_opt.py" report \
  --run-root "$RUN_ROOT" --output "$REPORT_JSON"
```

`status` 查看当前进度，`resume` 核对原记录并继续。完成的收据按原身份复用，存在待核对动作时先定位原作业和结果。

## SSH 与 Slurm

在曙光8000登录节点运行控制器时，平台使用 `execution=slurm`，由计算作业执行探针、编译及测量。跨主机控制时使用 SSH 后端和远端 Slurm，目标工作根目录配置为 `/public/home/acfyhftd5d/lpl` 下的独立任务目录。

分区、账户、DCU 资源、DTK 模块、Python、walltime 和轮询间隔由实际平台配置提供。提交前核对现有队列及环境，实际 worker 记录设备型号和工具链。[平台接入](../subskills/kernel-platform-adaptation/references/porting-procedure.md)与[执行恢复](../subskills/kernel-experiment-execution/references/execution-and-slurm.md)给出检查顺序。

## 经验共享

任务的 `experience.repository` 指向持久经验目录，`sharing=reviewed` 表示已复核本地经验可进入共享可见范围。候选引用实际采用的经验和机制卡。控制器在工具验证完成后写入 episode 并根据审查及结果发布机制修订。

```bash
"$PYTHON" "$SKILL_ROOT/scripts/kernel_opt.py" experience search \
  --repository "$EXPERIENCE_ROOT" --query "$QUERY_JSON" --limit 5
```

查询 JSON 提供算子、结构特征、平台及机制，冻结快照可以通过 `--snapshot` 指定。跨 kernel 的命中作为目标机制建议，接收目标继续自己的真实调参和复测。

已具备本地 O 证据、审查及明确适用条件的卡片也可通过发布命令提交。发布器核对引用的真实 episode 及其证据状态。

```bash
"$PYTHON" "$SKILL_ROOT/scripts/kernel_opt.py" experience publish \
  --repository "$EXPERIENCE_ROOT" --card "$MECHANISM_CARD_JSON"
```

## 主模型和各角色的实际用量

宿主或模型接口提供真实记录后，调用以下命令归档。

```bash
"$PYTHON" "$SKILL_ROOT/scripts/kernel_opt.py" usage record \
  --run-root "$RUN_ROOT" --record "$USAGE_JSON"
```

记录包含稳定 `request_id`、`role`、`model`、`status`，以及实际可取得的 `input_tokens`、`output_tokens`、`cached_input_tokens`、`elapsed_s`。prompt 和响应使用文本，或通过 `prompt_path`、`response_path` 引用真实文件。未报告的字段保持缺失或空值，汇总同时给出已知量及未报告请求数。缓存输入按输入 token 的子集核验，同一请求 ID 保留一份不可变记录。

## 验证结果的索引方式

每次实际示例运行的 JSON 报告提供平台、状态、目标、独立验收与成本。活动展示从这些报告生成支持矩阵和性能表。平台档案、控制测试及实际测量分别引用自己的运行目录和摘要。

随包的测试检查控制器阶段、参数类型、重复提交与恢复、经验适用条件和示例数值行为。设备结果取自实际 CUDA 或 Slurm HIP 运行工件。当前记录见[验证状态](validation-status.md)。
