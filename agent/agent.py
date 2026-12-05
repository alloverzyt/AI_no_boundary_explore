"""规则版基线 Agent v7 —— 不调用模型、不耗 Token 的确定性状态机。

v7 相对 v6 的两处结构性修正（来自 stone-tools 的失败轨迹 world-hjh6fiw1）：

  1. **边采集边制作（优先级阶梯）**
     v6 是串行状态机：先攒够 3 个原木才进入制作阶段。但 1500 步预算里
     只够砍到 1 个原木，于是制作阶段永远进不去（制作次数 = 0）。
     v7 改成：只要背包里有 1 个原木就先做木板，有任何可做的立刻做，
     做不了才回去采集。

  2. **打木头时抬头够上层**
     v6 日志里出现 8 次 `attack burst on wood (d=1.9)`——最下面那格原木被
     打掉后，树干变成悬空的上层原木，平视的准星够不到。v7 每 4 次攻击
     抬眼一次（+30 度），沿树干向上吃。

动作编码（8 维）：
    [0] 前后 0/1/2   [1] 左右 0/1/2   [2] 跳/潜/冲 0..3
    [3] 俯仰 0..24（12=不变，每档 15 度）
    [4] 偏航 0..24（12=不变）
    [5] 操作 0无/1用/2丢/3攻击/4制作/5装备/6放置/7销毁
    [6] 制作/冶炼物品编号（action_items.json）
    [7] 背包槽位 0..35
"""
import math

from minecraft_actions import craft_action, slot_action

try:                      # 离线视觉模块（可缺失，缺失则退化为纯规则）
    import vision
except Exception:
    vision = None

try:                      # ReAct 规划层（无密钥时自动降级为启发式）
    import planner
except Exception:
    planner = None

PLAN_INTERVAL = 40        # 每 40 个环境步问一次规划器
HEADING_TTL = 240         # 航向上锁后至少直行这么多步才允许重新问方向
NAV_STILL_LIMIT = 12      # 连续「每步零位移」多少帧算被挡住
LOG_PICKUP_STEPS = 16     # 原木打掉后走向掉落物捡起的步数（PR6 掉落实测 2~4 格）
WOOD_BREAK_HITS = 55      # wood 连续攻击阈值：公开轨迹真破坏 60-67 次，假破坏仅 8-10 次
FURNACE_PREP_LIMIT = 120   # 石镐后、熔炉前：浅层为便携台找木/补料的有界步数
FURNACE_RETURN_LIMIT = 120  # 深井无台无料时：回台/向上兜底的有界步数

# ---------------------------------------------------------------- 模式开关
# STABLE=True 时关闭所有"实验性"行为，回到已验证 533 步 5/5 的配置：
#   * 不调用模型规划层
#   * 不做贴脸障碍挖穿 / 水绕行
#   * 视觉不做"看得远才采信"的闸门
# 这样保证提交版稳定；实验特性由 STABLE=False 打开。
STABLE = False


# ---------------------------------------------------------------- 常量区
LOG_BLOCKS = ("wood", "log", "oak_log", "birch_log", "spruce_log", "jungle_log", "acacia_log")
STONE_BLOCKS = ("stone", "cobblestone", "andesite", "granite", "diorite")
IRON_BLOCKS = ("iron_ore",)
OBSTACLES = ("leaves", "plant", "vine", "grass_fern")
UNBREAKABLE_BLOCKS = ("bedrock", "barrier", "command_block", "end_portal_frame")
LIQUID_BLOCKS = ("water", "flowing_water", "lava", "flowing_lava")
COAL_BLOCKS = ("coal_ore", "coal")
FUEL_ITEMS = ("coal", "charcoal", "coal_block", "log", "log2", "wood", "planks", "stick")
DIG_STALL_LIMIT = 120     # 连续有效攻击但无公开进展 -> 有界退出竖井（原木约需 60~80 下）
IRON_TUNNEL_LEVEL = 40
# Eight headings at each pitch, including steep angles for ore sharing a
# vertical face with the block just harvested.
IRON_VEIN_PITCHES = (0, 30, -30, 60, -60)
IRON_VEIN_HEADINGS = 8
IRON_VEIN_SCAN_STEPS = len(IRON_VEIN_PITCHES) * IRON_VEIN_HEADINGS

REACH = 4.0
STUCK_WINDOW = 8
STUCK_EPS = 0.6


def _is_any(name, group):
    name = (name or "").lower()
    return any(g in name for g in group)


