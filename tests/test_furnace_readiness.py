"""Furnace readiness gate regressions (v5c, from v5b public trajectory).

v5b (seed43) after stone_pickaxe at step 2493: tables=0, planks=3, log=0,
position y=69 while table was at (-222,69,-40); after digging to y=46 with
cobble>=8 the agent had no crafting table and no wood underground, and repeated
`stone dependencies unavailable -> explore for wood` 37 times, never crafting
the furnace. These fixtures pin the public observation contract only
(inventory / craftable / position / table_pos tracked from crosshair hits).
"""
import io
import sys
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "agent"))
import agent as policy
from minecraft_actions import CRAFT_ITEMS

DEEP_CRAFTABLE = ["stick", "stone_button", "stone_pressure_plate", "stonebrick",
                  "wooden_button", "wooden_pressure_plate"]


def row(item_id, quantity=1, slot=0, equipped=False):
    return {"slot": slot, "item_id": item_id, "quantity": quantity, "equipped": equipped}


def obs(inventory=(), craftable=(), block=None, distance=None, pitch=-15.0,
        position=(0.0, 64.0, 0.0), yaw=0.0, last_action=None, traced=None):
    hit = {"block_name": block, "block_distance": distance,
           "traced_block_x": None, "traced_block_y": None,
           "traced_block_z": None}
    if traced is not None:
        hit["traced_block_x"], hit["traced_block_y"], hit["traced_block_z"] = traced
    return {
        "noop_action": [0, 0, 0, 12, 12, 0, 0, 0],
        "inventory": list(inventory),
        "craftable": list(craftable),
        "position": list(position),
        "orientation": {"pitch": pitch, "yaw": yaw},
        "health": 20.0,
        "crosshair_hit": hit,
        "last_action": last_action,
    }


def stone_pick(**extra):
    return row("stone_pickaxe", 1, 0, True), extra


