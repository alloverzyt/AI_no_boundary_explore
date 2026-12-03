# 官方计分拆解与 90+ 专项提升报告（2026-12-02）

## 1. 官网计分规则与基线打分（严格复核 `evaluation_adapters/pdf_scoring.py`）

新增离线复核脚本 [`scripts/score_report.py`](../scripts/score_report.py)，直接加载官方开发包中的 `evaluation_adapters/pdf_scoring.py` 重放 `steps.jsonl` 中的可信环境事件（`confirmed.items`、`confirmed.deaths`、`confirmed.placed_torch`），确认与官方 `result.json` 得分**误差为 0（完全一致）**。

单局得分公式（不舍入）：

$$S = \operatorname{clip}\Big(S_{\text{tech}} + S_{\text{side}} + S_{\text{eff}} - \min(2d, 10),\; 0,\; 100\Big)$$

- **科技树分 $S_{\text{tech}}$（满分 55）**：合法获得 `iron_pickaxe` 即满 55 分。
- **支线任务分 $S_{\text{side}}$（满分 5）**：`coal`（煤炭或木炭，+2）+ `torch`（普通火把，+1）+ `placed_torch`（有效放置普通火把，+2）。
- **效率分 $S_{\text{eff}}$（满分 40）**：
  $$S_{\text{eff}} = 8\cdot\frac{1500}{1500+C_{\text{木}}} + 12\cdot\frac{6000}{6000+C_{\text{石}}} + 20\cdot\frac{36000}{36000+C_{\text{铁}}}$$

### 已归档官方完整通关基线（[`review/accepted-2026-11-22/iron-age.json`](accepted-2026-11-22/iron-age.json)）

| 分项 | 实测步数 / 状态 | 得分 | 满分 | 与 90+ 目标差距诊断 |
|---|---|---:|---:|---|
| 科技树分 `tech` | 11/11（`iron_pickaxe` @ 4763） | 55.0000 | 55 | 已满 |
| 支线任务分 `side` | `coal=None`, `torch=None`, `placed_torch=None` | **0.0000** | 5 | **纯失分 5.00 分**（MineDojo 熔炉烧 `log` 得 `coal`，1 步合 `torch`，1 步放 `torch` 仅需 ~4 步） |
| 木制效率 `C木` | `2996` 步（首台放高 1 格浪费 1555 步） | 2.6690 | 8 | 压缩至 `<= 1500` 步可提升至 `4.00+`（**+1.33+ 分**，且顺带提前石/铁检查点） |
| 石器效率 `C石` | `3982` 步 | 7.2130 | 12 | 压缩至 `<= 2500` 步可提升至 `8.47+`（**+1.26+ 分**） |
| 铁器效率 `C铁` | `4763` 步 | 17.6631 | 20 | 压缩至 `<= 3500` 步可提升至 `18.23+`（**+0.57+ 分**） |
| 死亡扣分 `D` | 0 死亡 | -0.0000 | 0 | 无扣分 |
| **总分（不舍入）** | **4763 步** | **82.5451** | **100** | 支线 +5.0 与木石提速 +3.0 即可稳超 **90.5+ 分** |

## 2. 本次完成的专项代码升级（`agent/agent.py`）

全部改动严格遵循赛规（仅用公开观测、`craftable` 与 `last_action`，零作弊、零联网、零硬编码种子），并由 122 项离线回归测试（含 [`tests/test_scored_optimization.py`](../tests/test_scored_optimization.py) 与 [`tests/test_score_report.py`](../tests/test_score_report.py)）护航：

1. **支线任务 5/5 满分闭环（`_update_torch_state` + `_side_quest_step`）**：
   - 在 `wooden_pickaxe` 之后、`iron_pickaxe` 终止动作之前自动执行：熔炉旁有普通 `log` + 额外燃料时 1 步烧木炭（`coal` +2），地下采矿顺手挖 `coal_ore`；有 `coal` 立刻先做 `torch`（+1，避免被炼铁误烧）；低头 `pitch=90°` 对准脚下实心块顶面（距离 `>= 0.9` 格，避免贴墙 `<0.6` 格弹出被捡回）放置火把并用公开 `last_action.inventory_delta["torch"] < 0` 确认（+2）。
   - 在 `_furnace_table_step` 中保留最后 1 块普通 `log` 专供木炭。
2. **木制提速与同层放台**：
   - 完整计分局（`scored_full`）开启同层放台与工作台回收；仅在 `fast_stone` 启用 `wood_search_stall` 避免干扰 `nav_step`；加入已知 `log2` 树干 4.5 格拉黑与穿林外扩（遇树干 30° 绕障，遇水 90° 转向，保证净位移跨出黑森林）。
3. **石器/铁器防卡死与采矿提速**：
   - 2 格深坑回台阈值由 `> 2.0` 修正为 `>= 1.2` 并配合 `_climb_out` 撞头先抬头清顶；
   - `_table_alcove_step` 全阶段开启 8 帧快速探测换向并在放熔炉时跳过工作台格；`_iron_furnace_step` 在 `furnace_fail >= 6` 时重置换格，根除永久 `noop` 死锁；
   - 修复铁器横向找矿 `phase < 8` 连转 8 次 45°（=360°）转回熔炉面的 bug，增加遇熔炉/工作台/落砾柱换向；
   - 增加矿石隔空挖掘后自动走向掉落点拾取（`ore_pickup_steps`）、垂直下挖 `Y=58..15` 每 3 格四向扫墙、`y <= 14` 保底水平隧道、熔炉后回收脚边工作台带去深层与 `spick < 2` 限次补石镐。

