# node-mem-sim：节点内存保底 × 共享缓存单次回收 × 冻结策略模拟器

一个**纯 Python 标准库**的确定性节点内存仿真器，回答一个具体的运维问题：

> 后台正在回写大量共享脏页、同时关键服务收到重启请求（两者 t=0 同到）时，
> 节点按 Pod 计算的内存保底是否守得住？共享文件缓存（多个容器共用）到底能回收多少、
> 会不会被按容器重复计算？**先回收缓存**和**先冻结低优先级容器**两种处置顺序，
> 谁能让关键重启更快拿到内存？冻结的代价是什么、压力消退后如何解冻？

运行 `python3 -m node_sim run` 即可得到终端对比报告、Markdown 报告、JSON 全量结果
和自包含 SVG 时间线图；`python3 -m unittest discover -s tests` 跑 24 项核对测试。

## 一页结论（canonical 场景）

| 核对项 | 先回收 `reclaim_first` | 先冻结 `freeze_first` |
| --- | --- | --- |
| 关键重启内存等待（停顿） | **9.90 s**（SLO 12s，余量仅 2.10s） | **1.70 s**（余量 10.30s） |
| 关键服务就绪时刻 | 11.10 s | 2.90 s |
| 旧进程退出、释放 240 MiB | t=11.70 s | t=3.50 s |
| t=0 可回收干净缓存 / 待回写共享脏页 | 170 / 340 MiB | 170 / 340 MiB |
| 可回收缓存存量合计 | **510 MiB**（一次性存量） | 510 MiB |
| 只能随进程退出释放的匿名内存 | **620 MiB**（冻结也不释放） | 620 MiB |
| 共享缓存按容器重复计的虚增 | **480 MiB**（2 消费者 × 480） | 480 MiB |
| 低优先级代价 | 分配受阻 0.10s，容器不停摆 | indexer/processor 各冻结 16.0s（合计 32 pod·s） |
| 解冻 | 不冻结 | t=16.0s（压力 14s 消退 + 冷却 2s，且 free=486 ≥ 100 阈值） |

冻结优先把重启停顿从 9.90s 压到 1.70s（**缩短 8.20s / 83%**）。
更极端的 `tight` 加压场景（回写带宽 44 MiB/s、争抢更强）下，先回收 **14.10s 突破 12s SLO（FAIL）**，
先冻结仍为 **2.00s（PASS）**；`--strict` 模式据此返回退出码 2，可直接接 CI 核对。

机制上的原因：t=0 即时流动性只有 `空闲 46 + 干净缓存 170 = 216 MiB`，距重启需求 300 MiB 差 84 MiB，
必须等共享脏页回写。先回收虽然立刻释放 170 MiB，但两个低优先级容器在压力窗口内
以约 57 MiB/s 的速率继续增长匿名页、生成脏页，回收出的余量被马上重新吃掉，
流动性曲线被压在低位直到约 t=9.9s 才凑齐 300 MiB；先冻结在 t=0 停止这两个容器的
分配与脏页生成（其 170+150 MiB 匿名内存原样保留），回写供给净累积，1.7s 即落实。

## 快速开始

要求 Python 3.11+（仅标准库，无需安装依赖）。在 `/workspace` 下：

```bash
# 默认 canonical 场景，终端打印完整对比报告
python3 -m node_sim run

# 加压场景（先回收会突破 SLO），并产出全部报告文件
python3 -m node_sim run -s tight \
  --json reports/tight-result.json \
  --markdown reports/tight-report.md \
  --chart reports/tight-timeline.svg --strict
echo $?   # tight + --strict 下退出码为 2（任一策略 SLO 核对失败）

# canonical 全量产物
python3 -m node_sim run -s canonical \
  --json reports/canonical-result.json \
  --markdown reports/canonical-report.md \
  --chart reports/timeline.svg

# 只跑单个策略 / 列出内置场景 / 版本
python3 -m node_sim run --strategies freeze_first
python3 -m node_sim list
python3 -m node_sim --version

# 全部测试（24 项）
python3 -m unittest discover -s tests -v
```

CLI 选项：`run` 子命令支持 `--scenario/-s {canonical,tight}`、
`--strategies reclaim_first,freeze_first`、`--json PATH`、`--markdown PATH`、
`--chart PATH`（SVG，需双策略）、`--strict`（SLO 失败时退出码 2）。
向 stdout/stderr 强制 UTF-8，可安全重定向。

