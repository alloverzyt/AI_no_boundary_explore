"""Offline regressions for scored-mode side quests (coal/torch/placed_torch) and clean fixes."""
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "agent"))
import agent as policy
from minecraft_actions import CRAFT_ITEMS

IRON_AGE_GOALS = [
    "log", "planks", "stick", "crafting_table", "wooden_pickaxe",
    "cobblestone", "stone_pickaxe", "furnace", "iron_ore",
    "iron_ingot", "iron_pickaxe",
]


def row(item_id, quantity=1, slot=0, equipped=False):
    return {"slot": slot, "item_id": item_id, "quantity": quantity, "equipped": equipped}


def obs(inventory=(), craftable=(), block=None, distance=None, pitch=0.0,
        yaw=0.0, position=(0.5, 50.0, 0.5), last_action=None, traced=None):
    hit = {
        "block_name": block,
        "block_distance": distance,
        "traced_block_x": None,
        "traced_block_y": None,
        "traced_block_z": None,
    }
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


class ScoredOptimizationTests(unittest.TestCase):
    def setUp(self):
        self.visual = patch.object(policy, "vision", None)
        self.visual.start()
        self.addCleanup(self.visual.stop)
        self.agent = policy.Agent()
        self.agent.configure({"model": {}, "agent": {}})
        self.agent.reset(IRON_AGE_GOALS)

    def assertCraft(self, action, item):
        self.assertEqual(action[5:7], [4, CRAFT_ITEMS.index(item)])

    def test_side_quest_smelts_coal_crafts_torch_and_places_before_iron_pickaxe(self):
        # 1) 在熔炉旁且有普通 log 与燃料（planks 已在 slot 0 作燃料）-> 先烧 1 个木炭 (coal)
        inv1 = [row("planks", 2, 0, True), row("log", 1, 1),
                row("stone_pickaxe", 1, 2), row("stick", 2, 3), row("iron_ingot", 3, 4)]
        a1 = self.agent.act(obs(inv1, ["coal", "iron_pickaxe"], block="stone", distance=1.6, pitch=90))
        self.assertCraft(a1, "coal")

        inv2 = [row("stone_pickaxe", 1, 0, True), row("coal", 1, 1),
                row("stick", 2, 3), row("iron_ingot", 3, 4)]
        a2 = self.agent.act(obs(inv2, ["torch", "iron_pickaxe"], block="stone", distance=1.6, pitch=90))
        self.assertCraft(a2, "torch")

        inv3 = [row("stone_pickaxe", 1, 0, True), row("torch", 4, 1),
                row("stick", 2, 3), row("iron_ingot", 3, 4)]
        a3 = self.agent.act(obs(inv3, ["iron_pickaxe"], block="stone", distance=1.6, pitch=90))
        self.assertEqual((a3[5], a3[7]), (6, 1))
        self.assertTrue(self.agent.torch_pending)

        inv4 = [row("stone_pickaxe", 1, 0, True), row("torch", 3, 1),
                row("stick", 2, 3), row("iron_ingot", 3, 4)]
        confirmed = {"action": a3, "inventory_delta": {"torch": -1}}
        a4 = self.agent.act(obs(inv4, ["iron_pickaxe"], block="stone", distance=1.6,
                                pitch=90, last_action=confirmed))
        self.assertTrue(self.agent.torch_placed)
        self.assertCraft(a4, "iron_pickaxe")

    def test_furnace_alcove_skips_crafting_table_cell(self):
        self.agent.alcove_table_pos = (0, 50, 1)
        self.agent.table_pos = (0, 50, 1)
        inv = [row("stone_pickaxe", 1, 0, True), row("furnace", 1, 4), row("iron_ore", 1, 5)]
        frame = obs(inv, [], block="crafting_table", distance=1.4, pitch=60,
                    yaw=0.0, position=(0.5, 50.0, 0.5), traced=(0, 50, 1))
        action = self.agent.act(frame)
        self.assertNotEqual(action[5], 6)
        self.assertNotEqual(action[4], 12)

    def test_furnace_fail_limit_resets_instead_of_deadlocking_noop(self):
        self.agent.coal_seen = True
        self.agent.torch_placed = True
        self.agent.furnace_fail = 6
        inv = [row("stone_pickaxe", 1, 0, True), row("furnace", 1, 1), row("iron_ore", 1, 2)]
        frame = obs(inv, [], block="stone", distance=1.5, pitch=0.0,
                    position=(0.5, 36.0, 0.5), traced=(0, 37, 1))
        action = self.agent.act(frame)
        self.assertEqual(self.agent.furnace_fail, 0)
        self.assertNotEqual(action, frame["noop_action"])

    def test_furnace_readiness_preserves_last_log_for_charcoal(self):
        inv = [row("stone_pickaxe", 1, 0, True), row("planks", 3, 1), row("log", 1, 2)]
        frame = obs(inv, ["planks"], position=(0.0, 66.0, 0.0))
        counts, slots, _ = self.agent.inv(frame)
        action = self.agent._furnace_table_step(frame, counts, slots, ["planks"])
        self.assertNotEqual(action[5:7], [4, CRAFT_ITEMS.index("planks")])

    def test_iron_search_turns_away_from_placed_furnace(self):
        self.agent.furnace_placed = True
        self.agent.furnace_pos = (0, 50, 1)
        self.agent.coal_seen = True
        self.agent.torch_placed = True
        inv = [row("stone_pickaxe", 1, 0, True), row("iron_ingot", 2, 1)]
        frame = obs(inv, [], block="furnace", distance=1.4, pitch=0.0,
                    position=(0.5, 50.0, 0.5), traced=(0, 50, 1))
        action = self.agent.act(frame)
        self.assertEqual(action[4], 18)
        self.assertNotEqual(action[5], 3)

    def test_iron_search_breaks_out_of_gravel_column(self):
        self.agent.furnace_placed = True
        self.agent.furnace_pos = (1, 50, 0)
        self.agent.coal_seen = True
        self.agent.torch_placed = True
        inv = [row("stone_pickaxe", 1, 0, True), row("iron_ingot", 2, 1)]
        frame = obs(inv, [], block="gravel", distance=1.5, pitch=0.0,
                    position=(0.5, 50.0, 0.5), traced=(0, 51, 1))
        turns = [self.agent.act(frame) for _ in range(45)]
        self.assertTrue(any(a[4] == 18 for a in turns))

    def test_two_block_deep_pit_triggers_pillar_climb_to_table(self):
        self.agent.table_pos = (0, 64, 0)
        inv = [row("stone_pickaxe", 1, 0, True), row("cobblestone", 8, 1), row("dirt", 5, 2)]
        frame = obs(inv, [], block="dirt", distance=1.6, pitch=90.0,
                    position=(0.5, 62.0, 0.5), traced=(0, 61, 0))
        action = self.agent.act(frame)
        self.assertEqual(action[2], 1)
        self.assertIsNotNone(self.agent.pillar)

    def test_ore_pickup_clears_blocking_feet_stone_when_stalled(self):
        self.agent.coal_seen = True
        self.agent.torch_placed = True
        self.agent.carry_reclaim_done_stone = True
        inv = [row("stone_pickaxe", 1, 0, True), row("furnace", 1, 1)]
        # 挖碎眼高铁矿 (5, 15, 266)
        ore_frame = obs(inv, [], block="iron_ore", distance=1.3, pitch=0.0, yaw=-90.0,
                        position=(3.7, 14.0, 266.5), traced=(5, 15, 266))
        for _ in range(20):
            self.assertEqual(self.agent.act(ore_frame)[5], 3)
        # 矿块碎后准星指向远处石头，进入 pickup
        broken = obs(inv, [], block="stone", distance=2.3, pitch=0.0, yaw=-90.0,
                     position=(3.7, 14.0, 266.5), traced=(6, 15, 266))
        self.assertEqual(self.agent.act(broken)[0], 1)
        # 前进被脚高石头 (4, 14, 266) 阻挡，原地未位移 2 步后应低头 aim_pitch(30) 再攻击清障
        self.agent.act(broken)
        aim_down = self.agent.act(broken)
        self.assertGreater(aim_down[3], 12)
        feet_stone = obs(inv, [], block="stone", distance=1.2, pitch=30.0, yaw=-90.0,
                         position=(3.7, 14.0, 266.5), traced=(4, 14, 266))
        self.assertEqual(self.agent.act(feet_stone)[5], 3)

    def test_wooden_pickaxe_stage_reclaims_table_before_searching_for_more_logs(self):
        inv = [row("wooden_pickaxe", 1, 0, True), row("planks", 1, 1), row("stick", 6, 2)]
        frame = obs(inv, block="crafting_table", distance=1.2, pitch=45,
                    position=(0.5, 68.0, 0.5), traced=(0, 68, 1))
        self.assertEqual(self.agent.act(frame)[5], 3)
        self.assertEqual(self.agent.charcoal_log_steps, 0)
        carried = obs(inv + [row("crafting_table", 1, 3)], position=(0.5, 68.0, 0.5))
        self.agent.act(carried)
        self.assertTrue(self.agent.carry_reclaim_done_wood)
        self.assertIsNone(self.agent.table_pos)

    def test_furnace_readiness_reclaims_nearby_table_instead_of_wandering(self):
        self.agent.table_pos = (0, 68, 1)
        inv = [row("stone_pickaxe", 1, 0, True), row("planks", 1, 1), row("stick", 4, 2)]
        frame = obs(inv, [], block="crafting_table", distance=1.4, pitch=20.0,
                    position=(0.5, 68.0, 0.5), traced=(0, 68, 1))
        action = self.agent.act(frame)
        # 应直接攻击回收脚边工作台进包，绝不丢台跑去找树
        self.assertEqual(action[5], 3)

    def test_smelt_equips_log2_to_slot_zero_to_protect_sticks(self):
        self.agent.coal_seen = True
        self.agent.torch_placed = True
        self.agent.carry_reclaim_done_stone = True
        self.agent.furnace_placed = True
        # stick 在 slot 1（靠前），log2 在 slot 5（靠后）-> 必须先 1 步 equip slot 5 到 slot 0
        inv = [row("stone_pickaxe", 1, 0, True), row("stick", 3, 1),
               row("iron_ore", 3, 2), row("log2", 6, 5)]
        a1 = self.agent.act(obs(inv, ["iron_ingot"], block="stone", distance=1.6,
                                pitch=0.0, position=(0.5, 36.0, 0.5), traced=(0, 37, 1)))
        self.assertEqual((a1[5], a1[7]), (5, 5))
        # log2 换到 slot 0 后，立刻发出 smelt iron_ingot
        inv2 = [row("log2", 6, 0, True), row("stick", 3, 1),
                row("iron_ore", 3, 2), row("stone_pickaxe", 1, 5)]
        a2 = self.agent.act(obs(inv2, ["iron_ingot"], block="stone", distance=1.6,
                                pitch=0.0, position=(0.5, 36.0, 0.5), traced=(0, 37, 1)))
        self.assertCraft(a2, "iron_ingot")
        # crafting_table 在 slot 1、log2 在 slot 4 时也必须先换 log2 到 slot 0 保护工作台
        inv3 = [row("stone_pickaxe", 1, 0, True), row("crafting_table", 1, 1),
                row("iron_ore", 3, 2), row("log2", 4, 4)]
        a3 = self.agent.act(obs(inv3, ["iron_ingot"], block="stone", distance=1.6,
                                pitch=0.0, position=(0.5, 36.0, 0.5), traced=(0, 37, 1)))
        self.assertEqual((a3[5], a3[7]), (5, 4))

    def test_global_drowning_guard_swims_up_in_water(self):
        frame = obs([], [], block="water", distance=1.5, pitch=0.0,
                    position=(16.5, 62.5, 259.5))
        action = self.agent.act(frame)
        self.assertEqual(action[0], 1)
        self.assertEqual(action[2], 1)

    def test_reset_clears_scored_side_quest_state(self):
        self.agent.coal_seen = True
        self.agent.torch_seen = True
        self.agent.torch_placed = True
        self.agent.torch_pending = True
        self.agent.torch_fail = 4
        self.agent.charcoal_log_steps = 50
        self.agent.gravel_hits = 25
        self.agent.reset(IRON_AGE_GOALS)
        self.assertFalse(self.agent.coal_seen)
        self.assertFalse(self.agent.torch_seen)
        self.assertFalse(self.agent.torch_placed)
        self.assertFalse(self.agent.torch_pending)
        self.assertEqual(self.agent.torch_fail, 0)
        self.assertEqual(self.agent.charcoal_log_steps, 0)
        self.assertEqual(self.agent.gravel_hits, 0)


if __name__ == "__main__":
    unittest.main()