class Agent:
    # ------------------------------------------------------------ 生命周期
    def configure(self, config):
        self.config = config
        self.settings = config.get("agent", {})
        # ReAct 规划层：有可用模型配置就用模型，否则降级为启发式（绝不抛异常）
        self.planner = None if STABLE else (planner.make_planner(config) if planner else None)

    def reset(self, goal):
        self.goals = list(goal or [])
        self.fast_stone = set(self.goals) == {"wooden_pickaxe", "cobblestone", "stone_pickaxe", "furnace"}
        self.scored_full = "iron_pickaxe" in self.goals
        self.ticks = 0
        self.scan = 0
        self.history = []
        self.leaf_streak = 0
        self.hit_count = 0
        self.table_placed = False
        self.table_pos = None
        self.table_reclaim_steps = 0
        self.table_reclaim_target = None
        self.table_reclaim_hits = 0
        self.carry_reclaim_done_wood = False
        self.carry_reclaim_done_furnace = False
        self.carry_reclaim_done_stone = False
        self.carry_reclaim_stage = None
        self.plan = None
        self.plan_ttl = 0
        self.plan_used = 0
        self.heading_lock = False
        self.heading_steps = 0
        self.nav_state = "moving"
        self.nav_anchor = None
        self.nav_count = 0
        self.nav_turns = 0
        self.nav_move_after_scan = 0
        self.acq_state = "track"
        self.acq_turns = 0
        self.acq_moves = 0
        self.no_sight = 0
        self.lock_key = None
        self.lock_hits = 0
        self.lock_grace = 0
        self.stuck_steps = 0
        self.obstacle_tries = 0
        self.blocked = 0
        self.blocked_attack = 0
        self.escape = 0
        self.look_around = 0
        self.vision_spin = 0
        self.arb_cd = 0
        self.arb_sign = 0
        self.arb_agree = 0
        self.walk_anchor = None
        self.walk_anchor_steps = 0
        self.walk_state = "normal"
        self.walk_count = 0
        self.dig_fail = 0
        self.dig_stall = 0
        self.dig_escape = 0
        self.dig_last_key = None
        self.place_walk = 0
        self.tbl_wait = 0
        self.tbl_steps = 0
        self.relocate = 0
        self.tries = 0
        self.table_pending = False
        self.table_pending_slot = None
        self.table_confirm_wait = 0
        self.table_fail = 0
        self.table_abandon_logged = False
        self.table_recover = None
        self.dep_fail = 0
        self.spare_table = False
        self.spare_deadline = None
        self._walk_hist = []
        self._wp_busy = False
        # 短窗位移进度：anchor 净位移小可能是在走曲线，不能据此判卡住。
        self.nav_last = None
        self.nav_still = 0
        self.nav_sidestep = 0
        # PR6 根因：木块打掉后掉落在 2~4 格外，旧逻辑直接走开不捡，
        # 1500 步里打掉多根原木却只拿到 2 个。这里记录正在打的原木块，
        # 打掉后朝掉落点前进一段把物品真正收进背包。
        self.wood_key = None
        self.wood_hits = 0
        self.wood_relocate_steps = 0
        self.wood_search_anchor = None
        self.wood_search_stall = 0
        self.next_log2_relocation = 8
        self.bad_tree_centers = []
        self.last_wood_target = None
        self.log2_streak = 0
        self.last_log2_count = 0
        self.last_good_wood_count = 0
        self.last_normal_log_count = 0
        self.trunk_probes = []
        self.trunk_probe_budget = 0
        self.charcoal_trunk = None
        self.escape_start = None
        self.escape_yaw = 0.0
        self.escape_last_pos = None
        self.escape_stall = 0
        self.wood_explored_cells = set()
        self.pickup_steps = 0
        self._pickup_base_log = 0
        self.pickup_target = None
        self.recent_log_drop = None
        self.pickup_last_pos = None
        self.pickup_stall = 0
        self.pickup_blocked = 0
        self.dig_walk_last = None
        self.dig_walk_stall = 0
        self.dig_walk_turns = 0
        self.shallow_mine = None
        self.furnace_prep_steps = 0
        self.furnace_return_steps = 0
        self.furnace_return_last = None
        self.pillar = None
        self.pillar_failures = 0
        self.alcove = None
        self.alcove_steps = 0
        self.alcove_probe_misses = 0
        self.alcove_table_pos = None
        self.pending_alcove_floor = None
        self.furnace_pending = False
        self.furnace_pending_slot = None
        self.furnace_confirm_wait = 0
        self.furnace_fail = 0
        self.furnace_pos = None
        self.furnace_placed = False
        self.fuel_search_steps = 0
        self.iron_search_steps = 0
        self.gravel_hits = 0
        self.iron_wall_scan_y = None
        self.iron_wall_scan_steps = 0
        self.iron_stair = None
        self.iron_tunnel_anchor = None
        self.iron_tunnel_stall = 0
        self.iron_tunnel_phase = "head"
        self.iron_tunnel_steps = 0
        self.iron_tunnel_moves = 0
        self.iron_level_search_steps = 0
        self.iron_search_level = IRON_TUNNEL_LEVEL
        self.iron_vein_scan = 0
        self.last_raw_iron = None
        self.ore_key = None
        self.ore_hits = 0
        self.ore_pickup_steps = 0
        self.ore_pickup_target = None
        self.ore_pickup_base = 0
        self.ore_pickup_last_pos = None
        self.ore_pickup_stall = 0
        self.coal_seen = False
        self.torch_seen = False
        self.torch_placed = False
        self.torch_pending = False
        self.torch_confirm_wait = 0
        self.torch_fail = 0
        self.torch_place_steps = 0
        self.charcoal_log_steps = 0
        if not STABLE and planner:
            self.planner = planner.make_planner(getattr(self, "config", {}))
        pl = getattr(self, "planner", None)
        self.log("reset goals=%s planner=%s" % (self.goals, type(pl).__name__ if pl else "none"))

    @staticmethod
    def log(msg):
        print("[agent] " + msg, flush=True)

    # ------------------------------------------------------------ 观测解析
    @staticmethod
    def _durability(inventory, item):
        values = [row.get("cur_durability") for row in inventory
                  if row.get("item_id") == item and row.get("cur_durability", -1) >= 0]
        return min(values) if values else None

    @staticmethod
    def inv(obs):
        counts, slots, equipped = {}, {}, {}
        for row in obs.get("inventory", []):
            name = row["item_id"]
            slot = int(row["slot"])
            counts[name] = counts.get(name, 0) + int(row["quantity"])
            # 同一个 item_id 可能占多个槽位（例如捡到/合成出第二把镐）。
            # 不能盲信最后一行：若已装备行在前，未装备行在后，旧写法会把
            # equipped 覆盖回 False，导致每步都重复 equip、永远不攻击；
            # 也不能固定首槽，否则 equipped 行不是首槽时会反复切到未装备槽。
            # 聚合规则：同名任一槽位已装备即视为已装备，slots 指向已装备槽；
            # 全都没装备时 slots 保持首个可用槽。
            if bool(row.get("equipped")):
                equipped[name] = True
                slots[name] = slot
            else:
                equipped.setdefault(name, False)
                slots.setdefault(name, slot)
        return counts, slots, equipped

    @staticmethod
    def hit(obs):
        return obs.get("crosshair_hit") or {}

    # ------------------------------------------------------------ 动作构造
    @staticmethod
    def noop(obs):
        return list(obs["noop_action"])

    def turn(self, obs, amount=1):
        a = self.noop(obs)
        a[4] = max(0, min(24, 12 + amount))
        return a

    def walk(self, obs, forward=1, jump=False):
        a = self.noop(obs)
        a[0] = forward
        if jump:
            a[2] = 1

        # Navigation recovery is owned by ``walk_policy`` and ``nav_step``.
        # Do not run a second watchdog here: calling nav_step from walk would
        # advance its phase timer twice and could recurse through walk_policy.
        return a

    def attack(self, obs):
        a = self.noop(obs)
        a[5] = 3
        return a

    def pitch(self, obs, amount):
        a = self.noop(obs)
        a[3] = max(0, min(24, 12 + amount))
        return a

    def aim_pitch(self, obs, target_deg):
        """把俯仰**绝对**瞄准到 target_deg（度）。

        实测结论（来自 world-_qtp1qi0 轨迹）：
            action[3] = 12 + k 时，pitch 变成 +15k 度；
            **正 pitch = 低头**（准星会命中 grass_block），负 pitch = 抬头。
        之前的 bug：想抬头却一直发正数，结果把视线压到 90 度盯着地面，
        所以 1500 步里一次都没看到树。
        """
        cur = float((obs.get("orientation") or {}).get("pitch", 0.0))
        steps = int(round((target_deg - cur) / 15.0))
        a = self.noop(obs)
        a[3] = max(0, min(24, 12 + steps))
        return a

    # ------------------------------------------------------------ 卡住检测
    def is_stuck(self, obs):
        pos = obs.get("position") or [0, 0, 0]
        self.history.append(tuple(round(float(v), 2) for v in pos))
        if len(self.history) > STUCK_WINDOW:
            self.history.pop(0)
        if len(self.history) < STUCK_WINDOW:
            return False
        xs = [p[0] for p in self.history]
        zs = [p[2] for p in self.history]
        return (max(xs) - min(xs)) < STUCK_EPS and (max(zs) - min(zs)) < STUCK_EPS

    # ------------------------------------------------------------ 通用子策略
    def _block_key(self, hit):
        """用命中方块的坐标当"目标指纹"，用于判断是否还在打同一格。"""
        if hit.get("block_distance") is None:
            return None
        return (hit.get("traced_block_x"), hit.get("traced_block_y"), hit.get("traced_block_z"))

    def seek_and_break(self, obs, group, tag, up_scan=False, explore=False):
        """找方块 -> 靠近 -> **持续攻击**打掉。

        v11 的核心修正（来自人工看回放的结论）：
            Minecraft 的方块破坏进度是**连续**的，中途转向/改俯仰会**重置进度**。
            v10 的写法是「攻击2次 → 抬头1次」交替，等于每次都从头开始挖，
            所以 974 次攻击一个树叶都没破。
            现在改成：一旦锁定目标，就**连续攻击**（默认 40 次），
            期间绝不插入任何转向或俯仰动作。
        """
        hit = self.hit(obs)
        target = (hit.get("block_name") or "")
        dist = hit.get("block_distance")
        key = self._block_key(hit)

        # 原木被打掉（准星已换格）-> 朝原方向走几步把掉落物捡起来。
        # 阈值必须足够高：stone-v4 公开轨迹里真破坏需 60-67 次连续攻击，
        # 而 65/70 次“换格”只是 8-10 次攻击后的假破坏（跳起/准星滑到树叶），
        # 旧阈值 8 会在这 65 次假事件上启动 pickup 并打断连击。
        if (tag == "wood" and self.wood_key is not None
                and key != self.wood_key and self.wood_hits >= WOOD_BREAK_HITS):
            self._start_log_pickup(obs)
            return self.walk(obs, forward=1), True

        # ① 目标在攻击距离内 -> 持续连击（不转向、不抬头）
        if (_is_any(target, group) or _is_any(target, OBSTACLES)) and dist is not None and dist <= REACH:
            if (tag == "wood" and getattr(self, "scored_full", False)
                    and _is_any(target, group) and key is not None and key[0] is not None):
                if any(math.hypot(key[0] - bx, key[2] - bz) <= 4.5
                       for bx, bz in getattr(self, "bad_tree_centers", ())):
                    self.lock_key = None
                    self.lock_hits = 0
                    self.wood_key = None
                    self.wood_hits = 0
                    return self.turn(obs, amount=4), False
                self.last_wood_target = (key[0], key[2])
            # PR6 根因：原木破坏耗时约 65 帧。先记下正在打的木块；一旦准星
            # 换到别的方块（说明这一格被打掉），就走向掉落点捡物品 —— 否则
            # 掉落物留在 2~4 格外，背包永远拿不到（云端 3/5、本地 run2 3/5）。
            if tag == "wood" and _is_any(target, group):
                if key == self.wood_key:
                    self.wood_hits += 1
                else:
                    self.wood_key = key
                    self.wood_hits = 1
            # 目标换了（上一格已打掉）就重置连击计数
            if key != getattr(self, "lock_key", None):
                self.lock_key = key
                self.lock_hits = 0
                self.log("LOCK on %s at %s (d=%.1f)" % (target, key, float(dist)))
            self.lock_hits = getattr(self, "lock_hits", 0) + 1
            if self.lock_hits > 200:         # 极端保护：手打原木约需 60~80 下，留足余量
                self.lock_key = None
                self.lock_hits = 0
                # 咬穿树冠：整整咬穿 200 下还只是树叶，说明树干在更高处，
                # 抬头 25 度继续咬，才可能露出 wood（否则永远停在树冠层）。
                if _is_any(target, ("leaves", "spruce_leaves", "oak_leaves",
                                     "birch_leaves", "jungle_leaves", "acacia_leaves",
                                     "dark_oak_leaves", "leaves2")):
                    self.log("chew leaves -> look up for trunk")
                    return self.aim_pitch(obs, -25), True
                return self.turn(obs, amount=3), True
            return self.attack(obs), True

        # 连击中断（目标丢失）-> 清状态
        self.lock_key = None
        self.lock_hits = 0

        # ② 目标可见但太远 -> 靠近（卡住时以跳跃为主，每 6 步强制大转向）
        if _is_any(target, group) and dist is not None:
            return self.walk_policy(obs), True

        # ②.5 贴脸障碍 -> 先跳，跳不过再斜向上挖（仅在"长时间没找到目标"后启用）
        #     实测教训：这套逻辑若对所有场景生效，会破坏木制阶段
        #     （woodcraft 复验从 5/5 掉成 0/5，因为它把"站在树旁"也当成障碍去挖）。
        #     所以用 self.scan > 400 做闸门：木制在 274 步就找到树，不会触发；
        #     只有像石器场景那样找了很久还没目标，才启用探索性行为。
        late = explore            # 仅找矿阶段启用探索性行为
        if late and dist is not None and dist <= 2.0 and target not in ("", "none_in_range"):
            self.obstacle_tries = getattr(self, "obstacle_tries", 0) + 1

            # 阶段 1：先尝试「跳过障碍」（最多 8 次）
            if self.obstacle_tries <= 8:
                return self.walk(obs, forward=1, jump=True), False

            # 阶段 2：跳不过去 -> 挖一条**斜向上**的通道翻过去
            #   s6 的教训：斜向下挖会掉进地下/水里（实测命中 water 5613 次、
            #   Y 掉 7 格却什么也没得到）。往上挖才能翻过土坎继续前进。
            cur = float((obs.get("orientation") or {}).get("pitch", 0.0))
            if cur > -20:
                return self.aim_pitch(obs, -25), False      # 抬头 25 度

            key = self._block_key(hit)
            if key != getattr(self, "lock_key", None):
                self.lock_key = key
                self.lock_hits = 0
                self.log("dig up-slope through %s at %s" % (target, key))
            self.lock_hits = getattr(self, "lock_hits", 0) + 1
            if self.lock_hits > 120:
                # 这段挖不动就换个方向，避免死磕
                self.lock_key = None
                self.lock_hits = 0
                self.obstacle_tries = 0
                return self.turn(obs, amount=6), False
            return self.attack(obs), False
        self.obstacle_tries = 0

        # ③ 没有目标 -> 边走边扫
        #    【木制阶段】恢复已验证可通关的局部游走参数（world-tg7tyhw4, 629 步 5/5）：
        #    每 16 步微调俯仰、每 40 步转 45 度、其余全速前进。
        #    注意：不要在这里加脱困逻辑——脱困的转向会让它离开出生点附近的林地。
        self.scan += 1

        # ===== 贴脸障碍兜底：连续顶住就开挖 =====
        # 实测（world-5a2yhrqc）1492 步全在前进、准星 1383 次是 2 格内的草方块、
        # 0 次攻击 —— 就是撞在坡上，视觉又误判"树在正前方"。这里直接挖穿。
        # 距离阈值放到 3.0、且只有真正看不到近处方块时才清零：
        # 实测 world-g3n7c7_v 里距离在 2.0 附近抖动，计数器被反复清零，
        # 6000 步只攻击 19 次，位移仅 3×8 格。
        if explore and (not STABLE) and dist is not None and dist <= 3.0 and target not in ("", "none_in_range"):
            if target in ("water", "lava", "flowing_water", "flowing_lava"):
                self.blocked = 0
                return self.turn(obs, amount=6), False
            self.blocked = getattr(self, "blocked", 0) + 1
            if self.blocked > 8:
                # 同样要超时：连续打 40 下还没打通 -> 放弃这条通路，转 90 度换方向
                self.blocked_attack = getattr(self, "blocked_attack", 0) + 1
                if self.blocked_attack > 40:
                    self.blocked_attack = 0
                    self.blocked = 0
                    self.log("blocked attack timeout(40) -> turn away")
                    return self.turn(obs, amount=6), False
                return self.attack(obs), False
        elif dist is None or target in ("", "none_in_range") or dist > 4.5:
            self.blocked = 0
            self.blocked_attack = 0

        # ===== ReAct 规划层：周期性问一次"该往哪走/该干什么" =====
        # 规则层负责执行，模型只负责高层决策；模型不可用时 planner 为 None，
        # 自动退回后面的启发式搜索。
        # 只在「眼前没有可挖目标」时才问模型：
        # 实测准星盯着近处方块时，模型容易耗尽输出预算返回空（finish=length），
        # 而这种情形规则层本来就能直接处理（挖 / 清障），不必浪费 token。
        if self.planner is not None and (dist is None or dist > REACH):
            try:
                # ---- 航向锁定：模型只在"航向失效"时改方向 ----
                # 实测同一观测模型常连续回 walk，每 40 步重问一次等于每 40 步推翻方向，
                # 这是此前成绩方差大的主因。
                self.heading_steps = getattr(self, "heading_steps", 0) + 1
                if getattr(self, "heading_lock", False) and self.heading_steps <= HEADING_TTL:
                    # 锁定期内仍要接受视觉校正：否则模型一旦锁错方向，
                    # 240 步内视觉再也插不上话（实测 world-zici2bez 首帧 offset=0.71 被忽略）。
                    return self.walk_policy(obs), False
                self.plan_ttl = getattr(self, "plan_ttl", 0) - 1
                if self.plan_ttl <= 0:
                    self.plan = self.planner.decide(obs, {
                        "goal_desc": "木镐和石器",
                        "recent": "step=%d" % obs.get("step", 0),
                    })
                    self.plan_ttl = PLAN_INTERVAL
                    self.plan_used = 0
                p = self.plan
                if p:
                    # 关键：turn 只执行一次。模型说"向左转再前进"是**一步**的语义，
                    # 若在整个 PLAN_INTERVAL 内都执行 turn，就会原地转 40 步（实测 0 里程碑）。
                    self.plan_used = getattr(self, "plan_used", 0) + 1
                    turn = p["turn"] if self.plan_used <= 1 else "none"
                    self.log("plan goal=%s turn=%s verb=%s used=%d" % (p["goal"], turn, p["verb"], self.plan_used))
                    if turn == "left":
                        self.heading_lock = True
                        self.heading_steps = 0
                        return self.turn(obs, amount=-1), False
                    if turn == "right":
                        self.heading_lock = True
                        self.heading_steps = 0
                        return self.turn(obs, amount=1), False
                    if p["verb"] == "mine" and dist is not None and dist <= REACH:
                        return self.attack(obs), False
                    # 模型只说"走过去"，但方向可能是错的：它看不到画面边缘的树。
                    # 这里补一次视觉：树不在画面中央就让视觉接管方向。
                    if vision is not None and (dist is None or dist > 6.0):
                        off = vision.detect_offset(obs)
                        if off is not None and abs(off) > 0.15:
                            self.log("plan walk + vision offset=%.2f -> steer" % off)
                            self.heading_lock = True
                            self.heading_steps = 0
                            return self.turn(obs, amount=(1 if off > 0 else -1)), False
                    # 模型说"走过去"，具体怎么走交给分级执行器
                    return self.walk_policy(obs), False
            except Exception:
                # 规划层任何异常都不允许拖垮 Agent
                self.plan = None

        if not explore:
            # ---- 离线视觉找树：每 4 步看一次画面，把树冠转到画面中央 ----
            if vision is not None and self.scan % 4 == 0 and (STABLE or dist is None or dist > 6.0):
                # 防抖 1：连续转向太多次说明视觉在抖（实测 savanna 场景
                # offset 在 -0.26~+0.23 反复跳，Agent 原地左右转、0 位移），
                # 这时强制走一段再说。
                if getattr(self, "vision_spin", 0) > 12:
                    self.vision_spin = 0
                    self.log("vision spin guard -> force walk")
                    return self.walk(obs, forward=1), False
                off = vision.detect_offset(obs)
                if off is not None:
                    self.log("vision offset=%.2f" % off)
                    # 防抖 2：死区放到 0.30，只有明显偏才转
                    if off > 0.15:
                        self.vision_spin = getattr(self, "vision_spin", 0) + 1
                        return self.turn(obs, amount=1), False
                    if off < -0.15:
                        self.vision_spin = getattr(self, "vision_spin", 0) + 1
                        return self.turn(obs, amount=-1), False
                    self.vision_spin = 0
                    return self.walk_policy(obs), False
            if self.scan % 16 == 0:
                return self.aim_pitch(obs, -10), False
            if self.scan % 40 == 0:
                return self.turn(obs, amount=3), False
            return self.walk_policy(obs), False

        #    【找矿阶段】长距离探索 + 脱困
        if getattr(self, "escape", 0) > 0:
            self.escape -= 1
            return self.walk(obs, forward=1, jump=True), False
        if self.is_stuck(obs):
            self.escape = 4
            self.log("stuck -> escape(turn90+forward x4)")
            return self.turn(obs, amount=6), False
        if self.scan % 24 == 0:
            return self.aim_pitch(obs, 0), False
        if self.scan % 600 == 0:
            return self.turn(obs, amount=6), False
        # 定点 360 度环视：长时间没看到目标时，先原地转一圈找树/找矿，
        # 避免像 s5 那样朝反方向一路挖进地底（回放里树其实就在背后）。
        # s8 实测：环视太稀疏（每 600 步一次）时，6000 步只看到 wood 2 次。
        if explore and self.scan % 150 == 0:
            self.look_around = 24
        if getattr(self, "look_around", 0) > 0:
            self.look_around -= 1
            return self.turn(obs, amount=1), False
        return self.walk(obs, forward=1), False

    # ------------------------------------------------------------ 掉落物捡取
    @staticmethod
    def _wood_exploration_cell(x, z):
        return math.floor(x / 5), math.floor(z / 5)

    def _wood_escape_heading(self, position, yaw):
        """Prefer headings that leave previously visited ground."""
        x, _, z = position
        offsets = (0, 45, -45, 90, -90, 135, -135, 180)

        def cost(offset):
            angle = math.radians(yaw + offset)
            seen = sum(
                self._wood_exploration_cell(x - math.sin(angle) * distance,
                                            z + math.cos(angle) * distance)
                in self.wood_explored_cells
                for distance in (6, 12, 18)
            )
            return seen, abs(offset)

        return (yaw + min(offsets, key=cost)) % 360

    def _probe_collected_trunk(self, obs):
        """Check neighboring heights of a trunk that yielded usable wood."""
        if not self.trunk_probes or self.trunk_probe_budget <= 0:
            return None
        self.trunk_probe_budget -= 1
        target = self.trunk_probes[0]
        pos = self._p(obs)
        hit = self.hit(obs)
        if (self._block_key(hit) == target and _is_any(hit.get("block_name"), LOG_BLOCKS)
                and hit["block_distance"] <= REACH):
            action, _ = self.seek_and_break(obs, LOG_BLOCKS, "wood", up_scan=True)
            return action
        if self.wood_key == target and self.wood_hits >= WOOD_BREAK_HITS:
            self.trunk_probes.pop(0)
            self._start_log_pickup(obs)
            return self._pickup_step(obs)
        yaw, distance = self._yaw_to_point(pos, target)
        if distance > REACH:
            self.trunk_probes.clear()
            return None
        view = obs.get("orientation") or {}
        if yaw is not None:
            turn = round(((yaw - float(view.get("yaw", 0)) + 180) % 360 - 180) / 15)
            if turn:
                return self.turn(obs, amount=turn)
        pitch = math.degrees(math.atan2(pos[1] + 1.62 - target[1] - 0.5, distance))
        aim = self.aim_pitch(obs, pitch)
        if aim[3] != 12:
            return aim
        self.trunk_probes.pop(0)
        return self.noop(obs) if self.trunk_probes else None

    def _start_log_pickup(self, obs):
        """原木被打掉：记录掉落点坐标，之后朝该坐标靠近拾取（v5）。

        stone-v4 seed43 公开轨迹：56 次破坏事件只有 1 次在 16 步内拿到 log，
        movement 朝目标仅 5/56、51/56 净位移为 0 —— 旧实现只“盲目前进 16 步”。
        """
        self.pickup_steps = LOG_PICKUP_STEPS
        counts, _, _ = self.inv(obs)
        self._pickup_base_log = (counts.get("log", 0) + counts.get("log2", 0)
                                 + counts.get("wood", 0))
        self.pickup_target = getattr(self, "wood_key", None)
        if self.pickup_target is not None and all(v is not None for v in self.pickup_target):
            self.recent_log_drop = (self.pickup_target, self.ticks)
        self.pickup_last_pos = None
        self.pickup_stall = 0
        self.pickup_blocked = 0
        self.wood_key = None
        self.wood_hits = 0
        self.log("log broken -> pick up at %s" % (self.pickup_target,))

    def _clear_pickup(self):
        self.pickup_steps = 0
        self.pickup_target = None
        self.pickup_last_pos = None
        self.pickup_stall = 0
        self.pickup_blocked = 0

    @staticmethod
    def _yaw_to_point(pos, target):
        """公开坐标 -> 期望 yaw（由公开 steps 拟合：forward=(-sin(yaw), cos(yaw))）。"""
        dx = float(target[0]) + 0.5 - float(pos[0])
        dz = float(target[2]) + 0.5 - float(pos[2])
        if abs(dx) < 1e-6 and abs(dz) < 1e-6:
            return None, 0.0
        return math.degrees(math.atan2(-dx, dz)), (dx * dx + dz * dz) ** 0.5

    def _pickup_step(self, obs):
        """朝被打掉原木坐标靠近；返回 action，None 表示本次捡取结束。"""
        target = getattr(self, "pickup_target", None)
        if target is None or getattr(self, "pickup_steps", 0) <= 0:
            self._clear_pickup()
            return None
        counts, _, _ = self.inv(obs)
        log_n = counts.get("log", 0) + counts.get("log2", 0) + counts.get("wood", 0)
        if log_n > self._pickup_base_log:
            self.log("pickup: log collected")
            self._clear_pickup()
            return None
        pos = self._p(obs)
        desired, dist = self._yaw_to_point(pos, target)
        self.pickup_steps -= 1
        if desired is None or dist <= 1.2:
            # 已到掉落点附近：站一帧让环境完成拾取，然后结束。
            self.log("pickup: reached drop point")
            self._clear_pickup()
            return self.noop(obs)
        last = getattr(self, "pickup_last_pos", None)
        if last is not None and self._dist2(pos, last) < 0.05:
            self.pickup_stall = getattr(self, "pickup_stall", 0) + 1
        else:
            self.pickup_stall = 0
        self.pickup_last_pos = pos
        if self.pickup_stall >= 6:
            self.pickup_stall = 0
            self.pickup_blocked = getattr(self, "pickup_blocked", 0) + 1
            if self.pickup_blocked >= 2:
                self.log("pickup: blocked twice -> give up drop")
                self._clear_pickup()
                return None
            self.log("pickup: blocked -> sidestep")
            return self.turn(obs, amount=4)
        if self.pickup_stall >= 3:
            self.log("pickup: blocked -> jump")
            return self.walk(obs, forward=1, jump=True)
        if self.pickup_steps <= 0:
            self._clear_pickup()
            return None
        yaw = float((obs.get("orientation") or {}).get("yaw", 0.0))
        delta = (desired - yaw + 180.0) % 360.0 - 180.0
        if abs(delta) > 10.0:
            step_count = max(-12, min(12, int(round(delta / 15.0))))
            if step_count:
                return self.turn(obs, amount=step_count)
        return self.walk(obs, forward=1)

    def _reclaim_wood_table(self, obs, tables):
        """Recover the placed table with normal block breaking and pickup."""
        if tables:
            self.table_reclaim_target = None
            self.table_placed = False
            self.table_pos = None
            self.place_walk = 0
            self.relocate = 8
            self.log("wood table: recovered, moving to new support")
            return self.walk(obs, forward=2)
        if self.table_reclaim_target is None:
            target = self.table_pos
            if target is None or math.dist(self._p(obs), target) > 5:
                return None
            self.table_reclaim_target = target
            self.table_reclaim_steps = 130
            self.table_reclaim_hits = 0
        target = self.table_reclaim_target
        self.table_reclaim_steps -= 1
        if self.table_reclaim_steps <= 0:
            self.table_reclaim_target = None
            self.table_placed = False
            self.table_pos = None
            self.tbl_wait = 0
            return None
        pos = self._p(obs)
        hit = self.hit(obs)
        distance = hit.get("block_distance")
        if (hit.get("block_name") == "crafting_table" and self._block_key(hit) == target
                and distance is not None and distance <= REACH):
            self.table_reclaim_hits += 1
            return self.attack(obs)
        desired, horizontal = self._yaw_to_point(pos, target)
        orientation = obs.get("orientation") or {}
        if desired is not None:
            delta = (desired - float(orientation.get("yaw", 0)) + 180) % 360 - 180
            if abs(delta) > 7.5:
                return self.turn(obs, amount=round(delta / 15))
        if self.table_reclaim_hits < 30:
            pitch = math.degrees(math.atan2(pos[1] + 1.62 - (target[1] + 0.5), horizontal))
            aim = self.aim_pitch(obs, pitch)
            if aim[3] != 12:
                return aim
        # After the block disappears, approach its drop rather than abandoning it.
        return self.walk(obs, forward=int(horizontal > 0.35),
                         jump=target[1] - pos[1] > 0.65)

    def _reclaim_table_into_bag(self, obs, tables, stage):
        """打掉回收脚边刚用完的工作台带进背包下井（有界 110 步），实现一张工作台走天下。"""
        if tables >= 1:
            self.table_reclaim_target = None
            self.table_placed = False
            self.table_pos = None
            self.alcove_table_pos = None
            self.table_fail = 0
            self.table_abandon_logged = False
            self.carry_reclaim_stage = None
            if stage == "wood":
                self.carry_reclaim_done_wood = True
            elif stage == "furnace":
                self.carry_reclaim_done_furnace = True
            else:
                self.carry_reclaim_done_stone = True
            self.log("carry table: reclaimed crafting_table for %s" % stage)
            return None
        if self.carry_reclaim_stage != stage:
            target = self.alcove_table_pos or self.table_pos
            if target is None or math.dist(self._p(obs), target) > 6.0:
                if stage == "wood":
                    self.carry_reclaim_done_wood = True
                elif stage == "furnace":
                    self.carry_reclaim_done_furnace = True
                else:
                    self.carry_reclaim_done_stone = True
                return None
            self.carry_reclaim_stage = stage
            self.table_reclaim_target = target
            self.table_reclaim_steps = 110
            self.table_reclaim_hits = 0
        target = self.table_reclaim_target
        self.table_reclaim_steps -= 1
        if self.table_reclaim_steps <= 0 or target is None:
            self.table_reclaim_target = None
            self.carry_reclaim_stage = None
            if stage == "wood":
                self.carry_reclaim_done_wood = True
            elif stage == "furnace":
                self.carry_reclaim_done_furnace = True
            else:
                self.carry_reclaim_done_stone = True
            return None
        pos = self._p(obs)
        hit = self.hit(obs)
        distance = hit.get("block_distance")
        if hit.get("block_name") == "crafting_table" and distance is not None and float(distance) <= REACH:
            self.table_reclaim_hits += 1
            return self.attack(obs)
        desired, horizontal = self._yaw_to_point(pos, target)
        orientation = obs.get("orientation") or {}
        if desired is not None:
            delta = (desired - float(orientation.get("yaw", 0)) + 180) % 360 - 180
            if abs(delta) > 7.5:
                return self.turn(obs, amount=round(delta / 15))
        if self.table_reclaim_hits < 30:
            pitch = math.degrees(math.atan2(pos[1] + 1.62 - (target[1] + 0.5), max(horizontal, 0.25)))
            aim = self.aim_pitch(obs, pitch)
            if aim[3] != 12:
                return aim
        return self.walk(obs, forward=int(horizontal > 0.35), jump=target[1] - pos[1] > 0.65)

    # ------------------------------------------------------------ 工作台自测距
    def _track_table(self, obs):
        """记录工作台坐标：准星命中 crafting_table 时抓取方块坐标。

        为什么不用 observation["nearby_tools"]["table"]：
        实测 world-tfagx6ru 全程 1500 步该字段恒为 False，
        即使准星贴着脸（0.6 格）正对刚放好的工作台也还是 False。
        """
        hit = self.hit(obs)
        if hit.get("block_name") == "crafting_table" and hit.get("traced_block_x") is not None:
            self.table_pos = (hit["traced_block_x"], hit["traced_block_y"], hit["traced_block_z"])

    def _track_furnace(self, obs):
        hit = self.hit(obs)
        if hit.get("block_name") == "furnace" and hit.get("traced_block_x") is not None:
            self.furnace_pos = (hit["traced_block_x"], hit["traced_block_y"], hit["traced_block_z"])

    def _near_furnace(self, obs):
        hit = self.hit(obs)
        if hit.get("block_name") == "furnace" and hit.get("block_distance") is not None:
            return float(hit["block_distance"]) <= REACH
        fp = getattr(self, "furnace_pos", None)
        if fp is None:
            return False
        pos = self._p(obs)
        dx = pos[0] - float(fp[0])
        dy = pos[1] - float(fp[1])
        dz = pos[2] - float(fp[2])
        return abs(dy) <= 2.0 and (dx * dx + dy * dy + dz * dz) ** 0.5 <= 3.0

    @staticmethod
    def _last_furnace_placement(obs):
        last = obs.get("last_action")
        if not isinstance(last, dict) or last.get("action", [None] * 6)[5] != 6:
            return None
        delta = last.get("inventory_delta")
        if not isinstance(delta, dict):
            return "failed"
        return "confirmed" if delta.get("furnace", 0) < 0 else "failed"

    def _update_furnace_state(self, obs):
        if not getattr(self, "furnace_pending", False):
            return
        self.furnace_confirm_wait += 1
        result = self._last_furnace_placement(obs)
        hit = self.hit(obs)
        near = hit.get("block_name") == "furnace" and hit.get("block_distance") is not None and float(hit["block_distance"]) <= REACH
        if result == "confirmed" or near:
            self.furnace_pending = False
            self.furnace_pending_slot = None
            self.furnace_fail = 0
            self.furnace_placed = True
            self._track_furnace(obs)
            return
        if result == "failed" or self.furnace_confirm_wait > 3:
            self.furnace_pending = False
            self.furnace_pending_slot = None
            self.furnace_fail += 1

    def _send_furnace_place(self, obs, slot):
        self.furnace_pending = True
        self.furnace_pending_slot = slot
        self.furnace_confirm_wait = 0
        action = slot_action(obs, "place", slot)
        action[3] = 12
        return action

    def _fuel_available(self, counts):
        return any(counts.get(item, 0) > 0 for item in FUEL_ITEMS)

    def _update_torch_state(self, obs, counts):
        """只用公开库存和 last_action 跟踪支线任务（coal/torch/placed_torch）。"""
        if counts.get("coal", 0) > 0:
            self.coal_seen = True
        if counts.get("torch", 0) > 0:
            self.torch_seen = True
        if not getattr(self, "torch_pending", False):
            return
        self.torch_confirm_wait = getattr(self, "torch_confirm_wait", 0) + 1
        last = obs.get("last_action")
        delta = last.get("inventory_delta") if isinstance(last, dict) else None
        action = last.get("action") if isinstance(last, dict) else None
        hit = self.hit(obs)
        consumed = (isinstance(action, list) and len(action) >= 6 and action[5] == 6
                    and isinstance(delta, dict) and delta.get("torch", 0) < 0)
        seen_torch = hit.get("block_name") == "torch"
        if consumed or seen_torch:
            self.torch_pending = False
            self.torch_placed = True
            self.torch_fail = 0
            self.log("side quest: torch placement confirmed")
            return
        if (isinstance(action, list) and len(action) >= 6 and action[5] == 6) or self.torch_confirm_wait > 2:
            self.torch_pending = False
            self.torch_fail = getattr(self, "torch_fail", 0) + 1
            self.log("side quest: torch placement retry #%d" % self.torch_fail)

    def _equip_safe_fuel_first(self, obs, counts, slots):
        """MineDojo CraftingHelper.burnInventory 按 slot 0..35 顺序烧燃料；
        冶炼前若 stick/crafting_table/log 任一受保护物品槽位靠前且 slot 0 还不是安全燃料，
        先 1 步 equip 把 coal/log2/wooden_pickaxe/planks 换到 slot 0 当燃料，彻底防误烧！
        """
        protected = [slots[k] for k in ("stick", "crafting_table", "log") if slots.get(k) is not None]
        if not protected:
            return None
        earliest_protected = min(protected)
        candidates = ["log2", "wooden_pickaxe"]
        if getattr(self, "torch_seen", False) or counts.get("coal", 0) >= 2:
            candidates.insert(0, "coal")
        if counts.get("planks", 0) >= 1:
            candidates.append("planks")
        # 若 slot 0 已经是安全燃料，直接安全冶炼，避免反复换槽
        for fuel in candidates:
            if slots.get(fuel) == 0:
                return None
        for fuel in candidates:
            fslot = slots.get(fuel)
            if fslot is not None and fslot > 0 and earliest_protected < fslot:
                self.log("fuel guard: equip %s (slot %d) before protected slot %d" % (fuel, fslot, earliest_protected))
                return slot_action(obs, "equip", fslot)
        return None

    def _side_quest_step(self, obs, counts, slots, craftable):
        """在完整计分局低开销拿满 5 分支线分（coal 2 + torch 1 + placed_torch 2）。"""
        if not getattr(self, "scored_full", False) or getattr(self, "torch_placed", False):
            return None
        if getattr(self, "torch_pending", False):
            return self.noop(obs)
        # 1) 已有火把 -> 低头 pitch=90 对脚下实心块顶面（>=0.9 格）放置，优先于 iron_pickaxe 终止。
        if counts.get("torch", 0) >= 1 and self.torch_fail < 6 and self.torch_place_steps < 24:
            torch_slot = slots.get("torch")
            if torch_slot is not None:
                self.torch_place_steps += 1
                hit = self.hit(obs)
                pitch = float((obs.get("orientation") or {}).get("pitch", 0.0))
                hdist = hit.get("block_distance")
                if self.torch_fail == 0 and self.torch_place_steps == 1 and pitch < 75:
                    return self.aim_pitch(obs, 90)
                last = obs.get("last_action") or {}
                last_action = last.get("action") if isinstance(last, dict) else None
                if self.torch_fail and isinstance(last_action, list) and last_action[5:6] == [6]:
                    aim = self.aim_pitch(obs, 45 if pitch >= 70 else 90)
                    aim[4] = 18
                    return aim
                if self._solid_mine_target(hit) and hdist is not None and 0.9 <= float(hdist) <= REACH:
                    self.torch_pending = True
                    self.torch_confirm_wait = 0
                    self.log("side quest: place torch slot=%d" % torch_slot)
                    action = slot_action(obs, "place", torch_slot)
                    action[3] = 12
                    return action
                # Changing yaw while looking straight down cannot expose new
                # support. Look at nearby walls as well, without moving blind.
                if pitch >= 70:
                    return self.aim_pitch(obs, 45)
                if self.torch_place_steps % 4 == 0:
                    return self.aim_pitch(obs, 90)
                return self.turn(obs, amount=6)
        # 2) 已有煤/木炭且未做过火把 -> 在冶炼铁锭前先做火把（+1 分），防止煤被熔炉烧掉。
        if counts.get("coal", 0) >= 1 and not self.torch_seen:
            if "torch" in craftable:
                # Don't trade an already craftable iron pickaxe for one point
                # if there is no material to replace its final two sticks.
                if "iron_pickaxe" in craftable and counts.get("stick", 0) <= 2:
                    if "stick" in craftable:
                        return craft_action(obs, "stick")
                    if "planks" in craftable:
                        return craft_action(obs, "planks")
                    return None
                self.log("side quest: craft torch")
                return craft_action(obs, "torch")
            if counts.get("stick", 0) < 1 and counts.get("planks", 0) >= 2 and "stick" in craftable:
                return craft_action(obs, "stick")
            if (counts.get("stick", 0) < 1 and counts.get("planks", 0) < 2
                    and counts.get("log", 0) >= 1 and "planks" in craftable):
                return craft_action(obs, "planks")
        # 3) 熔炉旁有普通原木且有额外燃料 -> 1 步烧木炭得 coal（+2 分）。
        if not self.coal_seen and "coal" in craftable:
            has_spare_fuel = (
                counts.get("log", 0) >= 2
                or counts.get("log2", 0) >= 1
                or counts.get("planks", 0) >= 1
                or counts.get("stick", 0) >= 3
            )
            if has_spare_fuel:
                guard = self._equip_safe_fuel_first(obs, counts, slots)
                if guard is not None:
                    return guard
                self.log("side quest: smelt charcoal (coal)")
                return craft_action(obs, "coal")
        return None

    def _iron_furnace_step(self, obs, counts, slots, craftable):
        """Prepare a usable furnace and fuel without issuing invalid smelt requests."""
        if counts.get("iron_ingot", 0) >= 3 or counts.get("iron_pickaxe", 0) > 0:
            return None
        if "iron_ingot" in craftable:
            return None
        raw_iron = counts.get("iron_ore", 0)
        if not raw_iron:
            return None
        if raw_iron + counts.get("iron_ingot", 0) < 3 and self.scored_full:
            # Keep the furnace portable until the full batch is ready.
            return None
        hit = self.hit(obs)
        if (raw_iron + counts.get("iron_ingot", 0) < 3
                and _is_any(hit.get("block_name"), IRON_BLOCKS)
                and self._solid_mine_target(hit)):
            return None
        if self.furnace_pending:
            return self.noop(obs)
        if counts.get("furnace", 0) > 0 and not self._near_furnace(obs):
            slot = slots.get("furnace")
            if slot is not None:
                if self.furnace_fail >= 6:
                    self.furnace_fail = 0
                    self.alcove = None
                    self.alcove_steps = 0
                    self.alcove_probe_misses = 0
                    return self.walk(obs, forward=1)
                hit = self.hit(obs)
                if (self.furnace_fail
                        or hit.get("block_name") == "crafting_table"
                        or self.alcove_table_pos is not None
                        or (hit.get("traced_block_y") is not None
                            and not self._near_surface(obs))):
                    return self._table_alcove_step(obs, slot, item="furnace")
                return self._send_furnace_place(obs, slot)
        if not self._fuel_available(counts):
            hit = self.hit(obs)
            name = hit.get("block_name") or ""
            dist = hit.get("block_distance")
            if dist is not None and float(dist) <= REACH and _is_any(name, COAL_BLOCKS):
                self.fuel_search_steps = 0
                return self.attack(obs)
            self.fuel_search_steps += 1
            if self.fuel_search_steps > 240:
                self.fuel_search_steps = 0
                return self.turn(obs, amount=6)
            return self.dig_down(obs) if self.fuel_search_steps % 3 == 0 else self.walk_policy(obs)
        if self.furnace_pos is not None:
            pos = self._p(obs)
            target = self.furnace_pos
            if target[1] - pos[1] > 1.5:
                return self._climb_out(obs)
            desired, distance = self._yaw_to_point(pos, target)
            orientation = obs.get("orientation") or {}
            pitch = math.degrees(math.atan2(pos[1] + 0.97 - target[1], distance))
            aim = self.aim_pitch(obs, pitch)
            if desired is not None:
                delta = (desired - float(orientation.get("yaw", 0)) + 180) % 360 - 180
                aim[4] = 12 + round(delta / 15)
            if aim[3:5] != [12, 12]:
                return aim
            if distance > 1.8:
                return self.walk(obs, jump=True)
        return self.noop(obs)

    def _near_table(self, obs):
        """自己算是否站在工作台旁，优先准星，其次公开坐标。"""
        hit = self.hit(obs)
        if hit.get("block_name") == "crafting_table" and hit.get("block_distance") is not None:
            if float(hit["block_distance"]) <= 4.0:
                return True
        tp = getattr(self, "table_pos", None)
        if tp is not None:
            p = obs.get("position") or [0, 0, 0]
            dx = float(p[0]) - float(tp[0])
            dy = float(p[1]) - float(tp[1])
            dz = float(p[2]) - float(tp[2])
            # 仅 x/z 水平距离会在“下挖后台子留在高处”时误判为旁边
            # （v2 实跑：水平 1.35、垂直 9，导致 48% 预算空转）。
            vertical_ok = abs(dy) <= 2.0
            distance3 = (dx * dx + dy * dy + dz * dz) ** 0.5
            return vertical_ok and distance3 <= 3.0
        return False

    # ------------------------------------------------------ 工作台确认与依赖恢复
    @staticmethod
    def _last_table_placement(obs):
        """只用公开 last_action 判断上一步放置是否真的消耗了台子/熔炉。

        ``valid`` 只代表 8 维动作向量合法，不代表放置成功；这里只在
        ``inventory_delta`` 显示台子（或熔炉）数量减少时才视为成功。
        """
        last = obs.get("last_action")
        if not isinstance(last, dict):
            return None
        action = last.get("action")
        if not isinstance(action, list) or len(action) < 6 or action[5] != 6:
            return None
        delta = last.get("inventory_delta")
        if not isinstance(delta, dict):
            return "failed"
        if delta.get("crafting_table", 0) < 0 or delta.get("furnace", 0) < 0:
            return "confirmed"
        return "failed"

    def _update_table_state(self, obs):
        """用公开反馈收敛 table_pending；不把历史布尔值当作台子可用。"""
        if not getattr(self, "table_pending", False):
            return
        self.table_confirm_wait = getattr(self, "table_confirm_wait", 0) + 1
        hit = self.hit(obs)
        near_table = (hit.get("block_name") == "crafting_table" and
                      hit.get("block_distance") is not None and
                      float(hit["block_distance"]) <= REACH)
        result = self._last_table_placement(obs)
        if result == "confirmed" or near_table:
            self.table_pending = False
            self.table_pending_slot = None
            self.table_placed = True
            if self.pending_alcove_floor is not None:
                x, y, z = self.pending_alcove_floor
                self.alcove_table_pos = (x, y + 1, z)
                self.table_pos = self.alcove_table_pos
                self.pending_alcove_floor = None
                self.alcove = None
            elif self.table_pos is None:
                self.table_pos = self._p(obs)
            self.table_fail = 0
            self.table_abandon_logged = False
            self.tbl_wait = 0
            self.log("table placement confirmed")
            return
        if result == "failed" or self.table_confirm_wait > 3:
            self.table_pending = False
            self.table_pending_slot = None
            self.table_placed = False
            self.pending_alcove_floor = None
            self.table_fail = getattr(self, "table_fail", 0) + 1
            self.tbl_wait = 0
            # 失败后换姿势：1) 抬头到 55 度找可放置面 2) 转向 3) 换位置。
            # 直接俯视脚下方块时，放置目标可能与玩家自身位置重叠而必失败
            # （4593 步实跑里连续 1240 次 place 全部失败即此原因）。
            move = self.table_fail % 3
            self.table_recover = "aim" if move == 1 else ("turn" if move == 2 else "walk")
            self.log("table placement failed/unconfirmed (attempt %d)" % self.table_fail)

    def _send_place(self, obs, slot, label="crafting_table", *, verified_floor=False):
        pitch = float((obs.get("orientation") or {}).get("pitch", 0.0))
        hit = self.hit(obs)
        traced_y = hit.get("traced_block_y")
        if pitch > 70.0 and traced_y is not None and not verified_floor:
            self.log("place %s deferred: recover from steep pitch" % label)
            return self.aim_pitch(obs, 55)
        self.table_pending = True
        self.table_pending_slot = slot
        self.table_confirm_wait = 0
        self.log("place %s slot=%d (awaiting confirmation)" % (label, slot))
        action = slot_action(obs, "place", slot)
        action[3] = 12
        return action

    def _material_step(self, obs, counts, craftable, want_sticks=False):
        """缺板/缺棍时只做一个合法制作步；无合法配方返回 None。"""
        craftable = set(craftable)
        log_n = counts.get("log", 0) + counts.get("log2", 0) + counts.get("wood", 0)
        planks = counts.get("planks", 0)
        sticks = counts.get("stick", 0)
        if want_sticks:
            if sticks < 2 and planks >= 2 and "stick" in craftable:
                return craft_action(obs, "stick")
            if sticks < 2 and planks < 2 and log_n >= 1 and "planks" in craftable:
                return craft_action(obs, "planks")
            return None
        if planks < 4 and log_n >= 1 and "planks" in craftable:
            return craft_action(obs, "planks")
        return None

    @staticmethod
    def _best_pick(counts):
        """按 iron > stone > wooden 选当前最高可用镐（S10）。"""
        for name in ("iron_pickaxe", "stone_pickaxe", "wooden_pickaxe"):
            if counts.get(name, 0) > 0:
                return name
        return None

    def _table_step(self, obs, counts, slots, craftable):
        """缺台时做一个合法步骤：合成台子 -> 放置并等待公开确认。"""
        craftable = set(craftable)
        tables = counts.get("crafting_table", 0)
        planks = counts.get("planks", 0)
        log_n = counts.get("log", 0) + counts.get("log2", 0) + counts.get("wood", 0)
        if tables >= 1:
            slot = slots.get("crafting_table")
            if slot is None or self.table_pending:
                return None
            if self.table_fail >= 9:
                if not getattr(self, "table_abandon_logged", False):
                    self.table_abandon_logged = True
                    self.log("table placement abandoned after %d failures" % self.table_fail)
                return None
            if not self.table_placed or not self._near_table(obs):
                if (self.alcove is not None or
                        (self.hit(obs).get("traced_block_y") is not None
                         and (self.table_fail or not self._near_surface(obs)))):
                    return self._table_alcove_step(obs, slot)
                return self._send_place(obs, slot, "crafting_table")
            return None
        if "crafting_table" in craftable and planks >= 4:
            # 重新做一张新台子：上一张的失败计数与姿势恢复清零。
            self.table_fail = 0
            self.table_abandon_logged = False
            self.table_recover = None
            return craft_action(obs, "crafting_table")
        if log_n >= 1 and planks < 4 and "planks" in craftable:
            return craft_action(obs, "planks")
        return None

    # ------------------------------------------------------ 熔炉前台子就绪闸门（v5c）
    def _near_surface(self, obs):
        """公开 position 判断是否仍接近已知工作台高度（或初始地表）。"""
        pos = self._p(obs)
        tp = getattr(self, "table_pos", None)
        if tp is not None:
            return pos[1] >= float(tp[1]) - 3.0
        return pos[1] >= 60.0

    def _furnace_table_step(self, obs, counts, slots, craftable):
        """石镐后、熔炉前的台子就绪闸门。

        v5b 证据（step 2493）：石镐完成时 tables=0、planks=3、log=0 且离台
        23.5 格后下挖——井下无树无料，37 次 `explore for wood` 全部无效。
        这里只在公开 inventory/craftable/position/table_pos 上做有界准备：
        - 有台或已能在台旁合成 -> 放行（None）；
        - 有合法材料 -> 先补板/做便携台；
        - 浅层 -> 有界找 1 个原木补台；
        - 深井无台无料 -> 有界回台/向上兜底，禁止无限 seek wood。
        """
        if counts.get("stone_pickaxe", 0) < 1 or counts.get("furnace", 0) > 0:
            return None
        craftable = set(craftable or ())
        tables = counts.get("crafting_table", 0)
        planks = counts.get("planks", 0)
        log_n = counts.get("log", 0) + counts.get("log2", 0) + counts.get("wood", 0)
        # v5b 2493 反例：石镐完成时台子就在旁边（准星 d=1.76），但背包
        # tables=0、planks=3、log=0；若仅凭“近台”就放行下挖，就会重演
        # “离台 23.5 格后再无台无料”的 37 次无效循环。因此近台只有在
        # 圆石已够当场合熔炉时才放行，否则仍先备好便携台再下井。
        if tables >= 1:
            self.furnace_prep_steps = 0
            self.furnace_return_steps = 0
            return None
        if self._near_table(obs) and counts.get("cobblestone", 0) >= 8:
            self.furnace_prep_steps = 0
            self.furnace_return_steps = 0
            return None
        # In scored runs, recover a known nearby table before spending four
        # planks on a replacement. The distance bound keeps the operation
        # local and lets the existing bounded return path handle distant tables.
        if (getattr(self, "scored_full", False)
                and tables == 0
                and not getattr(self, "carry_reclaim_done_furnace", False)):
            target = self.alcove_table_pos or self.table_pos
            if target is not None and math.dist(self._p(obs), target) <= 6.0:
                reclaim = self._reclaim_table_into_bag(obs, tables, "furnace")
                if reclaim is not None:
                    return reclaim
        if "crafting_table" in craftable and planks >= 4:
            self.table_fail = 0
            self.furnace_prep_steps = 0
            self.log("furnace readiness: craft portable table")
            return craft_action(obs, "crafting_table")
        reserve_charcoal = (getattr(self, "scored_full", False)
                            and not getattr(self, "coal_seen", False)
                            and counts.get("log", 0) <= 1)
        if log_n >= 1 and planks < 4 and "planks" in craftable and not reserve_charcoal:
            self.log("furnace readiness: craft planks")
            return craft_action(obs, "planks")
        if self.furnace_prep_steps >= FURNACE_PREP_LIMIT:
            return None
        if self._near_surface(obs):
            self.furnace_prep_steps += 1
            if self.furnace_prep_steps % 20 == 1:
                self.log("furnace readiness: surface wood search %d"
                         % self.furnace_prep_steps)
            action, _ = self.seek_and_break(obs, LOG_BLOCKS, "wood", up_scan=True)
            return action
        return self._furnace_return_step(obs)

    def _climb_out(self, obs):
        """Pillar with a verified jump window and a settled landing."""
        counts, slots, _ = self.inv(obs)
        x, y, z = self._p(obs)
        hit = self.hit(obs)
        pitch = float((obs.get("orientation") or {}).get("pitch", 0))
        material = next((name for name in ("dirt", "stone", "cobblestone", "gravel", "planks")
                         if counts.get(name, 0) > (8 if name == "cobblestone" else (4 if name == "planks" and getattr(self, "scored_full", False) else 0))), None)
        if self.pillar is not None:
            attempt = self.pillar
            attempt["age"] += 1
            if attempt["placed"]:
                if (abs(y - (attempt["base"] + 1)) < 0.08
                        and counts.get(attempt["material"], 0) < attempt["count"]):
                    self.log("pillar landed: y %.2f -> %.2f" % (attempt["base"], y))
                    self.pillar = None
                    self.pillar_failures = 0
                    return self.noop(obs)
            elif (y >= attempt["base"] + 0.98
                  and hit.get("traced_block_y") == round(attempt["base"]) - 1
                  and hit.get("traced_block_x") == math.floor(x)
                  and hit.get("traced_block_z") == math.floor(z)
                  and hit.get("block_distance") is not None
                  and hit["block_distance"] <= REACH
                  and counts.get(attempt["material"], 0) > 0):
                attempt["placed"] = True
                return slot_action(obs, "place", slots[attempt["material"]])
            if attempt["age"] < 12:
                return self.noop(obs)
            self.pillar = None
            self.pillar_failures += 1

        if material and self.pillar_failures >= 1 and self.pillar_failures < 4:
            target_clear = -90 if self.pillar_failures == 1 else -60
            if abs(pitch - target_clear) > 10:
                return self.aim_pitch(obs, target_clear)
            if (self._solid_mine_target(hit)
                    and hit.get("traced_block_y") is not None
                    and hit["traced_block_y"] >= math.floor(y + 0.05) + 2
                    and hit.get("block_distance") is not None
                    and float(hit["block_distance"]) <= 2.5):
                return self.attack(obs)
            self.pillar_failures = 0
            return self.aim_pitch(obs, 90)

        if material and self.pillar_failures < 2:
            if pitch < 83:
                return self.aim_pitch(obs, 90)
            if (abs(y - round(y)) < 0.08
                    and hit.get("traced_block_y") == round(y) - 1
                    and hit.get("traced_block_x") == math.floor(x)
                    and hit.get("traced_block_z") == math.floor(z)
                    and not _is_any(hit.get("block_name"), LIQUID_BLOCKS)):
                self.pillar = {"base": round(y), "material": material,
                               "count": counts[material], "age": 0, "placed": False}
                return self.walk(obs, forward=0, jump=True)

        # Keep the heading and the attack held long enough to break a wall block.
        phase = self.furnace_return_steps % 96
        if phase == 0:
            self.pillar_failures = 0
            return self.turn(obs, amount=6)
        target_pitch = -15 if phase < 40 else 25
        if phase > 80:
            return self.walk(obs, jump=True)
        if abs(pitch - target_pitch) > 7.5:
            return self.aim_pitch(obs, target_pitch)
        if self._solid_mine_target(hit):
            return self.attack(obs)
        return self.walk(obs, jump=True)

    @staticmethod
    def _solid_mine_target(hit):
        block = hit.get("block_name") or ""
        distance = hit.get("block_distance")
        return (distance is not None and distance <= REACH and block
                and block not in ("none_in_range", "crafting_table", "furnace")
                and not _is_any(block, LIQUID_BLOCKS + UNBREAKABLE_BLOCKS))

    def _table_alcove_step(self, obs, slot, *, item="crafting_table"):
        """Dig the adjacent feet-level block, then place on the exposed floor."""
        x, y, z = self._p(obs)
        orientation = obs.get("orientation") or {}
        yaw = float(orientation.get("yaw", 0))
        hit = self.hit(obs)
        cell = (math.floor(x), round(y), math.floor(z))
        if self.alcove is None or self.alcove[0] != cell:
            self.alcove = (cell, round(yaw / 90) % 4)
            self.alcove_steps = 0
            self.alcove_probe_misses = 0
        cell, heading = self.alcove
        self.alcove_steps += 1
        fast_alcove = self.fast_stone or getattr(self, "scored_full", False)
        if self.alcove_steps > 100 or (fast_alcove and self.alcove_probe_misses >= 8):
            heading = (heading + 1) % 4
            self.alcove = (cell, heading)
            self.alcove_steps = 1
            self.alcove_probe_misses = 0
        if item == "furnace":
            occupied = {p for p in (self.table_pos, self.alcove_table_pos) if p is not None}
            for _ in range(3):
                dx, dz = ((0, 1), (-1, 0), (0, -1), (1, 0))[heading]
                if (cell[0] + dx, cell[1], cell[2] + dz) in occupied:
                    heading = (heading + 1) % 4
                    self.alcove = (cell, heading)
                else:
                    break
        dx, dz = ((0, 1), (-1, 0), (0, -1), (1, 0))[heading]
        tx, ty, tz = cell[0] + dx, cell[1], cell[2] + dz
        desired, distance = self._yaw_to_point((x, y, z), (tx, ty, tz))
        delta = (desired - yaw + 180) % 360 - 180
        if abs(delta) > 7.5:
            return self.turn(obs, amount=round(delta / 15))
        if item == "furnace" and hit.get("block_name") == "crafting_table":
            self.alcove = (cell, (heading + 1) % 4)
            self.alcove_steps = 1
            self.alcove_probe_misses = 0
            return self.turn(obs, amount=6)
        # First clear the feet-level block, then aim lower to hit its floor.
        adjacent = (hit.get("traced_block_x"), hit.get("traced_block_z")) == (tx, tz)
        if adjacent and hit.get("traced_block_y") == ty - 1 and self._solid_mine_target(hit):
            if item == "furnace":
                return self._send_furnace_place(obs, slot)
            self.pending_alcove_floor = (tx, ty - 1, tz)
            return self._send_place(obs, slot, "crafting_table (alcove)", verified_floor=True)
        if adjacent and hit.get("traced_block_y") == ty and self._solid_mine_target(hit):
            counts, slots, equipped = self.inv(obs)
            pick = self._best_pick(counts)
            if pick and not equipped.get(pick):
                return slot_action(obs, "equip", slots[pick])
            self.alcove_probe_misses = 0
            return self.attack(obs)
        if not fast_alcove:
            height = 0.15 if self.alcove_steps % 12 < 6 else 0.55
            pitch = math.degrees(math.atan2(y + 1.62 - (ty + height), distance))
            return self.aim_pitch(obs, pitch)
        heights = (0.15, 0.55, -0.2, 0.85)
        height = heights[self.alcove_probe_misses % len(heights)]
        self.alcove_probe_misses += 1
        pitch = math.degrees(math.atan2(y + 1.62 - (ty + height), distance))
        action = self.aim_pitch(obs, pitch)
        if action[3] == 12:
            # Quantization can send distinct probe angles to the same bin.
            action[3] = 11 if pitch >= 60 else 13
        return action

    def _furnace_return_step(self, obs):
        """深井无台无料：有界回台/向上兜底。"""
        self.furnace_return_steps = getattr(self, "furnace_return_steps", 0) + 1
        if self.furnace_return_steps > FURNACE_RETURN_LIMIT:
            if self.furnace_return_steps == FURNACE_RETURN_LIMIT + 1:
                self.log("furnace return: bounded attempts exhausted -> relocate and retry")
                self.table_fail = 0
                self.table_abandon_logged = False
                self.table_placed = False
                self.furnace_return_steps = 0
                self.furnace_return_last = None
                self.relocate = 12
            return self.walk(obs, forward=1, jump=True)
        if self.pillar is not None:
            return self._climb_out(obs)
        tp = getattr(self, "table_pos", None)
        pos = self._p(obs)
        if tp is not None:
            vertical_delta = float(tp[1]) - pos[1]
            if vertical_delta >= 1.2:
                return self._climb_out(obs)
            desired, dist = self._yaw_to_point(pos, tp)
            yaw = float((obs.get("orientation") or {}).get("yaw", 0.0))
            delta = (desired - yaw + 180.0) % 360.0 - 180.0 if desired is not None else 0
            if abs(vertical_delta) < 1.2 and abs(delta) > 10.0:
                k = max(-12, min(12, int(round(delta / 15.0))))
                if k:
                    self.log("furnace return: turn toward table (d=%.1f)" % dist)
                    return self.turn(obs, amount=k)
        last = getattr(self, "furnace_return_last", None)
        moved = last is not None and self._dist2(pos, last) > 0.05
        self.furnace_return_last = pos
        if not moved and self.furnace_return_steps % 3 == 0:
            self.log("furnace return: blocked -> climb up")
            cur = float((obs.get("orientation") or {}).get("pitch", 0.0))
            if cur > -45:
                return self.aim_pitch(obs, -60)
            return self.attack(obs)
        return self.walk(obs, forward=1, jump=(self.furnace_return_steps % 4 == 0))

    # ------------------------------------------------------------ 统一导航状态机
    def nav_step(self, obs):
        """Single-owner navigation state machine with bounded recovery phases."""
        pos = self._p(obs)
        # 每帧真实位移（而不是相对 anchor 的净位移）才是「被挡住」的直接信号：
        # 曲线行走时 anchor 净位移可以很小，但每帧仍有位移。
        delta = 99.0 if self.nav_last is None else self._dist2(pos, self.nav_last)
        self.nav_last = pos
        if delta < 0.05:
            self.nav_still += 1
        else:
            self.nav_still = 0
            self.nav_sidestep = 0
        hit = self.hit(obs)
        target = (hit.get("block_name") or "").lower()
        dist = hit.get("block_distance")
        visible = dist is not None and target not in ("", "none_in_range")

        if self.nav_anchor is None:
            self.nav_anchor = pos
            self.nav_count = 0
        self.nav_count += 1
        moved = self._dist2(pos, self.nav_anchor)

        # Progress ends jump/dig recovery; detours deliberately run their full
        # course so they do not collapse back into the blocked heading.
        if moved >= 2.0 and self.nav_state not in ("detouring", "scanning"):
            self.nav_state = "moving"
            self.nav_count = 0
            self.nav_anchor = pos
            self.nav_turns = 0
            self.no_sight = 0
            self.nav_move_after_scan = 0
            moved = 0.0

        if visible:
            self.no_sight = 0
        elif self.nav_state == "moving" and self.nav_move_after_scan <= 0:
            self.no_sight += 1

        # A failed scan must be followed by a meaningful travel interval. Reset
        # the sight counter for its duration so the same scan cannot restart on
        # the next frame.
        if self.nav_state == "moving" and self.nav_move_after_scan > 0:
            self.nav_move_after_scan -= 1
            self.no_sight = 0
            return self.walk(obs, forward=1)

        if self.nav_state == "moving" and self.no_sight >= 10:
            self.nav_state = "scanning"
            self.nav_count = 0
            self.nav_turns = 0
            self.log("nav: lost sight -> scanning 360")

        if self.nav_state == "scanning":
            cur = float((obs.get("orientation") or {}).get("pitch", 0.0))
            if abs(cur) > 10:
                return self.aim_pitch(obs, 0)
            self.nav_turns += 1
            if self.nav_turns <= 12:
                return self.turn(obs, amount=2)
            self.nav_state = "moving"
            self.nav_count = 0
            self.nav_turns = 0
            self.nav_anchor = pos
            self.no_sight = 0
            self.nav_move_after_scan = 12
            self.log("nav: scan done -> move")
            return self.walk(obs, forward=1)

        if self.nav_state == "jumping":
            if self.nav_count <= 8:
                return self.walk(obs, forward=1, jump=True)
            self.nav_state = "digging"
            self.nav_count = 0
            self.log("nav: jump failed -> digging")
            return self.aim_pitch(obs, -25)

        if self.nav_state == "digging":
            if self.nav_count > 40:
                self.nav_state = "detouring"
                self.nav_count = 0
                self.log("nav: dig timeout(40) -> detouring")
                return self.turn(obs, amount=6)
            if target in ("water", "lava", "flowing_water", "flowing_lava"):
                self.nav_state = "detouring"
                self.nav_count = 0
                self.log("nav: fluid ahead -> detouring")
                return self.turn(obs, amount=6)
            cur = float((obs.get("orientation") or {}).get("pitch", 0.0))
            if cur > -20:
                return self.aim_pitch(obs, -25)
            if dist is not None and float(dist) <= REACH:
                return self.attack(obs)
            return self.walk(obs, forward=1, jump=True)

        if self.nav_state == "detouring":
            if self.nav_count <= 10:
                return self.walk(obs, forward=1)
            if self.nav_count <= 13:
                return self.turn(obs, amount=-4)
            self.nav_state = "moving"
            self.nav_count = 0
            self.nav_anchor = pos
            self.no_sight = 0
            self.log("nav: detour done -> moving")
            return self.walk(obs, forward=1)

        # Enter recovery only from the moving phase. Active phases above use
        # their own timers and cannot be stranded behind the stuck threshold.
        # Known limitation: re-anchoring claims progress at moved >= 2.0 while
        # this stall test needs moved < 1.0, so net movement in [1.0, 2.0) can
        # keep nav_count growing (PR6 failure trace step 1358-1500). Widening
        # this bound to <2.0 was measured to regress the verified woodcraft
        # path (local run 0/5, diverging at step 430), so the anchor rule stays
        # untouched; the PR6 hard case is instead handled by the per-step
        # short-window sidestep below (and, in practice, by log-drop pickup).
        if self.nav_state == "moving" and self.nav_count >= 12 and moved < 1.0:
            self.nav_state = "jumping"
            self.nav_count = 0
            self.log("nav: stuck -> jumping")
            return self.walk(obs, forward=1, jump=True)

        # 短窗零位移：前进帧连续没有真实位移说明前方被挡。此时只做轻量
        # 90 度侧移（不 jump/dig，避免把已经站立的 agent 挖进地下），
        # 最多换 3 个方向后放行给原逻辑（PR6 失败轨迹 step 1358-1500 的
        # 143 帧原地前进由此兜底）。
        if self.nav_state == "moving" and self.nav_still >= NAV_STILL_LIMIT:
            self.nav_still = 0
            self.nav_count = 0
            # 保留原 anchor：死区净位移仍在 [1.0,2.0) 时不应退回 jump/dig，
            # 只有真正 moved<1.0 的原有卡住逻辑才允许 jump/dig。
            self.nav_sidestep += 1
            if self.nav_sidestep <= 3:
                self.log("nav: blocked walk -> sidestep %d" % self.nav_sidestep)
                return self.turn(obs, amount=6)
            self.nav_sidestep = 0
            return self.walk(obs, forward=1)

        return self.walk(obs, forward=1)

    # ------------------------------------------------------------ 丢目标重扫闭环
    def acquire(self, obs):
        """目标丢失后的完整闭环：短暂等待 -> 视线回正 -> 系统扫 360° -> 移动再扫。

        为什么需要（world-zo6pfjk2 实测）：
            1500 步里 1334 步准星 none_in_range（盯着空气），净位移仅 14×12 格。
            攻击逻辑本身没问题（127 次攻击、8 步连续咬合），
            缺的是"丢了目标之后怎么找回来"这条路径。
        """
        hit = self.hit(obs)
        target = hit.get("block_name") or ""
        dist = hit.get("block_distance")
        visible = dist is not None and target not in ("", "none_in_range")

        if visible:
            self.acq_state = "track"
            self.acq_turns = 0
            self.acq_moves = 0
            self.no_sight = 0
            # 看到了但够不着 -> 走近（走 walk_policy，保证会跳/挖/绕）
            if target in self.ARB_CORE and float(dist) > REACH:
                return self.walk_policy(obs)
            return None

        # ---- 看不到目标 ----
        self.no_sight = getattr(self, "no_sight", 0) + 1
        if self.no_sight < 10:
            return None                     # 短暂丢失，先不打断

        cur_pitch = float((obs.get("orientation") or {}).get("pitch", 0.0))

        if self.acq_state != "rescan":
            self.acq_state = "rescan"
            self.acq_turns = 0
            self.log("acquire: target lost -> rescan")

        # 第一步：视线回正（chew 把 pitch 抬到 -25 后没人管，射线一路打空）
        if abs(cur_pitch) > 10:
            return self.aim_pitch(obs, 0)

        # 第二步：每步转 30 度，12 步扫满 360 度
        if self.acq_turns < 12:
            self.acq_turns += 1
            return self.turn(obs, amount=2)

        # 第三步：扫完一圈还是没有 -> 移动一段距离再扫
        self.acq_turns = 0
        self.acq_state = "move"
        self.acq_moves = 0
        self.log("acquire: full scan failed -> move & rescan")
        return self.walk_policy(obs)

    # ------------------------------------------------------------ 动作仲裁器
    ARB_CORE = ("wood", "log", "oak_log", "birch_log", "spruce_log", "jungle_log",
                "acacia_log", "dark_oak_log", "leaves", "leaves2", "spruce_leaves",
                "oak_leaves", "birch_leaves", "jungle_leaves", "acacia_leaves",
                "dark_oak_leaves")

    def arbitrate(self, obs):
        """动作仲裁器：一帧只允许一个控制器出手。

        优先级（高 -> 低）：
            P0 攻击   准星 4 米内有可挖方块
            P1 脱困   walk 阶梯正处于 jump/dig/detour
            P2 视觉转向 带 3 步冷却 + 同向连续 2 次才采信
            P3 其余   交给规划/探索流程
        返回 None 表示不接管。
        """
        hit = self.hit(obs)
        target = hit.get("block_name") or ""
        dist = hit.get("block_distance")

        # ---- P0：看得见就砍（离开树冠遮挡的树干也算）----
        if dist is not None and float(dist) <= REACH and target in self.ARB_CORE:
            self.no_sight = 0
            self.lock_grace = 3          # 命中即刷新保鲜期
            action, _ = self.seek_and_break(obs, LOG_BLOCKS, "wood", up_scan=True)
            return action

        # ---- P1：脱困/重扫统一交给导航状态机（单一计时器，不会互相打断）----
        if getattr(self, "nav_state", "moving") != "moving":
            return self.nav_step(obs)

        # 掉入水中（y<=62.5 且准星命中水）立即跳跃前进游上岸，避免困在水里发呆 260 步
        if (getattr(self, "scored_full", False) and _is_any(target, LIQUID_BLOCKS)
                and self._p(obs)[1] <= 63.0):
            return self.walk(obs, forward=1, jump=True)

        # ---- P2：视觉转向（冷却 + 一致性）----
        cd = getattr(self, "arb_cd", 0)
        if cd > 0:
            self.arb_cd = cd - 1
            return None
        if vision is not None and (dist is None or float(dist) > 6.0):
            off = vision.detect_offset(obs)
            if off is not None and abs(off) > 0.25:
                sign = 1 if off > 0 else -1
                if getattr(self, "arb_sign", 0) == sign:
                    self.arb_agree = getattr(self, "arb_agree", 0) + 1
                else:
                    self.arb_sign = sign
                    self.arb_agree = 1
                if self.arb_agree >= 2:
                    self.arb_cd = 3          # 转一次后必须走 3 步
                    self.arb_agree = 0
                    self.log("arbiter: vision turn %+d (off=%.2f)" % (sign, off))
                    return self.turn(obs, amount=sign)
            else:
                self.arb_agree = 0

        # ---- P3：没有需要强制接管的情况 ----
        # Inventory progression and ordinary exploration must retain control.
        return None

    # ------------------------------------------------------------ 移动执行器
    def _p(self, obs):
        p = obs.get("position") or [0, 0, 0]
        return (float(p[0]), float(p[1]), float(p[2]))

    @staticmethod
    def _dist2(a, b):
        return ((a[0] - b[0]) ** 2 + (a[2] - b[2]) ** 2) ** 0.5

    def walk_policy(self, obs):
        """Apply safety overrides, then let the single navigator own movement."""
        override = self.arbitrate(obs)
        if override is not None:
            return override

        # Water cannot be mined. Detect it from the legal image observation and
        # enter the same timed detour state used by other navigation failures.
        if vision is not None and self.nav_count % 4 == 1:
            woff = vision.water_offset(obs)
            if woff is not None and abs(woff) < 0.30:
                self.nav_state = "detouring"
                self.nav_count = 0
                self.nav_anchor = self._p(obs)
                self.log("water ahead (off=%.2f) -> detour" % woff)
                return self.turn(obs, amount=6)
        return self.nav_step(obs)

    # ------------------------------------------------------------ 向下挖竖井
    def _dig_give_up(self, obs):
        """连续恢复失败 -> 放弃当前竖井，交给水平导航换位置。"""
        self.dig_fail = 0
        self.dig_escape = 0
        self.dig_stall = 0
        self.dig_last_key = None
        self.dig_walk_last = None
        self.dig_walk_stall = 0
        self.dig_walk_turns = 0
        self.log("dig_down: repeated failures -> horizontal explore")
        return self.walk_policy(obs)

    def _dig_relocate(self, obs):
        """不可破坏/液体/无进展：抬头转向离开，有界后再试。"""
        self.dig_escape = 10
        self.dig_stall = 0
        self.dig_last_key = None
        self.dig_walk_last = None
        self.dig_walk_stall = 0
        self.lock_key = None
        self.lock_hits = 0
        return self.turn(obs, amount=6)

    @staticmethod
    def _public_dig_progress(obs):
        """公开 last_action 是否显示上一步攻击产生了进展（掉落/位移）。"""
        last = obs.get("last_action")
        if not isinstance(last, dict):
            return False
        action = last.get("action")
        if not isinstance(action, list) or len(action) < 6 or action[5] != 3:
            return False
        delta = last.get("inventory_delta")
        if isinstance(delta, dict) and delta:
            return True
        moved = last.get("position_delta")
        if isinstance(moved, list):
            return any(abs(float(v)) > 0.05 for v in moved[:3])
        return False

    def dig_down(self, obs):
        """低头对准脚下方块连续挖，形成 1×1 竖井，直到挖到石头层。

        为什么需要它：石头在地下，surface 的 grass/dirt 不在 STONE_BLOCKS 里，
        原来的 seek_and_break 在草原上会一直找不到 stone。

        P1-04：基岩/液体不可挖；同一目标长期无公开进展时必须有界脱困并
        换路线，而不是原地 yaw 空转到时限。
        """
        hit = self.hit(obs)
        cur = float((obs.get("orientation") or {}).get("pitch", 0.0))
        # Finish horizontal relocation before aiming down for the next shaft.
        if self.dig_escape > 0:
            if abs(cur) > 15:
                return self.aim_pitch(obs, 0)
            self.dig_escape -= 1
            return self.walk(obs, forward=1)
        if cur < 70:
            return self.aim_pitch(obs, 90)
        name = hit.get("block_name") or ""
        # 基岩/液体：不攻击，有界恢复后换路线。
        if _is_any(name, UNBREAKABLE_BLOCKS) or _is_any(name, LIQUID_BLOCKS):
            self.dig_fail = getattr(self, "dig_fail", 0) + 1
            self.log("dig_down: %s is not mineable" % name)
            if self.dig_fail >= 3:
                return self._dig_give_up(obs)
            return self._dig_relocate(obs)
        if (self.scored_full and _is_any(name, IRON_BLOCKS)
                and not self.inv(obs)[0].get("stone_pickaxe")):
            return self._dig_relocate(obs)
        dist = hit.get("block_distance")
        if dist is not None and dist <= REACH and name not in ("", "none_in_range"):
            key = self._block_key(hit)
            # 进入攻击分支：walk 停滞状态清零，不影响连续攻击/dig_stall。
            self.dig_walk_last = None
            self.dig_walk_stall = 0
            if key != getattr(self, "dig_last_key", None) or self._public_dig_progress(obs):
                self.dig_stall = 0
            else:
                self.dig_stall = getattr(self, "dig_stall", 0) + 1
            self.dig_last_key = key
            if key != getattr(self, "lock_key", None):
                self.lock_key = key
                self.lock_hits = 0
                self.log("dig_down on %s at %s" % (name, key))
            self.lock_hits = getattr(self, "lock_hits", 0) + 1
            if self.lock_hits > 200 or self.dig_stall >= DIG_STALL_LIMIT:
                self.dig_fail = getattr(self, "dig_fail", 0) + 1
                self.log("dig_down: no progress (%d hits) -> relocate" % self.lock_hits)
                if self.dig_fail >= 3:
                    return self._dig_give_up(obs)
                return self._dig_relocate(obs)
            return self.attack(obs)
        self.dig_stall = 0
        self.dig_last_key = None
        # 目标不在攻击距离：先走过去；公开 position 短窗零位移 -> jump/turn/换路线。
        pos = self._p(obs)
        last = getattr(self, "dig_walk_last", None)
        if last is not None and self._dist2(pos, last) < 0.05:
            self.dig_walk_stall = getattr(self, "dig_walk_stall", 0) + 1
        else:
            self.dig_walk_stall = 0
            self.dig_walk_turns = 0
        self.dig_walk_last = pos
        if self.dig_walk_stall >= 36:
            self.dig_walk_stall = 0
            self.dig_walk_last = None
            self.dig_walk_turns = getattr(self, "dig_walk_turns", 0) + 1
            if self.dig_walk_turns >= 2:
                self.dig_walk_turns = 0
                self.log("dig_down: walk still stalled -> walk_policy")
                return self.walk_policy(obs)
            self.log("dig_down: walk stalled x36 -> turn 90")
            return self.turn(obs, amount=6)
        if self.dig_walk_stall >= 12:
            self.log("dig_down: walk stalled x12 -> jump forward")
            return self.walk(obs, forward=1, jump=True)
        return self.walk(obs, forward=1)            # 脚下没方块就挪一步

    def _iron_stair_step(self, obs):
        """Open an adjacent step and verify its support from the current ledge."""
        x, y, z = self._p(obs)
        feet = round(y)
        cell = (math.floor(x), math.floor(z))
        orientation = obs.get("orientation") or {}
        yaw = float(orientation.get("yaw", 0))
        hit = self.hit(obs)
        state = self.iron_stair
        if state is not None and state["phase"] == 3 and cell == state["target"]:
            if y > state["feet"] - 0.85:
                state["budget"] -= 1
                if state["budget"] > 0:
                    return self.noop(obs)
            self.iron_stair = None
            state = None
        if abs(y - feet) > 0.08:
            return self.noop(obs)
        if state is None or state["feet"] != feet or state["origin"] != cell:
            dx, dz = ((0, 1), (-1, 0), (0, -1), (1, 0))[round(yaw / 90) % 4]
            state = self.iron_stair = {
                "origin": cell, "target": (cell[0] + dx, cell[1] + dz),
                "feet": feet, "phase": 0, "budget": 125,
            }
        state["budget"] -= 1
        if state["budget"] <= 0 or _is_any(hit.get("block_name"), LIQUID_BLOCKS):
            self.iron_stair = None
            return self.turn(obs, amount=6)
        tx, tz = state["target"]
        direction, distance = self._yaw_to_point((x, y, z), (tx, feet, tz))
        turn = round(((direction - yaw + 180) % 360 - 180) / 15)
        if turn:
            return self.turn(obs, amount=turn)
        if state["phase"] == 3:
            return self.walk(obs)

        level = feet + 1 - state["phase"]
        pitch = math.degrees(math.atan2(y + 1.62 - level - 0.5, distance))
        aim = self.aim_pitch(obs, pitch)
        if aim[3] != 12:
            return aim
        traced = self._block_key(hit)
        if self._solid_mine_target(hit) and traced == (tx, level, tz):
            return self.attack(obs)
        if state["phase"] < 2:
            state["phase"] += 1
            return self.noop(obs)
        if traced == (tx, feet - 2, tz) and self._solid_mine_target(hit):
            state["phase"] = 3
            return self.walk(obs)
        # Unknown support, a wall hit at a different height, or open air.
        self.iron_stair = None
        return self.turn(obs, amount=6)

    def _shallow_turn(self, state):
        state["heading"] = (state["heading"] + 1) % 4
        state["leg"] = 0
        state["target"] = None
        state["blocked"] += 1

    def _shallow_square_step(self, obs, cobble, need):
        """Mine a two-block-high corridor about five blocks below the entrance."""
        position = self._p(obs)
        x, y, z = position
        cell = (math.floor(x), math.floor(z))
        view = obs.get("orientation") or {}
        pitch, yaw = float(view.get("pitch", 0)), float(view.get("yaw", 0))
        hit = self.hit(obs)
        name = hit.get("block_name") or ""
        distance = hit.get("block_distance")
        traced = self._block_key(hit)
        unsafe = _is_any(name, LIQUID_BLOCKS + UNBREAKABLE_BLOCKS)
        state = self.shallow_mine
        if state is None:
            if cobble >= need:
                return None
            state = self.shallow_mine = {
                "surface": math.floor(y + 0.05), "floor": None, "route": [cell],
                "heading": round(yaw / 90) % 4, "leg": 0, "target": None,
                "phase": "head", "frames": 0, "target_frames": 0,
                "ore": cobble, "last_progress": 0, "blocked": 0, "climb_frames": 0,
                "ceiling_checked": False, "returning": False,
            }
        state["frames"] += 1
        if cobble > state["ore"]:
            state["ore"] = cobble
            state["last_progress"] = state["frames"]
            state["blocked"] = 0
        if not state["returning"] and (
            cobble >= need or state["blocked"] >= 5
            or state["frames"] - state["last_progress"] > 420 or state["frames"] >= 1100
        ):
            state["returning"] = True
            state["last_progress"] = state["frames"]
            state["target_frames"] = 0
        if state["frames"] >= 1400:
            self.shallow_mine = None
            return self._furnace_return_step(obs) if y < state["surface"] - 0.6 else self.walk_policy(obs)

        floor = state["floor"]
        if floor is None and not state["returning"]:
            if y > state["surface"] - 4.95:
                if pitch < 83:
                    return self.aim_pitch(obs, 90)
                if unsafe:
                    if y >= state["surface"] - 0.1:
                        state["target_frames"] += 1
                        if state["target_frames"] % 7 == 1:
                            return self.turn(obs, amount=6)
                        state["route"][0] = cell
                        return self.walk(obs)
                    state["floor"] = math.floor(y + 0.05)
                    return self.aim_pitch(obs, 0)
                # Only break the confirmed supporting block in the shaft.
                if (self._solid_mine_target(hit)
                        and traced == (cell[0], math.floor(y + 0.05) - 1, cell[1])):
                    return self.attack(obs)
                return self.noop(obs)
            # Use the intended floor even if falling blocks let us overshoot it.
            floor = state["floor"] = state["surface"] - 5
            state["route"] = [cell]

        # Once the current batch is ready, backtrack through confirmed cells.
        if state["returning"] and len(state["route"]) > 1 and (floor is None or y >= floor - 0.6):
            route = state["route"]
            if cell == route[-2]:
                route.pop()
                state["last_progress"] = state["frames"]
                return self.noop(obs)
            if state["frames"] - state["last_progress"] <= 80:
                return self._shallow_walk_to_cell(obs, route[-2])
            # A blocked breadcrumb can be avoided by climbing from here.
            state["route"] = [cell]
        climb_y = state["surface"] if state["returning"] else floor
        if climb_y is not None and y < climb_y - 0.6:
            if y < climb_y - 0.9 and abs(y - round(y)) > 0.09 and self.pillar is None:
                return self.noop(obs)  # Wait for a settled foot position.
            state["climb_frames"] += 1
            if state["climb_frames"] > 120:
                self.shallow_mine = None
                return self._furnace_return_step(obs)
            if self.pillar is None and not state["ceiling_checked"]:
                # The player can straddle a cell boundary, so a vertical ray
                # alone can miss an overhang that intersects the player's head.
                if self.pillar_failures:
                    if pitch > -50 or pitch < -70:
                        return self.aim_pitch(obs, -60)
                    if (self._solid_mine_target(hit) and traced is not None
                            and traced[1] >= math.floor(y + 0.05) + 2
                            and distance <= 2):
                        return self.attack(obs)
                    if state["climb_frames"] % 4 != 0:
                        return self.turn(obs, amount=6)
                    self.pillar_failures = 0
                    state["ceiling_checked"] = True
                    return self.aim_pitch(obs, 90)
                if pitch > -83:
                    return self.aim_pitch(obs, -90)
                if unsafe:
                    state["returning"] = True
                    return self.noop(obs)
                if (self._solid_mine_target(hit)
                        and traced == (cell[0], math.floor(y + 0.05) + 2, cell[1])):
                    return self.attack(obs)
                state["ceiling_checked"] = True
            action = self._climb_out(obs)
            if self.pillar is not None:
                state["ceiling_checked"] = False
            return action
        state["climb_frames"] = 0
        state["ceiling_checked"] = False
        if state["returning"]:
            if cobble < need and y >= state["surface"] - 0.5:
                # Start a fresh square away from the exhausted shaft.
                state["frames"] = max(state["frames"], 1100)
                state["target_frames"] += 1
                if state["target_frames"] <= 8:
                    if state["target_frames"] == 1:
                        return self.turn(obs, amount=6)
                    if pitch > 10:
                        return self.aim_pitch(obs, 0)
                    return self.walk(obs)
            self.shallow_mine = None
            return None

        if state["target"] is None:
            dx, dz = ((0, 1), (-1, 0), (0, -1), (1, 0))[state["heading"]]
            state["target"] = (cell[0] + dx, cell[1] + dz)
            state["phase"] = "head"
            state["target_frames"] = 0
        target = state["target"]
        state["target_frames"] += 1
        if cell == target and state["phase"] == "move":
            if math.hypot(x - target[0] - 0.5, z - target[1] - 0.5) <= 0.42:
                state["route"].append(cell)
                state["leg"] += 1
                state["last_progress"] = state["frames"]
                state["blocked"] = 0
                state["target"] = None
                if state["leg"] == 4:
                    state["heading"] = (state["heading"] + 1) % 4
                    state["leg"] = 0
                return self.noop(obs)
        if state["target_frames"] > 155 or unsafe:
            self._shallow_turn(state)
            return self.turn(obs, amount=6)
        if state["phase"] == "move":
            return self._shallow_walk_to_cell(obs, target)

        tx, tz = target
        desired, horizontal = self._yaw_to_point(position, (tx, floor, tz))
        if desired is not None:
            turn = round(((desired - yaw + 180) % 360 - 180) / 15)
            if turn:
                return self.turn(obs, amount=turn)
        level = floor + (1 if state["phase"] == "head" else 0)
        if state["phase"] == "support":
            height = floor - 0.2
        else:
            height = level + 0.5
        aim = math.degrees(math.atan2(y + 1.62 - height, horizontal))
        if abs(pitch - aim) > 7.5:
            return self.aim_pitch(obs, aim)
        if traced == (tx, level, tz) and self._solid_mine_target(hit):
            return self.attack(obs)  # Hold the ray until this cell is cleared.
        if state["phase"] != "head" and traced == (tx, floor - 1, tz) and not unsafe:
            state["phase"] = "move"
            return self._shallow_walk_to_cell(obs, target)
        if state["phase"] != "support" and (distance is None or distance >= horizontal):
            state["phase"] = "feet" if state["phase"] == "head" else "support"
            return self.noop(obs)
        # Quantized pitch can hit the near edge of the wrong cell. Try a few
        # distinct probe angles before giving this direction to the next leg.
        if state["target_frames"] % 12 == 0:
            self._shallow_turn(state)
            return self.turn(obs, amount=6)
        return self.aim_pitch(obs, aim + (15 if pitch < aim else -15))

    def _shallow_walk_to_cell(self, obs, target):
        """Center each actual step before scheduling another corridor block."""
        pos = self._p(obs)
        yaw = float((obs.get("orientation") or {}).get("yaw", 0))
        desired, _ = self._yaw_to_point(pos, (target[0], pos[1], target[1]))
        if desired is None:
            return self.noop(obs)
        turn = round(((desired - yaw + 180) % 360 - 180) / 15)
        if turn:
            return self.turn(obs, amount=turn)
        return self.walk(obs)

    # ------------------------------------------------------------ 主循环
    def act(self, observation):
        self.ticks += 1
        counts, slots, equipped = self.inv(observation)
        hit = self.hit(observation)
        self._track_table(observation)
        self._track_furnace(observation)
        self._update_table_state(observation)
        self._update_furnace_state(observation)
        self._update_torch_state(observation, counts)
        if (getattr(self, "table_pending", False)
                or getattr(self, "furnace_pending", False)
                or getattr(self, "torch_pending", False)):
            return self.noop(observation)
        if self.pillar is not None:
            return self._climb_out(observation)
        # 全局防溺水保护：身处水体 (y<=63.2 且见水，或水下掉血) 时必须按跳跃键浮头游上岸，杜绝溺水扣分！
        if self.scored_full:
            pos_h = self._p(observation)
            hp_now = float(observation.get("health", 20.0) or 20.0)
            if (pos_h[1] <= 63.2 and _is_any(hit.get("block_name"), ("water", "flowing_water"))
                    and (hit.get("block_distance") is None or float(hit["block_distance"]) <= 4.0)):
                return self.walk(observation, forward=1, jump=True)
            if pos_h[1] <= 63.2 and hp_now < 19.0 and counts.get("wooden_pickaxe", 0) == 0:
                return self.walk(observation, forward=1, jump=True)
        # 放置失败后先做一个有界的换姿势动作，再重试，避免原地死循环。
        recovery = getattr(self, "table_recover", None)
        if recovery is not None:
            self.table_recover = None
            self.log("table recovery: %s" % recovery)
            if recovery == "aim":
                return self.aim_pitch(observation, 55)
            if recovery == "turn":
                return self.turn(observation, amount=6)
            return self.walk(observation, forward=1)

        log_n = counts.get("log", 0) + counts.get("log2", 0) + counts.get("wood", 0)
        planks = counts.get("planks", 0)
        sticks = counts.get("stick", 0)
        tables = counts.get("crafting_table", 0)
        wpick = counts.get("wooden_pickaxe", 0)
        cobble = counts.get("cobblestone", 0)
        spick = counts.get("stone_pickaxe", 0)
        furnace = counts.get("furnace", 0)
        stone_durability = self._durability(observation.get("inventory") or [],
                                             "stone_pickaxe")

        # ===== 目标全部达成 -> 待命 =====
        if self.goals and all(
            counts.get(g, 0) > 0 or (g == "log" and counts.get("log2", 0) > 0)
            for g in self.goals
        ):
            return self.noop(observation)

        # ===== 木制阶段：严格按材料预算推进 =====
        # 材料账：木板 9 = 工作台4 + 木棍2(→木棍4) + 木镐3
        # 重要：只用 observation["craftable"]（环境给出的合法可合成列表）作为
        # 权威信号——因为 nearby_tools.table 实测恒为 False，不能作为判据。
        craftable = set(observation.get("craftable") or [])
        # 已有更高一级的镐（石镐/铁镐）时不再回退重走木制；官方里程碑是
        # “曾经合法获得”，旧木镐丢失不撤销已有进度（P1-05）。
        if wpick == 0 and spick == 0 and counts.get("iron_pickaxe", 0) == 0:
            # 木制阶段若不慎掉进地表天然矿洞/峡谷 (y<58)，优先清顶垫块/挖阶梯爬回地面找树！
            if self.scored_full and self._p(observation)[1] < 58.0:
                return self._climb_out(observation)
            # 5/5 实跑验证：记录产出 log2 的树干并拉黑 4.5 格半径；连续新增 2 块 log2 时
            # 走 50 步 nav_step 逃离，途中见到未拉黑的新树干立刻停步开砍。
            good_wood = counts.get("log", 0) + planks + sticks
            cur_log2 = counts.get("log2", 0)
            pos_now = self._p(observation)
            if self.scored_full:
                self.wood_explored_cells.add(self._wood_exploration_cell(pos_now[0], pos_now[2]))
            normal_logs = counts.get("log", 0)
            if self.scored_full and normal_logs > self.last_normal_log_count:
                trunk = self.pickup_target
                if trunk is None and self.recent_log_drop is not None:
                    point, drop_tick = self.recent_log_drop
                    # Items from higher blocks can land after the initial
                    # pickup approach has already finished.
                    if self.ticks - drop_tick <= 45 and self._yaw_to_point(pos_now, point)[1] <= 2.5:
                        trunk = point
                trunk = trunk or self.wood_key
                if trunk is not None and all(value is not None for value in trunk):
                    tx, ty, tz = trunk
                    self.trunk_probes = [(tx, ty + offset, tz) for offset in (1, 2, -1)]
                    self.trunk_probe_budget = 170
            self.last_normal_log_count = normal_logs
            if good_wood > self.last_good_wood_count:
                self.log2_streak = 0
                self.wood_relocate_steps = 0
            elif cur_log2 > self.last_log2_count:
                self.log2_streak += (cur_log2 - self.last_log2_count)
                if self.scored_full:
                    tc = self.last_wood_target or (pos_now[0], pos_now[2])
                    if not any(math.hypot(tc[0] - bx, tc[1] - bz) <= 3.0 for bx, bz in self.bad_tree_centers):
                        self.bad_tree_centers.append(tc)
                        self.log("blacklisted log2 tree at (%.1f, %.1f)" % tc)
                    self.wood_key = None
                    self.wood_hits = 0
                    self.lock_key = None
                    self.lock_hits = 0
            self.last_good_wood_count = good_wood
            self.last_log2_count = cur_log2

            need_more_planks = (not self.table_placed and tables == 0 and planks < 7)
            streak_limit = 1 if (planks == 0 and sticks == 0) else 2
            if "planks" in craftable or not need_more_planks:
                self.wood_relocate_steps = 0
            elif (
                (self.scored_full and self.log2_streak >= streak_limit and not counts.get("log"))
                or (not self.scored_full and cur_log2 >= self.next_log2_relocation and not counts.get("log"))
            ):
                self.log2_streak = 0
                self.next_log2_relocation = cur_log2 + 6
                self.wood_relocate_steps = 110 if self.scored_full else 70
                self._clear_pickup()
                self.nav_state = "moving"
                self.nav_anchor = None
                if self.scored_full:
                    self.escape_start = pos_now
                    self.escape_last_pos = pos_now
                    self.escape_stall = 0
                    # Pick a heading from the ground explored in this episode.
                    cur_yaw = float((observation.get("orientation") or {}).get("yaw", 0.0))
                    self.escape_yaw = self._wood_escape_heading(pos_now, cur_yaw)
                    delta = (self.escape_yaw - cur_yaw + 180.0) % 360.0 - 180.0
                    turn_amt = max(-12, min(12, int(round(delta / 15.0))))
                    if turn_amt:
                        return self.turn(observation, amount=turn_amt)
                    return self.walk(observation, forward=1, jump=True)
                return self.turn(observation, amount=6)
            if self.wood_relocate_steps:
                if self.scored_full:
                    moved_total = (self._dist2(pos_now, self.escape_start)
                                   if self.escape_start is not None else 0.0)
                    # 已真正净跨出 >= 28 格，立刻结束穿林逃离去试探新林地的树！
                    if moved_total >= 28.0:
                        self.wood_relocate_steps = 0
                        self.escape_start = None
                    else:
                        self.wood_relocate_steps -= 1
                        step_d = (self._dist2(pos_now, self.escape_last_pos)
                                  if self.escape_last_pos is not None else 1.0)
                        self.escape_last_pos = pos_now
                        self.escape_stall = 0 if step_d > 0.06 else self.escape_stall + 1
                        hit_name = (hit.get("block_name") or "").lower()
                        hit_dist = hit.get("block_distance")
                        # 遇水大转 90 度；遇树干/陡坡小偏 30 度绕过，避免 90 度连转掉头回黑森林！
                        if _is_any(hit_name, LIQUID_BLOCKS):
                            self.escape_stall = 0
                            self.escape_yaw = (self.escape_yaw + 90.0) % 360.0
                            return self.turn(observation, amount=6)
                        if self.escape_stall >= 10:
                            self.escape_stall = 0
                            self.escape_yaw = (self.escape_yaw + 30.0) % 360.0
                            return self.turn(observation, amount=2)
                        pitch = float((observation.get("orientation") or {}).get("pitch", 0))
                        if abs(pitch) > 10:
                            return self.aim_pitch(observation, 0)
                        # 前方贴脸是树叶/草障 -> 立刻一刀砍穿继续疾行！
                        if _is_any(hit_name, OBSTACLES) and hit_dist is not None and float(hit_dist) <= 2.5:
                            return self.attack(observation)
                        cur_yaw = float((observation.get("orientation") or {}).get("yaw", 0.0))
                        delta = (self.escape_yaw - cur_yaw + 180.0) % 360.0 - 180.0
                        if abs(delta) > 18.0:
                            return self.turn(observation, amount=max(-12, min(12, int(round(delta / 15.0)))))
                        return self.walk(observation, forward=1, jump=(self.escape_stall >= 2 or self.wood_relocate_steps % 4 == 0))
                else:
                    self.wood_relocate_steps -= 1
                    pitch = float((observation.get("orientation") or {}).get("pitch", 0))
                    if self.wood_relocate_steps == 69 and abs(pitch) > 10:
                        return self.aim_pitch(observation, 0)
                    if _is_any(hit.get("block_name"), LIQUID_BLOCKS):
                        return self.turn(observation, amount=6)
                    return self.nav_step(observation)
            # 原木掉落物捡取优先于继续采集（但别打断可立即完成的木镐合成）。
            if self.pickup_steps > 0 and "wooden_pickaxe" not in craftable:
                if log_n > self._pickup_base_log:
                    self._clear_pickup()        # 已捡到，立刻恢复正常进度
                else:
                    action = self._pickup_step(observation)
                    if action is not None:
                        return action
            # Craft whenever the environment supports it, including during a reposition.
            if "wooden_pickaxe" in craftable:
                return craft_action(observation, "wooden_pickaxe")
            if self.table_reclaim_target is not None:
                action = self._reclaim_wood_table(observation, tables)
                if action is not None:
                    return action
            # 换位重放：工作台放下后环境没识别到 -> 先走开一段再放一个新的
            if getattr(self, "relocate", 0) > 0:
                self.relocate -= 1
                if self.relocate % 4 == 0:
                    return self.turn(observation, amount=3)
                return self.walk(observation, forward=1)
            # 顺序很重要：先把已有的工作台放出去，再做别的。
            # （v20 的教训：把「木板<9 就砍树」放最前，会在做完台子后
            #   因为木板降到 3 又回去砍树，台子永远躺在背包里 -> 放置 0 次）
            if tables >= 1 and not self.table_placed and not self.table_pending:
                if self.table_fail >= 3:
                    self.table_fail = 0
                    self.table_abandon_logged = False
                    self.relocate = 12
                    self.log("table placement failed 3x -> relocate and retry")
                    return self.walk(observation, forward=1)
                slot = slots.get("crafting_table")
                if slot is None:
                    return self.noop(observation)
                # Remember reachable timber seen while turning to place the bench.
                # The next surface supply trip can start here after bench recovery.
                if self.scored_full and _is_any(hit.get("block_name"), LOG_BLOCKS):
                    key = self._block_key(hit)
                    if (key and None not in key and hit.get("block_distance") is not None
                            and hit["block_distance"] <= REACH):
                        self.charcoal_trunk = key
                # Aim at a support one level below our feet so the table lands
                # on our level. A table on top of a ledge can be visible but
                # outside the crafting mask, even at less than one block away.
                floor_y = math.floor(self._p(observation)[1] + 0.05)
                support_y = hit.get("traced_block_y")
                if (self.fast_stone or self.scored_full) and support_y is not None and self.place_walk < 16:
                    if support_y != floor_y - 1 or not self._solid_mine_target(hit):
                        self.place_walk += 1
                        pitch = float((observation.get("orientation") or {}).get("pitch", 0))
                        if not 40 <= pitch <= 65:
                            return self.aim_pitch(observation, 45)
                        return self.turn(observation, amount=3)
                if not hit.get("block_name") or hit.get("block_name") == "none_in_range":
                    cur_pitch = float((observation.get("orientation") or {}).get("pitch", 0.0))
                    if cur_pitch < 40:
                        return self.aim_pitch(observation, 55)
                    self.place_walk = getattr(self, "place_walk", 0) + 1
                    if self.place_walk % 3 == 0:
                        return self.turn(observation, amount=3)
                    return self.walk(observation, forward=1)
                return self._send_place(observation, slot, "crafting_table")

            if "wooden_pickaxe" in craftable:
                return craft_action(observation, "wooden_pickaxe")

            # 等待工作台被识别期间仍要补料：木板/木棍不依赖台子，必须放在
            # tbl_wait 之前，否则“放台后 60 步只走不补料”（P1-03）。
            plank_target = 9
            if self.scored_full and self.table_placed:
                plank_target = 3 + (2 if sticks < 2 else 0)
            if log_n >= 1 and planks < plank_target and "planks" in craftable:
                return craft_action(observation, "planks")
            if sticks < 2 and planks >= 2 and "stick" in craftable:
                return craft_action(observation, "stick")
            # 做工作台必须留够木镐的材料：
            # 实测 world-ym20nayz 里工作台放下了、nearby_tools 也真了 104 步，
            # 但因为只剩 2 个木板，craftable 里始终没有木镐。
            if (not self.table_placed and tables == 0 and planks >= 7
                    and sticks >= 2 and "crafting_table" in craftable):
                # Placement turns away from the trunk. Save its last observed
                # block so the charcoal kit can check it before roaming.
                if self.scored_full and _is_any(hit.get("block_name"), LOG_BLOCKS):
                    target = self._block_key(hit)
                    if target is not None and all(value is not None for value in target):
                        self.charcoal_trunk = target
                return craft_action(observation, "crafting_table")

            if self.table_placed:
                # 刚放下工作台时，环境的 craftable 掩码要等观测刷新才更新，
                # 此时若立刻走开就永远等不到（实测放置 1 次却始终无木镐）。
                # 所以先原地站 4 步等刷新，再考虑换位置。
                self.tbl_wait = getattr(self, "tbl_wait", 0) + 1
                if self.tbl_wait <= 4:
                    return self.noop(observation)
                if self.table_pos is not None and planks >= 3 and sticks >= 2:
                    if self.tbl_wait <= 12:
                        if self.table_pos[1] - self._p(observation)[1] >= 0.75:
                            return self.walk(observation, jump=True)
                        action = self.walk(observation, forward=0)
                        action[1] = 1 if self.tbl_wait < 9 else 2
                        return action
                    action = self._reclaim_wood_table(observation, tables)
                    if action is not None:
                        return action
                # 60 步还没解锁 -> 判定环境没识别到这张台子，换位置重放
                if self.tbl_wait > 60:
                    self.table_placed = False
                    self.tbl_wait = 0
                    self.relocate = 12
                    self.tries = getattr(self, "tries", 0) + 1
                    self.log("table not detected -> retry #%d at new spot" % self.tries)
                    return self.walk(observation, forward=1)
                self.tbl_steps = getattr(self, "tbl_steps", 0) + 1
                phase = self.tbl_steps % 16
                if phase < 6:
                    return self.walk(observation, forward=1)
                if phase < 9:
                    return self.walk(observation, forward=2)
                if phase < 12:
                    return self.turn(observation, amount=3)
                return self.walk(observation, forward=1)

            if self.scored_full:
                action = self._probe_collected_trunk(observation)
                if action is not None:
                    return action
            # Detect a blocked approach even when visual steering preempts nav_step.
            if self.fast_stone:
                pos = self._p(observation)
                if (self.nav_state != "moving"
                        or self.wood_search_anchor is None
                        or self._dist2(pos, self.wood_search_anchor) >= 0.8
                        or _is_any(hit.get("block_name"), LOG_BLOCKS + OBSTACLES)):
                    self.wood_search_anchor = pos
                    self.wood_search_stall = 0
                else:
                    self.wood_search_stall += 1
                if self.wood_search_stall >= 20:
                    if self.wood_search_stall == 28:
                        self.wood_search_stall = 0
                        return self.turn(observation, amount=6)
                    return self.walk(observation, jump=True)
            action, _ = self.seek_and_break(observation, LOG_BLOCKS, "wood", up_scan=True)
            return action

        # ===== 支线任务（煤炭/木炭 + 火把合成 + 低头必中放置，满分 +5 分）=====
        side_action = self._side_quest_step(observation, counts, slots, craftable)
        if side_action is not None:
            return side_action
        if "iron_pickaxe" in craftable:
            return craft_action(observation, "iron_pickaxe")

        # 两把石镐、火把和铁镐共需 7 根木棍，木棍配方每次产出 4 根。
        if self.scored_full and wpick >= 1 and spick == 0 and furnace == 0:
            need_charcoal = not self.coal_seen and not self.torch_seen
            min_sticks = 7 if not self.torch_seen else 6
            if sticks < min_sticks and "stick" in craftable:
                return craft_action(observation, "stick")
            # Use existing surplus only: bank a third pick's handles without
            # another tree trip or consuming the last plank/charcoal log.
            if tables >= 1 and sticks < 10 and planks >= 3 and "stick" in craftable:
                return craft_action(observation, "stick")
            logs = counts.get("log", 0)
            # If six sticks already cover the first stone pick, torch and
            # final iron pick, hold the only charcoal input rather than trade
            # five side points for an optional replacement. Fuel must be separate.
            keep_charcoal_log = (need_charcoal and logs == 1 and sticks >= 6
                                 and (counts.get("log2", 0) > 0 or planks > 0))
            if sticks < min_sticks and "planks" in craftable and not keep_charcoal_log:
                return craft_action(observation, "planks")
            if not self.carry_reclaim_done_wood:
                reclaim = self._reclaim_table_into_bag(observation, tables, "wood")
                if reclaim is not None:
                    return reclaim
            need_kit = (sticks < min_sticks and not keep_charcoal_log) or (need_charcoal and logs < 1)
            # On a fast opening, finish the current harvest or pickup before
            # descending. The extra budget cannot fund open-ended exploration.
            finishing_harvest = self.pickup_steps > 0 or (
                self.wood_hits > 0 and self.wood_key == self._block_key(hit)
                and _is_any(hit.get("block_name"), LOG_BLOCKS))
            kit_limit = 320 if self.ticks < 1400 and finishing_harvest else 230
            if need_kit and self._near_surface(observation) and self.charcoal_log_steps < kit_limit:
                self.charcoal_log_steps += 1
                # seek_and_break schedules a pickup when its log breaks. Keep
                # that pickup active here just as we do before the wooden pickaxe.
                if self.pickup_steps > 0:
                    action = self._pickup_step(observation)
                    if action is not None:
                        return action
                if self.charcoal_trunk is not None:
                    if self.charcoal_trunk not in self.trunk_probes:
                        self.trunk_probes.insert(0, self.charcoal_trunk)
                    self.trunk_probe_budget = max(self.trunk_probe_budget, 100)
                    self.charcoal_trunk = None
                action = self._probe_collected_trunk(observation)
                if action is not None:
                    return action
                action, _ = self.seek_and_break(observation, LOG_BLOCKS, "wood", up_scan=True)
                return action

        # ===== 备用工作台（便携式）=====
        # 思路（用户建议）：与其挖完矿跑回原工作台，不如多囤 4 个木板
        # 做一个「随身工作台」，到矿区就地放下就地合成，省掉回程。
        if (wpick >= 1 and spick == 0 and furnace == 0
                and (not self.goals or "furnace" not in self.goals)
                and not getattr(self, "spare_table", False)):
            craftable = set(observation.get("craftable") or [])
            # S04：成品 recipe 已可用时优先制作，不让备用台囤料挡路。
            if "stone_pickaxe" in craftable:
                return craft_action(observation, "stone_pickaxe")
            if "furnace" in craftable:
                return craft_action(observation, "furnace")
            # S05：只有背包真实携带 crafting_table 才认为有便携台；
            # 发出 craft 请求本身不代表成功（下一帧由 inventory 确认）。
            deadline = getattr(self, "spare_deadline", None)
            if tables >= 1:
                self.spare_table = True
                self.spare_deadline = None
                self.log("portable table carried (%d) -> continue" % tables)
            elif deadline is not None and self.ticks >= deadline:
                # 跳过是一次性决定：不能清空 deadline（否则下一帧又重置 900 步
                # 重启囤木；stone-v3 实跑因此卡在找树 2600+ 步）。
                self.log("spare table skipped (deadline)")
                self.spare_table = True
                self.spare_deadline = None
            else:
                if deadline is None:
                    self.spare_deadline = self.ticks + 900      # 最多再花 900 步囤料
                if "crafting_table" in craftable and planks >= 4:
                    self.log("craft portable crafting_table")
                    return craft_action(observation, "crafting_table")
                if log_n >= 1 and "planks" in craftable:
                    return craft_action(observation, "planks")
                action, _ = self.seek_and_break(observation, LOG_BLOCKS, "wood",
                                                up_scan=True)
                return action

        # Once the iron batch is secured, reserve the bench and sticks for the
        # final pickaxe even if the current stone pick is nearly broken.
        iron_batch_ready = counts.get("iron_ore", 0) + counts.get("iron_ingot", 0) >= 3
        if (spick >= 1 and furnace == 0 and stone_durability is not None
                and stone_durability <= 35 and cobble >= 3
                and not (self.scored_full and (self.furnace_placed or iron_batch_ready))):
            if "stone_pickaxe" in craftable:
                return craft_action(observation, "stone_pickaxe")
            replacement = self._table_step(observation, counts, slots, craftable)
            if replacement is not None:
                return replacement

        furnace_ready = furnace > 0 or getattr(self, "furnace_placed", False)

        # ===== 石器阶段 =====
        # 目标：cobblestone×3 → stone_pickaxe；再 cobblestone×8 → furnace
        # 关键：石头在地下，必须「向下挖」；且挖石头前要手持镐子。
        if not furnace_ready or (spick == 0 and not self.scored_full):
            need = 3 if spick == 0 else 8
            pick_name = self._best_pick(counts) or (
                "wooden_pickaxe" if spick == 0 else "stone_pickaxe")
            want = "stone_pickaxe" if spick == 0 else "furnace"
            # v5c：石镐后、熔炉前先确保台子就绪（有界准备/回台），
            # 避免下井后 tables=0、planks<4、无木可捡的 37 次无效 seek wood。
            if want in craftable:
                self.shallow_mine = None
                return craft_action(observation, want)
            if self.fast_stone and (cobble < need or self.shallow_mine is not None):
                if cobble < need and not equipped.get(pick_name) and slots.get(pick_name) is not None:
                    return slot_action(observation, "equip", slots[pick_name])
                action = self._shallow_square_step(observation, cobble, need)
                if action is not None:
                    return action
            target = self.alcove_table_pos or self.table_pos
            has_materials = cobble >= need and (want == "furnace" or sticks >= 2)
            if (has_materials and target is not None and tables == 0
                    and target[1] - self._p(observation)[1] >= 1.2):
                return self._furnace_return_step(observation)
            if (has_materials and target is not None and self.tbl_wait < 60
                    and (tables == 0 or not self.scored_full)
                    and (self.alcove_table_pos is not None
                         or (hit.get("traced_block_y") is not None
                             and self._near_table(observation)))):
                self.tbl_wait += 1
                pos = self._p(observation)
                if target[1] - pos[1] > 0.8 and self.tbl_wait > 8:
                    return self._climb_out(observation)
                yaw, distance = self._yaw_to_point(pos, target)
                orientation = observation.get("orientation") or {}
                aim = self.noop(observation)
                if yaw is not None:
                    delta = (yaw - float(orientation.get("yaw", 0)) + 180) % 360 - 180
                    aim[4] = 12 + round(delta / 15)
                pitch = math.degrees(math.atan2(pos[1] + 1.62 - target[1] - 0.65,
                                               distance))
                aim[3] = self.aim_pitch(observation, pitch)[3]
                if distance > 2.5 and aim[4] == 12:
                    aim[0] = 1
                return aim
            if spick >= 1 and furnace == 0:
                action = self._furnace_table_step(observation, counts, slots, craftable)
                if action is not None:
                    return action
            if cobble >= need:
                if want == "furnace" and furnace >= 1 and not self._near_furnace(observation):
                    furnace_slot = slots.get("furnace")
                    if furnace_slot is not None and self.furnace_fail < 6:
                        return self._send_furnace_place(observation, furnace_slot)
                if want in craftable:
                    return craft_action(observation, want)
                # P1-02：缺木棍时先用合法配方补木板/棍（只做一个合法步）。
                if want == "stone_pickaxe" and sticks < 2:
                    action = self._material_step(observation, counts, craftable,
                                                 want_sticks=True)
                    if action is not None:
                        return action
                # P1-02/P1-03：需要台子时合法合成/放置并等待公开确认；
                # 历史 table_placed=True 不再被当作“台子可用”。
                action = self._table_step(observation, counts, slots, craftable)
                if action is not None:
                    return action
                # T9：石镐所需圆石已够、但首张工作台在地表且已被消耗时，
                # 先利用公开 table_pos 有界回台，不能落入 seek wood 死循环。
                if (want == "stone_pickaxe" and counts.get("crafting_table", 0) == 0
                        and getattr(self, "table_pos", None) is not None
                        and not self._near_table(observation)):
                    self.dep_fail = 0
                    return self._furnace_return_step(observation)
                # v5c 实跑缺口：石镐阶段携带台在地下连续 9 次放置失败后，
                # _table_step 返回 None，主循环落入 dependencies explore，
                # 从未尝试回台/向上脱困（日志 2776 次 abandoned）。这里显式接入
                # 有界回台/向上兜底；若已回到台旁则清零失败计数、重试合成。
                if counts.get("crafting_table", 0) >= 1 and self.table_fail >= 9:
                    if self._near_table(observation):
                        self.table_fail = 0
                        self.table_abandon_logged = False
                        self.furnace_return_steps = 0
                        self.dep_fail = 0
                        self.log("table abandon: near table again -> retry craft")
                    else:
                        self.dep_fail = 0
                        return self._furnace_return_step(observation)
                if self.table_placed and self._near_table(observation):
                    # 台子真实在旁但 recipe 未刷新：最多等 5 步；之后必须行动。
                    # 有备用台 -> 强制在公开姿势/位置放置（不再无限 noop/dig）；
                    # 没备用台 -> 继续采矿（craftable 仍是唯一配方权威）。
                    self.tbl_steps = getattr(self, "tbl_steps", 0) + 1
                    if self.tbl_steps > 5:
                        self.tbl_steps = 0
                        slot = slots.get("crafting_table")
                        if slot is not None and not self.table_pending:
                            self.table_placed = False
                            self.log("stone recipe missing near table -> force place carried table")
                            return self._send_place(observation, slot,
                                                    "crafting_table (force)")
                        self.log("stone recipe still missing; no carried table -> continue mining")
                        self.dep_fail = 0
                        return self.dig_down(observation)
                    if self.tbl_steps % 2 == 0:
                        return self.noop(observation)
                    return self.turn(observation, amount=1)
                # 没有可用台子也没有合法补料步骤 -> 有界找木头重建；超预算换路线。
                self.dep_fail = getattr(self, "dep_fail", 0) + 1
                if self.dep_fail <= 80:
                    action, _ = self.seek_and_break(observation, LOG_BLOCKS, "wood",
                                                    up_scan=True)
                    return action
                self.log("stone dependencies unavailable -> explore for wood")
                self.dep_fail = 0
                return self.walk_policy(observation)

            # 还没攒够圆石：先装备镐，然后向下挖
            if not equipped.get(pick_name) and slots.get(pick_name) is not None:
                return slot_action(observation, "equip", slots[pick_name])
            if (self.scored_full and not self.coal_seen
                    and _is_any((hit.get("block_name") or ""), COAL_BLOCKS)
                    and hit.get("block_distance") is not None and hit["block_distance"] <= REACH):
                return self.attack(observation)
            # 准星里已经有石头就正常挖，否则开竖井
            if _is_any((hit.get("block_name") or ""), STONE_BLOCKS) and \
               hit.get("block_distance") is not None and hit["block_distance"] <= REACH:
                action, _ = self.seek_and_break(observation, STONE_BLOCKS, "stone", explore=True)
                return action
            return self.dig_down(observation)

        # ===== 铁器阶段 =====
        raw_iron = counts.get("iron_ore", 0)
        ingots = counts.get("iron_ingot", 0)
        if self.last_raw_iron is not None and raw_iron > self.last_raw_iron:
            if raw_iron + ingots < 3:
                self.iron_vein_scan = IRON_VEIN_SCAN_STEPS
                self.log("iron vein found (total=%d) -> scan adjacent blocks" % (raw_iron + ingots))
        if raw_iron + ingots >= 3:
            self.iron_vein_scan = 0
        self.last_raw_iron = raw_iron
        # 做完熔炉后先补足木棍并把脚边刚用完的工作台回收带去深铁层（不改动木制/石器主干）。
        if (self.scored_full and (furnace >= 1 or self.furnace_placed)
                and raw_iron + ingots < 3 and not self.carry_reclaim_done_stone):
            if sticks < 10 and planks >= 2 and "stick" in craftable:
                return craft_action(observation, "stick")
            # A backup costs two sticks; still leave two for iron, one for
            # the torch, and one for contingency. Only craft at an existing bench.
            if spick == 1 and cobble >= 3 and sticks >= 6 and "stone_pickaxe" in craftable:
                return craft_action(observation, "stone_pickaxe")
            reclaim = self._reclaim_table_into_bag(observation, tables, "stone")
            if reclaim is not None:
                return reclaim
        # 深层挖铁防止石镐碎后用木镐/空手毁矿：严格限制 spick < 2 且保住铁镐所需木棍！
        need_spare_spick = (
            spick == 0
            or (spick < 2 and stone_durability is not None and stone_durability <= 18
                and (sticks >= 5 or planks >= 2))
        )
        if (self.scored_full and raw_iron + ingots < 3 and counts.get("iron_pickaxe", 0) == 0
                and need_spare_spick and cobble >= 3):
            # A replacement consumes two sticks. Keep two for the iron pickaxe.
            if sticks < 4 and "stick" in craftable:
                return craft_action(observation, "stick")
            if sticks < 4 and counts.get("log", 0) and "planks" in craftable:
                return craft_action(observation, "planks")
            if sticks >= 4 and "stone_pickaxe" in craftable:
                self.carry_reclaim_done_stone = False
                return craft_action(observation, "stone_pickaxe")
            if sticks >= 4 and (tables >= 1 or (spick == 0 and planks >= 4)):
                tbl = self._table_step(observation, counts, slots, craftable)
                if tbl is not None:
                    return tbl
        furnace_action = self._iron_furnace_step(
            observation, counts, slots, craftable)
        if furnace_action is not None:
            return furnace_action
        if raw_iron + ingots < 3:
            # Smelt any ore that is currently legal before mining more. If the
            # furnace/fuel is not ready, continue mining rather than issuing an
            # invalid repeated smelt request forever.
            if raw_iron and "iron_ingot" in craftable:
                guard = self._equip_safe_fuel_first(observation, counts, slots)
                if guard is not None:
                    return guard
                return craft_action(observation, "iron_ingot")
            best_pick = self._best_pick(counts)
            if (best_pick and not equipped.get(best_pick)
                    and slots.get(best_pick) is not None):
                return slot_action(observation, "equip", slots[best_pick])
            # 刚挖掉铁矿/煤矿后自动走向掉落点拾取；若脚高石头堵路走不进去，低头 pitch=30 挖穿再跨进捡矿！
            ore_total = raw_iron + counts.get("coal", 0)
            if self.ore_pickup_steps > 0:
                if ore_total > self.ore_pickup_base or self.ore_pickup_target is None:
                    self.ore_pickup_steps = 0
                    self.ore_pickup_target = None
                    self.ore_pickup_stall = 0
                else:
                    self.ore_pickup_steps -= 1
                    pos_now = self._p(observation)
                    desired, hdist = self._yaw_to_point(pos_now, self.ore_pickup_target)
                    if desired is None or hdist <= 0.75:
                        self.ore_pickup_steps = 0
                        self.ore_pickup_target = None
                        self.ore_pickup_stall = 0
                        return self.noop(observation)
                    yaw_now = float((observation.get("orientation") or {}).get("yaw", 0.0))
                    delta = (desired - yaw_now + 180.0) % 360.0 - 180.0
                    if abs(delta) > 12.0:
                        return self.turn(observation, amount=max(-12, min(12, int(round(delta / 15.0)))))
                    moved_ore = (self.ore_pickup_last_pos is not None
                                 and self._dist2(pos_now, self.ore_pickup_last_pos) > 0.04)
                    self.ore_pickup_last_pos = pos_now
                    self.ore_pickup_stall = 0 if moved_ore else self.ore_pickup_stall + 1
                    # 连续 2 步往前走没挪动 -> 脚前有石头挡路！低头 pitch=30 把堵路脚高块挖掉！
                    if self.ore_pickup_stall >= 2:
                        cur_p = float((observation.get("orientation") or {}).get("pitch", 0.0))
                        if abs(cur_p - 30.0) > 10.0:
                            return self.aim_pitch(observation, 30)
                        if (self._solid_mine_target(hit) and hit.get("block_distance") is not None
                                and float(hit["block_distance"]) <= 2.4
                                and hit.get("traced_block_y") is not None
                                and hit["traced_block_y"] >= math.floor(pos_now[1] + 0.05)):
                            return self.attack(observation)
                    return self.walk(observation, forward=1, jump=(self.ore_pickup_target[1] - pos_now[1] > 0.6))

            cur_hit_name = hit.get("block_name") or ""
            cur_hit_dist = hit.get("block_distance")
            cur_hit_key = self._block_key(hit)
            if self.ore_key is not None and cur_hit_key != self.ore_key and self.ore_hits >= 15:
                self.ore_pickup_target = self.ore_key
                self.ore_pickup_steps = 55
                self.ore_pickup_base = ore_total
                self.ore_pickup_last_pos = self._p(observation)
                self.ore_pickup_stall = 0
                self.ore_key = None
                self.ore_hits = 0
                return self.walk(observation, forward=1)

            if (self.scored_full and not self.coal_seen
                    and _is_any(cur_hit_name, COAL_BLOCKS)
                    and cur_hit_dist is not None and cur_hit_dist <= REACH):
                if cur_hit_key == self.ore_key:
                    self.ore_hits += 1
                else:
                    self.ore_key = cur_hit_key
                    self.ore_hits = 1
                return self.attack(observation)
            if _is_any(cur_hit_name, IRON_BLOCKS) and \
               cur_hit_dist is not None and cur_hit_dist <= REACH:
                self.gravel_hits = 0
                self.iron_tunnel_stall = 0
                if cur_hit_key == self.ore_key:
                    self.ore_hits += 1
                else:
                    self.ore_key = cur_hit_key
                    self.ore_hits = 1
                if raw_iron + ingots < 3:
                    self.iron_vein_scan = IRON_VEIN_SCAN_STEPS
                action, _ = self.seek_and_break(observation, IRON_BLOCKS, "iron_ore", explore=True)
                return action
            self.ore_key = None
            self.ore_hits = 0
            if self.iron_vein_scan > 0 and raw_iron + ingots < 3:
                index = IRON_VEIN_SCAN_STEPS - self.iron_vein_scan
                target_pitch = IRON_VEIN_PITCHES[index // IRON_VEIN_HEADINGS]
                aim = self.aim_pitch(observation, target_pitch)
                if aim[3] != 12:
                    return aim
                self.iron_vein_scan -= 1
                return self.turn(observation, amount=3)
            cur_y = math.floor(self._p(observation)[1] + 0.05)
            if self.scored_full and not self.furnace_placed and cur_y <= 44:
                if cur_y <= self.iron_search_level:
                    self.iron_level_search_steps += 1
                    if self.iron_level_search_steps > 750 and self.iron_search_level > 16:
                        self.iron_search_level = max(16, min(cur_y, self.iron_search_level) - 12)
                        self.iron_level_search_steps = 0
                        self.iron_stair = None
                        self.iron_tunnel_anchor = None
                        self.iron_tunnel_moves = self.iron_tunnel_steps = self.iron_tunnel_stall = 0
                        self.iron_tunnel_phase = "head"
                        self.log("iron search: switching to level %d" % self.iron_search_level)
                if cur_y > self.iron_search_level:
                    return self._iron_stair_step(observation)
            if (self.furnace_placed and self.furnace_pos is not None) or (self.scored_full and cur_y <= self.iron_search_level):
                # 真正笔直向外掘进的 2 格高鱼骨矿道：彻底消除每 104 步转 90 度原地绕小圈！
                hit_name = cur_hit_name.lower()
                if hit_name in ("furnace", "crafting_table") or _is_any(hit_name, LIQUID_BLOCKS + UNBREAKABLE_BLOCKS):
                    self.gravel_hits = 0
                    self.iron_tunnel_stall = 0
                    self.iron_tunnel_phase = "head"
                    self.iron_tunnel_steps = 0
                    return self.turn(observation, amount=6)
                if "gravel" in hit_name:
                    self.gravel_hits += 1
                    if self.gravel_hits > 40:
                        self.gravel_hits = 0
                        self.iron_tunnel_stall = 0
                        self.iron_tunnel_phase = "head"
                        self.iron_tunnel_steps = 0
                        self.log("iron search: gravel column -> switch heading")
                        return self.turn(observation, amount=6)
                else:
                    self.gravel_hits = 0
                pos_now = self._p(observation)
                if self.iron_tunnel_anchor is None or self._dist2(pos_now, self.iron_tunnel_anchor) >= 0.9:
                    self.iron_tunnel_anchor = pos_now
                    self.iron_tunnel_stall = 0
                    self.iron_tunnel_moves += 1
                    # 单条直道连续掘进满 28 格 -> 转 90 度开一条垂直新鱼骨支道
                    if self.iron_tunnel_moves >= 28:
                        self.iron_tunnel_moves = 0
                        self.iron_tunnel_phase = "head"
                        self.iron_tunnel_steps = 0
                        return self.turn(observation, amount=6)
                else:
                    self.iron_tunnel_stall += 1
                if self.iron_tunnel_stall >= 110:
                    self.iron_tunnel_stall = 0
                    self.iron_tunnel_anchor = pos_now
                    self.iron_tunnel_phase = "head"
                    self.iron_tunnel_steps = 0
                    return self.turn(observation, amount=6)

                cur_pitch = float((observation.get("orientation") or {}).get("pitch", 0.0))
                hit_y = hit.get("traced_block_y")
                self.iron_tunnel_steps += 1
                if self.iron_tunnel_phase == "head":
                    if (abs(cur_pitch - 30.0) <= 7.5 and self._solid_mine_target(hit)
                            and cur_hit_dist is not None and float(cur_hit_dist) <= 2.5
                            and hit_y is not None and hit_y == cur_y):
                        self.iron_tunnel_phase = "feet"
                        return self.attack(observation)
                    if abs(cur_pitch) > 7.5:
                        return self.aim_pitch(observation, 0)
                    if (self._solid_mine_target(hit) and cur_hit_dist is not None
                            and float(cur_hit_dist) <= 2.2 and hit_y is not None and hit_y >= cur_y + 1
                            and self.iron_tunnel_steps <= 65):
                        return self.attack(observation)
                    self.iron_tunnel_phase = "feet"
                    self.iron_tunnel_steps = 0
                    return self.aim_pitch(observation, 30)
                if self.iron_tunnel_phase == "feet":
                    if abs(cur_pitch - 30.0) > 7.5:
                        return self.aim_pitch(observation, 30)
                    if (self._solid_mine_target(hit) and cur_hit_dist is not None
                            and float(cur_hit_dist) <= 2.5 and hit_y is not None and hit_y == cur_y
                            and self.iron_tunnel_steps <= 65):
                        return self.attack(observation)
                    self.iron_tunnel_phase = "walk"
                    self.iron_tunnel_steps = 0
                    return self.aim_pitch(observation, 0)
                if self.iron_tunnel_phase == "walk":
                    if self.iron_tunnel_steps <= 10:
                        return self.walk(observation, forward=1)
                    if self.iron_tunnel_moves % 2 == 0:
                        self.iron_tunnel_phase = "scan_l"
                        self.iron_tunnel_steps = 0
                        return self.turn(observation, amount=-4)
                    self.iron_tunnel_phase = "head"
                    self.iron_tunnel_steps = 0
                    return self.aim_pitch(observation, 0)
                if self.iron_tunnel_phase == "scan_l":
                    self.iron_tunnel_phase = "scan_r"
                    return self.turn(observation, amount=8)
                if self.iron_tunnel_phase == "scan_r":
                    self.iron_tunnel_phase = "head"
                    self.iron_tunnel_steps = 0
                    return self.turn(observation, amount=-4)
                self.iron_tunnel_phase = "head"
                return self.aim_pitch(observation, 0)
            # Check the walls during the upper shaft descent.
            if self.scored_full and not self.furnace_placed:
                if self.iron_wall_scan_steps > 0:
                    self.iron_wall_scan_steps -= 1
                    if self.iron_wall_scan_steps == 4:
                        return self.aim_pitch(observation, 0)
                    return self.turn(observation, amount=6)
                if cur_y <= 58 and cur_y > 14 and (self.iron_wall_scan_y is None or cur_y <= self.iron_wall_scan_y - 3):
                    self.iron_wall_scan_y = cur_y
                    self.iron_wall_scan_steps = 5
                    return self.aim_pitch(observation, 0)
            return self.dig_down(observation)

        if ingots < 3:
            if "iron_ingot" in craftable:
                guard = self._equip_safe_fuel_first(observation, counts, slots)
                if guard is not None:
                    return guard
                return craft_action(observation, "iron_ingot")
            return self.noop(observation)

        if counts.get("iron_pickaxe", 0) < 1:
            if "iron_pickaxe" in craftable:
                return craft_action(observation, "iron_pickaxe")
            if counts.get("stick", 0) < 2:
                action = self._material_step(observation, counts, craftable,
                                             want_sticks=True)
                if action is not None:
                    return action
            action = self._table_step(observation, counts, slots, craftable)
            if action is not None:
                return action
            if self.scored_full and tables == 0 and self.table_pos is not None:
                return self._furnace_return_step(observation)
            return self.walk_policy(observation)

        self.log("IRON PICKAXE!")
        return self.noop(observation)