## 内存模型：四类账本，一条恒等式

每个 tick（`dt=0.1s`）结束都校验记账恒等式，221 个时刻最大误差约 `4e-12 MiB`：

```
total(1240) == system_reserved(64)
            + free
            + Σ Pod 私有匿名 anon            # 620 MiB 初始合计
            + Σ Pod 私有干净页 clean_private  # 30 MiB
            + shared_clean                    # 140 MiB（全节点唯一一份）
            + shared_dirty                    # 340 MiB（全节点唯一一份）
```

| 类别 | canonical 初始量 | 回收语义 |
| --- | --- | --- |
| `system_reserved` | 64 MiB | 内核/kubelet/系统守护，不参与分配 |
| `anon[p]` 进程私有匿名页 | core 240 / indexer 170 / processor 150 / monitor 60（Σ620） | **只能随进程退出释放**；`freeze` 只停调度，anon 恒定（测试逐 Pod 断言） |
| `clean_private[p]` 私有干净缓存 | indexer 20 + processor 10（Σ30） | 回收时直接丢弃、立即计入 free |
| `shared_clean` 共享干净页 | 140（2 容器共用） | 可立即回收；`reclaim_all_clean` 只在 `world.shared_clean` 这一个账本上扣一次 |
| `shared_dirty` 共享脏页 | 340（2 容器共用） | 按 `wb_rate` 经后台回写变为 `shared_clean`，下一回收轮才可丢弃 |
| `free` 空闲 | 46 | 任何分配/claim 的唯一来源，全程断言不为负 |

**共享缓存单次账本**是本模拟器的核心约束之一：`shared_clean + shared_dirty = 480 MiB`
被 `shared_consumers=2` 个容器（indexer、processor，同一共享卷/镜像层语义）映射，
但节点账上只有一份。报告与 JSON 同时给出
`double_count_overstatement_mib = 480 × (2−1) = 480`，即按容器视角重复汇总
会虚构出 480 MiB 的"可回收量"。测试 `shared_cache_single_ledger` 直接验证
回收后共享池归零且 `reclaimed_shared_clean` 的守恒式
`回收共享干净页 == 初始 shared_clean + 累计回写量`。

### 按 Pod 的内存保底

每个 Pod 用 `PodSpec` 声明 `floor_mib`（Kubernetes requests 语义的保底）、
`limit_mib`、优先级（critical/normal/low）与 QoS 标签：

| Pod | 角色 | 优先级 / QoS | floor | limit | 初始 anon | 突发峰值 anon |
| --- | --- | --- | --- | --- | --- | --- |
| `core` | 关键服务 API（重启保护对象） | critical / Guaranteed | 384 | 640 | 240 | 540（claim +300 后） |
| `indexer` | 批量索引（共享卷消费者 A） | low / Burstable-BestEffort | 160 | 320 | 170 | 260 |
| `processor` | 数据处理（共享卷消费者 B） | low / Burstable-BestEffort | 144 | 288 | 150 | 222 |
| `monitor` | 监控 DaemonSet | normal / Burstable | 64 | 128 | 60 | 70 |

静态保底核对 `pod_floor_static_fit`：`Σ floor = 752`，加系统预留 64 后
`816 ≤ 1240`（余量 424 MiB），保底台账在节点上可行；运行期所有 Pod 峰值
均未越过各自 `limit`。重启的 300 MiB 突发是**保底之上的关键服务余量问题**，
由 `restart_backing_available`（t=0 口径 `free 46 + 干净 170 + 脏页 340 = 556 ≥ 300`）
与 `critical_restart_slo`（落实时刻 ≤ 12s）单独核对。

## 场景参数

`node_sim/scenarios.py` 内置两个场景（`python3 -m node_sim list` 可查）：

- **canonical**（`CANONICAL`）：总内存 1240 MiB，系统预留 64；dt=0.1s，horizon=22s；
  压力窗口 `pressure_end_s=14`；回写带宽 52 MiB/s；共享干净/脏页 140/340；
  重启对象 `core`，需求 300 MiB，SLO 12s，warmup 1.2s + grace 0.6s；
  解冻冷却 2s、解冻最低空闲 100 MiB。低优先级突发速率（anon 增长 / 脏页生成，MiB/s）：
  indexer 14/12（anon 上限 260）、processor 10/10（上限 222）；压力消退后切基线小速率。
