# AI 无界杯 · 赛道 B

MineDojo 世界探索智能体，从空背包采集资源并合法制作铁镐。项目入口见[策略](agent/)、[回归测试](tests/)、[赛事资料](比赛资料库/)和[技术报告材料](report/)。

## 提交文件与验证结果

- **[下载代码包 agent.zip](agent.zip)**（SHA-256 `0b6815d00a138c68c048063be1ef095d8f2d04de452a09559e1feab43723fc20`）。包根目录包含入口、离线配置、依赖模块和技术路线。
- **[下载技术报告 PDF](report/技术报告.pdf)** · [可编辑原稿](report/技术报告.md) · [提交清单](report/提交清单.md)。
- 公开完整铁器场景（seed 44）独立启动八局，**8/8 完成铁镐，7/8 达到 90 分**。追加五局均分 91.23，最低 86.31。木制、石器教学关均完成全部目标。[逐局官方结算及复核命令](review/stability-2026-12-05/README.md)

## 本地练习

需要 Python 3.11 和可运行 Linux 容器的 Docker。以下命令适用于 Windows PowerShell 和 Linux。在仅提供 `python3` 的环境中替换命令名即可。

```text
python -m unittest discover -s tests -q
python scripts/practice_runner.py run --stage stone-tools --output .practice/stone-01
python scripts/practice_runner.py run --stage iron-age --output .practice/iron-01
```

每次 `run` 自动生成离线智能体包、运行官方场景并验证结果。每次使用新的输出目录，保留 `runner.json`、包哈希、官方结果和轨迹。可选阶段为 `woodcraft`、`stone-tools` 和 `iron-age`。默认使用官方 Docker 镜像。

```text
python scripts/practice_runner.py validate --stage stone-tools --output .practice/stone-01
```

单独运行发布 ZIP 时，在仓库根目录执行 `python scripts/practice_runner.py run --stage iron-age --package agent.zip --output .practice/release-iron-01`。单独打包、复用开发包参数见[练习入口](scripts/practice_runner.py)。

可对多次铁器实跑统一设定验收门槛（每局都须有官方分数，并与可信事件重放吻合；不取均值、不四舍五入）：

```text
python scripts/score_report.py --min-score 90 .practice/iron-01 .practice/iron-02 .practice/iron-03
```

在同一公开种子上多跑只能验证复现性，不能替代跨种子或正式场景验证。历史单局 90.0567 分及计分拆解见[成绩记录](<review/SCORE_OPTIMIZATION_2026-12-02.md#L77-L81>)，后续复跑见[稳定性记录](<review/SCORE_STABILITY_2026-12-04.md>)。

## 已验收基线

| 官方场景 | 种子 | 步数 | 达成 |
|---|---:|---:|---|
| `stone-tools` | 43 | 2845 | 4/4，制作熔炉 |
| `iron-age` | 44 | 4763 | 11/11，制作铁镐 |

两局均无死亡或非法动作。基线包和结果见[验收归档](<review/accepted-2026-11-22/>)。本轮步数诊断与候选结果见[步数优化记录](<review/STEP_OPTIMIZATION_2026-11-23.md>)。架构与历史失败分析见[技术记录](<TECHNICAL_STATUS.md>)和[审查目录](<review/>)。赛事资料为只读参考。