class FurnaceReadinessTests(unittest.TestCase):
    def setUp(self):
        self.visual = patch.object(policy, "vision", None)
        self.visual.start()
        self.addCleanup(self.visual.stop)
        self.agent = policy.Agent()
        self.agent.configure({"model": {}, "agent": {}})
        self.agent.reset([])
        self.agent.spare_table = True

    def test_scored_reclaims_known_nearby_table_before_crafting_replacement(self):
        self.agent.reset(["wooden_pickaxe", "cobblestone", "stone_pickaxe", "furnace", "iron_pickaxe"])
        self.agent.scored_full = True
        self.agent.table_pos = (0, 64, 1)
        inventory = [row("stone_pickaxe", 1, 0, True), row("planks", 4, 2)]
        frame = obs(inventory=inventory, craftable=["crafting_table"],
                    position=(0.5, 64.0, 0.5), block="crafting_table",
                    distance=1.5, traced=(0, 64, 1))
        action = self.agent.act(frame)
        self.assertEqual(action[5], 3)
        self.assertNotEqual(action[5:7], [4, CRAFT_ITEMS.index("crafting_table")])
        self.assertEqual(self.agent.carry_reclaim_stage, "furnace")

    def test_tutorial_still_crafts_replacement_table_with_four_planks(self):
        self.agent.reset([])
        inventory = [row("stone_pickaxe", 1, 0, True), row("planks", 4, 2)]
        frame = obs(inventory=inventory, craftable=["crafting_table"],
                    position=(0.5, 64.0, 0.5))
        action = self.agent.act(frame)
        self.assertEqual(action[5:7], [4, CRAFT_ITEMS.index("crafting_table")])

    def test_pillar_waits_for_height_then_confirms_landing(self):
        def frame(y, dirt):
            inventory = [row("wooden_pickaxe", 1, 0, True)]
            if dirt:
                inventory.append(row("dirt", dirt, 4))
            return obs(inventory=inventory, position=(0.5, y, 0.5), pitch=90,
                       traced=(0, 64 if dirt else 65, 0), block="dirt", distance=2)

        jump = self.agent._climb_out(frame(65, 1))
        self.assertEqual((jump[2], jump[5]), (1, 0))
        self.assertEqual(self.agent.act(frame(65.75, 1))[5], 0)
        place = self.agent.act(frame(66.001, 1))
        self.assertEqual((place[2], place[3], place[5], place[7]), (0, 12, 6, 4))
        self.assertEqual(self.agent.act(frame(66.252, 0))[5], 0)
        self.assertIsNotNone(self.agent.pillar)
        self.agent.act(frame(66.0, 0))
        self.assertIsNone(self.agent.pillar)
        self.assertEqual(self.agent.pillar_failures, 0)

    def test_alcove_clears_wall_and_places_on_adjacent_floor(self):
        inventory = [row("stone_pickaxe", 1, 0, True), row("crafting_table", 1, 4)]
        wall = obs(inventory=inventory, position=(0.5, 64, 0.5), pitch=45,
                   block="stone", distance=1, traced=(0, 64, 1))
        for _ in range(35):
            self.assertEqual(self.agent._table_alcove_step(wall, 4)[5], 3)
        exposed = obs(inventory=inventory, position=(0.5, 64, 0.5), pitch=60,
                      block="stone", distance=2, traced=(0, 63, 1))
        place = self.agent._table_alcove_step(exposed, 4)
        self.assertEqual((place[5], place[7]), (6, 4))
        self.assertTrue(self.agent.table_pending)
        feedback = {"action": place, "inventory_delta": {"crafting_table": -1}}
        mined = [inventory[0], row("cobblestone", 8, 2)]
        looking_down = obs(inventory=mined, position=(0.5, 64, 0.5), pitch=90,
                           block="stone", distance=1.6, traced=(0, 63, 0),
                           last_action=feedback)
        aim = self.agent.act(looking_down)
        self.assertEqual(self.agent.alcove_table_pos, (0, 64, 1))
        self.assertLess(aim[3], 12)
        ready = dict(looking_down, craftable=["furnace"], last_action=None)
        self.assertEqual(self.agent.act(ready)[5:7], [4, CRAFT_ITEMS.index("furnace")])

    def test_alcove_missed_ray_changes_pitch_and_heading_without_waiting(self):
        self.agent.reset(["wooden_pickaxe", "cobblestone", "stone_pickaxe", "furnace"])
        inventory = [row("stone_pickaxe", 1, 0, True), row("crafting_table", 1, 4)]
        frame = obs(inventory=inventory, position=(0.5, 64, 0.5), pitch=60,
                    block="stone", distance=1, traced=(0, 65, 1))
        for _ in range(8):
            self.assertNotEqual(self.agent._table_alcove_step(frame, 4), frame["noop_action"])
        self.assertNotEqual(self.agent._table_alcove_step(frame, 4)[4], 12)

    def test_partial_iron_batch_can_prepare_underground_furnace(self):
        self.agent.table_pos = (0, 70, 0)
        inventory = [row("stone_pickaxe", 1, 0, True), row("furnace", 1, 4),
                     row("iron_ore", 2, 5), row("iron_ingot", 1, 6)]
        wall = obs(inventory=inventory, position=(0.5, 64, 0.5), pitch=45,
                   block="stone", distance=1, traced=(0, 64, 1))
        self.assertEqual(self.agent.act(wall)[5], 3)
        floor = obs(inventory=inventory, position=(0.5, 64, 0.5), pitch=60,
                    block="stone", distance=2, traced=(0, 63, 1))
        self.assertEqual(self.agent.act(floor)[5:8], [6, 0, 4])
        self.assertTrue(self.agent.furnace_pending)
        self.assertFalse(self.agent.table_pending)

    def test_iron_search_near_furnace_leaves_floor_intact(self):
        self.agent.furnace_placed = True
        self.agent.furnace_pos = (1, 64, 0)
        self.agent.iron_search_steps = 48
        inventory = [row("stone_pickaxe", 1, 0, True), row("iron_ingot", 2, 4)]
        floor = obs(inventory=inventory, position=(0.5, 64, 0.5), pitch=30,
                    block="stone", distance=2, traced=(0, 63, 1))
        self.assertNotEqual(self.agent.act(floor)[5], 3)
        floor["crosshair_hit"]["traced_block_y"] = 64
        self.assertEqual(self.agent.act(floor)[5], 3)

    def test_furnace_wood_search_budget_does_not_restart(self):
        inventory = [row("stone_pickaxe", 1, 0, True)]
        frame = obs(inventory=inventory, position=(0.5, 64, 0.5))
        counts, slots, _ = self.agent.inv(frame)
        self.agent.furnace_prep_steps = policy.FURNACE_PREP_LIMIT - 1
        self.assertIsNotNone(self.agent._furnace_table_step(frame, counts, slots, []))
        for _ in range(3):
            self.assertIsNone(self.agent._furnace_table_step(frame, counts, slots, []))
        self.assertEqual(self.agent.furnace_prep_steps, policy.FURNACE_PREP_LIMIT)

    # T1: 石镐瞬间，planks=3 + log=1，craftable 有 planks -> 先补板（再做台），
    # 不得直接 dig_down（旧输出会是 pitch=90 的 aim/dig）。
    def test_t1_stone_pick_crafts_planks_before_descending(self):
        inventory = [row("stone_pickaxe", 1, 0, True), row("wooden_pickaxe", 1, 1),
                     row("planks", 3, 2), row("log", 1, 3), row("stick", 2, 4)]
        action = self.agent.act(obs(inventory=inventory, craftable=["planks"],
                                    position=(-220.6, 69.0, -40.0)))
        self.assertEqual(action[5:7], [4, CRAFT_ITEMS.index("planks")])

    # T2: v5b 2493/2494 真实快照——石镐完成瞬间台子就在旁边（准星命中
    # crafting_table d=1.76、table_pos=(-222,69,-40)），但背包 tables=0、
    # planks=3、log=0。近台不得成为“可以下井”的充分条件：必须先在地表
    # 有界找木补一张便携台，否则会重演离台 23.5 格后的 37 次无效循环。
    def test_t2_stone_pick_searches_wood_bounded_at_surface(self):
        inventory = [row("stone_pickaxe", 1, 0, True), row("wooden_pickaxe", 1, 1),
                     row("planks", 3, 2), row("stick", 2, 4)]
        action = self.agent.act(obs(inventory=inventory, craftable=[],
                                    position=(-220.6, 69.0, -40.0),
                                    block="crafting_table", distance=1.76,
                                    traced=(-222, 69, -40)))
        self.assertNotEqual(action[3], 18,
                            "must not start dig_down (pitch 90) before table prep")
        self.assertGreaterEqual(getattr(self.agent, "furnace_prep_steps", 0), 1)

    # T3: 有 4 木板且可做台 -> 先做便携台携带。
    def test_t3_stone_pick_crafts_portable_table(self):
        inventory = [row("stone_pickaxe", 1, 0, True), row("wooden_pickaxe", 1, 1),
                     row("planks", 4, 2), row("stick", 2, 4)]
        action = self.agent.act(obs(inventory=inventory,
                                    craftable=["crafting_table"],
                                    position=(-220.6, 69.0, -40.0)))
        self.assertEqual(action[5:7], [4, CRAFT_ITEMS.index("crafting_table")])

    # T4: v5b step 2936 精确深井快照：无台无料、cobble=8，必须有界回台/向上，
    # 不得 37 次 stone dependencies unavailable。
    def test_t4_deep_without_table_returns_bounded(self):
        inventory = [row("stone_pickaxe", 1, 0, True), row("wooden_pickaxe", 1, 1),
                     row("planks", 3, 2), row("stick", 2, 4),
                     row("cobblestone", 8, 5)]
        self.agent.table_placed = True
        self.agent.table_pos = (-222, 69, -40)
        base = obs(inventory=inventory, craftable=DEEP_CRAFTABLE,
                   position=(-220.7, 46.0, -39.3))
        actions = [self.agent.act(base) for _ in range(40)]
        self.assertGreater(getattr(self.agent, "furnace_return_steps", 0), 0,
                           "deep no-table state must enter bounded return path")
        self.assertTrue(
            any(a[4] != 12 or a[2] == 1 or a[3] != 12 for a in actions),
            "bounded return must turn/jump/climb, got %r" % (actions[:10],))
        buf = io.StringIO()
        with redirect_stdout(buf):
            for _ in range(200):
                self.agent.act(base)
        self.assertLessEqual(buf.getvalue().count("stone dependencies unavailable"), 1,
                             "must not repeat infinite explore-for-wood loop")

    # T5 (guard): 携带台 + cobble=8 -> 先放置台（旧路径），不得空等。
    def test_t5_carried_table_is_placed_for_furnace(self):
        inventory = [row("stone_pickaxe", 1, 0, True), row("wooden_pickaxe", 1, 1),
                     row("planks", 3, 2), row("stick", 2, 4),
                     row("cobblestone", 8, 5), row("crafting_table", 1, 6)]
        action = self.agent.act(obs(inventory=inventory, craftable=[],
                                    position=(-220.7, 46.0, -39.3)))
        self.assertEqual(action[5], 6)

    # T6 (guard): 已在台旁且 furnace 可做 -> 直接合成熔炉。
    def test_t6_near_table_crafts_furnace(self):
        inventory = [row("stone_pickaxe", 1, 0, True), row("wooden_pickaxe", 1, 1),
                     row("planks", 3, 2), row("stick", 2, 4),
                     row("cobblestone", 8, 5)]
        self.agent.table_placed = True
        self.agent.table_pos = (1, 64, 0)
        action = self.agent.act(obs(inventory=inventory, craftable=["furnace"],
                                    position=(0.0, 64.0, 0.0)))
        self.assertEqual(action[5:7], [4, CRAFT_ITEMS.index("furnace")])

    # T7: reset 清理新状态。
    def test_t7_reset_clears_furnace_gate_state(self):
        self.agent.furnace_prep_steps = 5
        self.agent.furnace_return_steps = 7
        self.agent.furnace_return_last = (1.0, 2.0, 3.0)
        self.agent.reset([])
        self.assertEqual(self.agent.furnace_prep_steps, 0)
        self.assertEqual(self.agent.furnace_return_steps, 0)
        self.assertIsNone(self.agent.furnace_return_last)

    # T8: v5c 精确快照——石镐未做、携带台 slot4 在地下连续 9 次放置失败，
    # 旧代码 table_fail>=9 后每步 "abandoned" + dependencies explore，永不回台。
    def test_t8_abandoned_table_returns_instead_of_seek_wood(self):
        inventory = [row("wooden_pickaxe", 1, 0, True), row("stick", 2, 1),
                     row("planks", 3, 2), row("cobblestone", 3, 3),
                     row("crafting_table", 1, 4), row("dirt", 2, 5),
                     row("apple", 1, 6), row("sapling", 2, 7)]
        self.agent.table_fail = 9
        self.agent.table_placed = True
        self.agent.table_pos = (-216, 72, -54)   # v5c 报告确认的地表台坐标
        base = obs(inventory=inventory, craftable=[],
                   position=(-215.5, 67.0, -52.4), pitch=60.0)
        actions = [self.agent.act(base) for _ in range(30)]
        self.assertGreater(getattr(self.agent, "furnace_return_steps", 0), 0,
                           "abandoned table must enter bounded return path")
        self.assertTrue(
            any(a[4] != 12 or a[2] == 1 or a[3] != 12 for a in actions),
            "return path must turn/jump/climb, got %r" % (actions[:10],))
        buf = io.StringIO()
        with redirect_stdout(buf):
            for _ in range(200):
                self.agent.act(base)
        out = buf.getvalue()
        self.assertLessEqual(out.count("table placement abandoned"), 2,
                             "abandoned log must be one-shot, got many")
        self.assertLessEqual(out.count("stone dependencies unavailable"), 1,
                             "must not fall back into infinite explore-for-wood")


if __name__ == "__main__":
    unittest.main()