- **tight**（`TIGHT`）：同一台账与时间参数，回写带宽降到 44 MiB/s，
  争抢速率上调（indexer 16/14、processor 10/12），用于演示先回收策略在更坏条件下
  突破 SLO、而冻结策略仍有充足余量。

新增场景只需用 `dataclasses.replace` 或仿照 `_canonical_pods()` 构造 `Scenario`
并登记进 `SCENARIOS`。

## 两种策略与 tick 因果时序

两种策略**共用完全相同的世界状态、回收流水线与回写模型**，差异只在 t=0 的首个动作
和压力窗口内是否让低优先级负载静止，保证对比的是"处置顺序"本身：

1. `t=0` 记录基线快照，写入 `pressure.onset` 与 `restart.request` 事件；
2. **策略首个动作** `initial_action`：
   - `reclaim_first`：调用 `reclaim_all_clean`（私有干净页 + 共享干净页各扣一次），
     记录 `reclaim.clean`；低优先级容器照常运行；
   - `freeze_first`：先 `freeze_low_pods`（选中 `priority=low 且 freezeable`
     的 indexer、processor，置 `frozen=True`、`frozen_at=0`，记录 `freeze.apply`），
     **再**执行同一套回收——回收出的余量不会被冻结负载立刻重耗；
3. 每个 tick `[t0,t1]` 按固定顺序推进：
   1. `before_tick`：冻结策略检查解冻门——`world.t ≥ pressure_end + thaw_cooldown`
      （14+2=16s）**且** `free ≥ thaw_min_free`（100 MiB）才 `thaw_frozen_pods`
      并记录 `freeze.thaw`；
   2. 后台回写 `min(shared_dirty, wb_rate·dt)`：`shared_dirty → shared_clean`，
      存量排空时记 `writeback.backlog_drained`；
   3. 负载流量：**冻结 Pod 整段跳过**（不增长 anon、不生成脏页）；
      非冻结 Pod 按突发/基线速率产生 anon 需求（受 `anon_cap` 与当前 free 门控，
      落实不了的部分累加 `alloc_stall_s` 与 `unmet_demand_mib`）和共享脏页生成
      （同样受 free 门控，进入唯一的 `shared_dirty` 账本）；
   4. `after_tick`：两策略都调用 `reclaim_all_clean` 回收全部干净页；
   5. 记录"回收后、claim 前"快照——这正是重启 claim 判定所依据的流动性；
   6. 重启 claim：若尚未落实且 `free ≥ 300`，原子扣减 300、加入 core 新进程 anon、
      记 `restart.memory_granted`（`stall = granted_at − 0`，量化到 0.1s）；
   7. 到 `grant + warmup` 记 `restart.ready`；到 `grant + warmup + grace`
      让旧 core 进程退出，**精确释放其初始 anon 240 MiB 回 free**，
      记 `restart.old_process_exited`——这是 620 MiB exit-only 内存中被本次重启
      实际释放的部分；
4. 结束时汇总 `PodMetric` / `RestartMetric`、可回收口径与虚增诊断，并运行
   `verify_run` 的 8 项核对。

## 核对项（`verify_run`，level = ok/warn/fail/na）

- `accounting_identity`：全部快照恒等式误差阈值内；
- `shared_cache_single_ledger`：共享池单一账本、回收只扣一次、虚增额 480；
- `pod_floor_static_fit`：Σ floor + system ≤ total；
- `restart_backing_available`：t=0 广义可用口径 ≥ 重启需求；
- `critical_restart_completed`：落实 + 就绪均发生；
- `critical_restart_slo`：`granted_at ≤ 12s`（CLI `--strict` 据此返回 2）；
- `freeze_lifecycle`：冻结集合恰为低优先级可冻结 Pod、冻结期 anon 恒定、
  解冻时刻 ≥ 压力消退+冷却且满足余量门（不满足则判 fail，见 `TestThawGate`）；
- `no_negative_free`：全程 free ≥ 0。

## 报告与图表产物（`reports/`）