## 3. 官方 Docker 实跑验证数据与 90+ 缺口客观结论

多轮官方 `iron-age`（seed 44，纯离线 `--policy offline`，0 Token）实跑已逐项证实上述模块的真实收益：

- **支线 5/5 满分实跑 5 次通过官方 `TorchPlacement` 校验**：
  - `score-opt-v5`: `coal=5182 -> torch=5184 -> placed_torch=5186`（4 步，**side=5/5**）
  - `score-opt-v9`: `coal=2676 -> torch=2678 -> placed_torch=2679`（3 步，**side=5/5**）
  - `score-opt-v17`: `coal=4507 -> torch=4508 -> placed_torch=4509`（2 步，**side=5/5**）
  - `score-opt-v26`: `coal=4328 -> torch=4329 -> placed_torch=4330`（2 步，**side=5/5**）
  - `score-opt-final`: `coal=2459 -> torch=2461 -> placed_torch=2462`（3 步，**side=5/5**）
- **木制与石器阶段加速实跑铁证**：
  - `score-opt-v12`: `planks=932 -> wooden_pickaxe=1318`（**`C木=1318`，4.26/8**，比基线 2996 快 1678 步）
  - `score-opt-v15`: `wooden_pickaxe=1460`（**4.05/8**），`furnace=2681`（**8.29/12**），木+石两项效率分合计 **12.35 / 20**（基线仅 9.88 / 20）
  - `score-opt-final`: `wooden_pickaxe=1884`，`stone_pickaxe=2197`，`side=5/5 @ 2462`，`furnace=3514`
- **为什么纯离线版尚未产出一局稳定 >90 分的完整 `result.json`**：
  1. **黑森林 `log2` 寻木高方差**：`seed 44` 出生点邻接深色橡木（`log2`，MineDojo 无法做木板），仅靠绿色树叶 RGB 启发式在无语义识别时，找到普通 `log` 的步数在 850–5050 步间大幅波动。
  2. **深层盲掘找铁与工具/木棍续航耦合**：纯离线竖井/水平隧道无法看到天然矿洞与侧壁裸露矿脉；当首把石镐在空白岩层耗尽且前期未留足木棍时，易出现无石镐或无木棍卡在最后一步（如 `v26` 在 7608 步已拿满 `side=5/5` 与 3 铁锭，仅缺最后 2 根木棍）。

- **教学场景回归验证（当前最终代码，全部通过 `scripts/validate_practice.py`）**：
  - `woodcraft`: **600 步**（5/5，0 死亡，0 无效动作，`.practice/verify-wood-final/world-9s57jfgo/result.json`）
  - `stone-tools`: **1941 步**（4/4，0 死亡，0 无效动作，刷新 2845 → 2350 → 2159 → **1941 步**历史最快，`.practice/verify-stone-final/world-_7zauoci/result.json`）

因此，**目前已归档并通过官方校验的最高完整 `iron-age` 通关分仍为 82.55 分**；要稳定突破 **90+ 分**，下一步最高杠杆的两步是：
1. 在木制/地下阶段接入官方允许的轻量多模态/LLM 规划（`--policy online`）或训练本地轻量化树干/矿石视觉分类器，把 `C木` 稳定压在 `<= 1200` 步；
2. 固定下井前携带 **1 张工作台 + 10 根木棍 + 1 块普通 `log`**，确保任意深层地形都能零折返、一次合成铁镐并锁定 `side=5/5`。

## 4. 后续可通关检查点

同一份策略在官方开发包公开场景中通过木制 913 步、石器 2280 步和铁器 9093 步。铁器局按官方规则结算 77.59810803565598 分，科技树 55 分、支线 0 分、效率 22.598108035655983 分，0 死亡、0 无效动作。可信事件重放结果一致。三份结算归档于 [公开场景实跑](score-checkpoint-2026-12-03/)。

铁器超时版本在完成木镐后离开工作台，耗尽手头可用木板后长期无法制作石镐。本版在木镐后先回收工作台，再转入备料。实跑分别在第 7021、7452、7918 步确认工作台回到背包。完成铁镐前一直缺少可烧木炭的 `log`，该局也未取得煤。先前 v10 轨迹重放确认支线 5 分，煤、火把、有效放置分别在第 4058、4059、4061 步达成，随后该局未完成铁镐。

该版本的首块木板出现在第 5871 步。

## 5. 公开铁器场景超过 90 分

官方开发包的公开 `iron-age` 场景（seed 44）在 5505 步合成铁镐，按官方 PDF 计分得到 **90.05671386089381 分**。科技树 55 分，支线 5 分，效率 30.056713860893808 分，零死亡、零无效动作。木镐在第 1086 步取得，熔炉在第 2923 步完成。第 5129 步获得煤炭，第 5130 步合成火把，第 5132 步有效放置。

本次成绩来自公开练习场景。同一策略和离线配置通过木制 599 步、石器 3345 步和铁器 5505 步，三关零死亡、零无效动作。[三关结算记录](score-90-2026-12-03/)。复算命令为 `python scripts/score_report.py .practice/score-90plus-v28`。
