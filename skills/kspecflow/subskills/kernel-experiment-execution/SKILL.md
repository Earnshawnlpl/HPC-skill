---
name: kernel-experiment-execution
description: Run prepared local, SSH and Slurm compilation or measurements with device receipts and checkpointed recovery. Execute the request batch dispatched by kspecflow.
---

# 本地、SSH 与 Slurm 执行恢复

由主入口 `$kspecflow` 调度，按阶段表完成获派动作并返回证据。主控通过控制器登记接纳、状态转换及冻结。[交接信封](../../references/interfaces.md#主控交接信封)统一任务、阶段、目标、父版本及证据字段。

接收主控已经准备好的请求、源码、参数池、目标和平台配置。交付真实设备收据、逐项检查点、错误及成本，供调参和验收阶段消费。

## 阶段交接

| 项目 | 本阶段要求 |
|---|---|
| 输入 | 主控交接身份，以及不可变请求列表、源码及输入工件、平台档案、资源许可、作业及恢复政策 |
| 动作 | 核对工件、取得相应资源、派发指定 worker、保存逐项收据、收集与核对作业终态 |
| 验收 | 请求和结果摘要一致，设备与环境符合平台政策，已完成项可回放，资源和退出状态可追溯 |
| 返回字段 | `request_ids`、`job_identity`、`device_identity`、`trial_receipts`、`checkpoint`、`execution_status`、`queue_costs`、`execution_costs`、`reconciliation_required` |

本阶段可更新执行后端自身的检查点和作业记录，实验主状态及性能接纳由主控消费收据后执行。

## 派发前

1. 在设备批次外完成源码、输入和参数池核对。
2. 确认目标工作目录可用，建立请求及源码摘要，设置该目录下的缓存、日志和临时路径。
3. 按项目和平台约定取得执行资源。共享工作站核对预约与设备锁，集群使用已授权的队列资源。
4. 保存派发意图，再启动作业。实际 worker 核对计算节点、设备、SDK 和请求绑定。

## 执行方式

| 后端 | 处理方式 |
|---|---|
| Local | 在已选择的本机环境运行 worker |
| SSH | staging 工件，远端 worker 执行，核对后收集结果 |
| SSH＋Slurm | staging 后提交 sbatch，在获分配计算节点编译及测量，持续查询并收集 |

Slurm 批次在一次分配中顺序处理多项已准备配置，逐项保存结果，减少每个配置重复排队。研究和编辑阶段在设备批次外进行。详见[Slurm 与故障恢复](references/execution-and-slurm.md)。

## 运行和返回

同一物理设备的比较计时串行。worker 保存实际设备、命令、编译结果、退出状态、原始计时和每项结果。批次结束后检查工件完整性，再释放本任务资源。

等待资源时持续保存排队状态和总墙时。设备就绪后从未完成项继续，已经核对的成功项保留原内容。

## 故障交接

传输断开、排队、抢占、节点失败、超时和数值失败分别上报。实际是否执行不明确时，先核对原作业和收据。执行后端返回状态给控制器，候选是否接纳由调参与独立复测决定。