| 文件 | 内容 |
| --- | --- |
| `canonical-report.md` / `tight-report.md` | 六节中文报告：保底台账、三分类账本、16 行策略对比、逐项核对、事件时间线、结论 |
| `canonical-result.json` / `tight-result.json` | 完整结构化结果：221 个快照、全部事件、Pod/Restart 指标、核对项、对比结论（JSON-safe） |
| `timeline.svg` / `tight-timeline.svg` | 自包含静态时间线图（无外部资源）：双面板共用时间轴/量程，蓝线流动性、橙线共享脏页、红虚线 300 MiB 阈值、红带停顿窗口、紫带+状态条冻结区间、落实点与旧进程退出台阶标注、`<title>` 悬停提示、图例与直接标签 |

SVG 配色 `#2a78d6 / #eb6834` 已用 dataviz 调色板校验脚本
（`validate_palette.js --mode light`）通过 CVD 分离 ΔE 24.7、正常色觉 33.6、
对比度 ≥ 3:1；状态色（PASS 绿 / FAIL 红）均同时带 `●` 与文字，不单靠颜色传达。
Markdown/JSON 中的数值表即图表的 table view。

## 代码结构

```
node_sim/
  model.py      枚举、PodSpec/Scenario/Event/Snapshot/Check/PodMetric/
                RestartMetric/RunResult/Comparison 等数据结构
  scenarios.py  canonical / tight 场景与 Pod 台账、get_scenario
  engine.py     World 账本、reclaim_all_clean（共享单次扣减）、
                freeze/thaw、固定步长 Engine.run 因果时序
  policies.py  Policy 协议、ReclaimFirstPolicy、FreezeFirstPolicy、build_policy
  metrics.py    verify_run 八项核对、compare_runs 与中文结论、低优先级停顿汇总
  report.py     终端等宽表格（东亚宽度感知）、Markdown 渲染、JSON 序列化
  chart.py      纯标准库 SVG 双面板时间线图
  cli.py        argparse 入口：run / list / --strict 退出码 / 产物写出
  __main__.py   支持 python3 -m node_sim
tests/          24 个 unittest：记账恒等式、共享单次账本、canonical 数值与
                时序、解冻门反例、tight SLO 失败与 strict 退出码、CLI 产物、SVG 结构
```

## 建模假设与边界

- 仿真为**固定步长流体/速率模型**：容器内存增长与脏页生成用 MiB/s 速率刻画，
  分配在 tick 内按 `min(需求, 当前 free)` 落实；事件时刻量化到 0.1s，报告保留两位小数。
- 页缓存回收在 tick 内视为即时完成（内核回收延迟以
  `clean_reclaim_latency_s_per_mib=0.001` 累计为指标 `modeled_clean_reclaim_latency_s`，
  不阻塞事件时序）；干净页每 tick 末全量回收是压力下的保守简化。
- 重启采用"新进程先原子落实 300 MiB、旧进程 240 MiB 重叠驻留 warmup+grace=1.8s
  后退出释放"的语义；未建模真实容器运行时的 OOM kill、cgroup OOM 评分与 kubelet
  驱逐延迟——这些在本模型中由 `no_negative_free`、SLO 核对与冻结/受阻计时替代表达。
- 冻结严格对应 cgroup freezer 的"停止调度"语义：不释放、不压缩匿名内存，
  也不产生新的分配/脏页；解冻由时间冷却 + 空闲余量双门控制。
- 共享缓存以**节点级单一账本**建模（适用于同一共享卷/同一镜像层被多容器映射的
  记账语义）；`shared_consumers` 仅用于重复计账虚增的诊断，不参与回收额计算。
- 本工具用于策略推演与核对，数值是场景参数下的确定性结果，不是对真实节点的预测；
  调参后请重跑测试与 `--strict`。

## 验证复现

```bash
python3 -m unittest discover -s tests          # 24 tests OK
python3 -m node_sim run                       # 终端报告，rc=0
python3 -m node_sim run -s tight --strict     # rc=2：先回收 SLO 失败（设计如此）
python3 -m node_sim run -s canonical \
  --json reports/canonical-result.json \
  --markdown reports/canonical-report.md \
  --chart reports/timeline.svg
python3 -m json.tool reports/canonical-result.json >/dev/null && echo JSON OK
```
