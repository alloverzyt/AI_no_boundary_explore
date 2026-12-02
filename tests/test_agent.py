"""Offline regression checks using only the public observation/action contract."""
import os
import sys
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "agent"))
import agent as policy
from minecraft_actions import CRAFT_ITEMS


def observation(items=(), craftable=(), block=None, distance=None, inventory=None):
    return {
        "noop_action": [0, 0, 0, 12, 12, 0, 0, 0],
        "inventory": (list(inventory) if inventory is not None else
                      [dict(item_id=name, quantity=count, slot=i, equipped=False)
                       for i, (name, count) in enumerate(items)]),
        "craftable": list(craftable),
        "position": [0, 64, 0],
        "orientation": {"pitch": 0},
        "crosshair_hit": {"block_name": block, "block_distance": distance},
    }


def row(item_id, quantity=1, slot=0, equipped=False):
    """One public-contract inventory row (same shape the environment sends)."""
    return {"item_id": item_id, "quantity": quantity, "slot": slot, "equipped": equipped}



class AgentTests(unittest.TestCase):
    def setUp(self):
        self.visual = patch.object(policy, "vision", None)
        self.visual.start()
        self.addCleanup(self.visual.stop)
        self.agent = policy.Agent()
        self.agent.configure({"model": {}, "agent": {}})
        self.agent.reset([])

    def assertCraft(self, action, item):
        self.assertEqual(action[5:7], [4, CRAFT_ITEMS.index(item)])

    def test_crafts_planks_without_visual_cooldown(self):
        self.assertCraft(self.agent.act(observation([("log", 1)], ["planks"])), "planks")

    def test_unusable_logs_trigger_relocation_until_planks_become_available(self):
        logs = [("log2", 8)]
        self.assertEqual(self.agent.act(observation(logs))[4], 18)
        self.assertGreater(self.agent.wood_relocate_steps, 0)
        self.assertCraft(self.agent.act(observation(logs, ["planks"])), "planks")
        self.assertEqual(self.agent.wood_relocate_steps, 0)

    def test_completed_goal_waits_even_with_tree_in_reach(self):
        self.agent.reset(["log"])
        obs = observation([("log", 1)], block="wood", distance=2)
        self.assertEqual(self.agent.act(obs), obs["noop_action"])

    def test_crafting_preempts_tree_and_active_recovery(self):
        self.agent.nav_state = "digging"
        self.assertCraft(self.agent.act(observation(
            [("planks", 3), ("stick", 2)], ["wooden_pickaxe"], "wood", 2)),
            "wooden_pickaxe")

    def test_places_table_before_gathering(self):
        action = self.agent.act(observation([("crafting_table", 1)], block="dirt", distance=2))
        self.assertEqual((action[5], action[7]), (6, 0))

    def test_wood_table_avoids_raised_support(self):
        self.agent.reset(["wooden_pickaxe", "cobblestone", "stone_pickaxe", "furnace"])
        frame = observation([("crafting_table", 1)], block="dirt", distance=0.72)
        frame["orientation"]["pitch"] = 60
        frame["crosshair_hit"].update(traced_block_x=0, traced_block_y=64, traced_block_z=1)
        action = self.agent.act(frame)
        self.assertEqual((action[4], action[5]), (15, 0))
        frame["crosshair_hit"]["traced_block_y"] = 63
        self.assertEqual(self.agent.act(frame)[5], 6)

    def test_unusable_wood_table_is_broken_and_recovered(self):
        self.agent.table_placed = True
        self.agent.tbl_wait = 12
        supplies = [("planks", 6), ("stick", 4)]
        frame = observation(supplies, ["crafting_table"], "crafting_table", 0.6)
        frame["crosshair_hit"].update(traced_block_x=0, traced_block_y=65, traced_block_z=1)
        for _ in range(65):
            self.assertEqual(self.agent.act(frame)[5], 3)
        clear = observation(supplies)
        clear["orientation"]["yaw"] = -15
        self.assertEqual(self.agent.act(clear)[0], 1)
        recovered = observation(supplies + [("crafting_table", 1)])
        self.assertEqual(self.agent.act(recovered)[5], 0)
        self.assertFalse(self.agent.table_placed)
        self.assertIsNone(self.agent.table_reclaim_target)

    def test_wooden_pickaxe_interrupts_table_recovery_when_available(self):
        self.agent.table_reclaim_target = (0, 65, 1)
        self.agent.relocate = 6
        frame = observation([("planks", 6), ("stick", 4)], ["wooden_pickaxe"])
        self.assertCraft(self.agent.act(frame), "wooden_pickaxe")

    def test_equips_pickaxe_before_navigation(self):
        self.agent.spare_table = True
        action = self.agent.act(observation([("wooden_pickaxe", 1)]))
        self.assertEqual((action[5], action[7]), (5, 0))

    def test_stone_recipe_is_reachable(self):
        self.agent.spare_table = True
        self.assertCraft(self.agent.act(observation(
            [("wooden_pickaxe", 1), ("cobblestone", 3)], ["stone_pickaxe"])),
            "stone_pickaxe")

    def test_spare_table_can_be_placed_after_leaving_first_table(self):
        self.agent.spare_table = True
        self.agent.table_placed = True
        self.agent.table_pos = (20, 64, 0)
        obs = observation([("wooden_pickaxe", 1), ("crafting_table", 1),
                           ("cobblestone", 3)], block="dirt", distance=2)
        action = self.agent.act(obs)
        self.assertEqual((action[5], action[7]), (6, 1))

    def test_iron_phase_mines_until_three_total_iron(self):
        self.agent.spare_table = True
        obs = observation([("wooden_pickaxe", 1), ("stone_pickaxe", 1),
                           ("furnace", 1), ("iron_ore", 1)], [],
                          block="iron_ore", distance=2)
        obs["inventory"][1]["equipped"] = True
        action = self.agent.act(obs)
        self.assertEqual(action[5], 3)

    def test_iron_phase_only_smelt_when_legal(self):
        obs = observation([("wooden_pickaxe", 1), ("stone_pickaxe", 1),
                           ("furnace", 1), ("iron_ore", 1)], ["iron_ingot"])
        action = self.agent.act(obs)
        self.assertCraft(action, "iron_ingot")

    def test_reset_clears_episode_scoped_state(self):
        self.agent.table_placed = True
        self.agent.relocate = 12
        self.agent.spare_table = True
        self.agent.spare_deadline = 900
        self.agent.nav_state = "digging"
        self.agent.arb_cd = 3
        self.agent.walk_anchor = (10, 64, 10)
        self.agent.lock_key = (1, 2, 3)
        self.agent.reset(["iron_pickaxe"])
        self.assertFalse(self.agent.table_placed)
        self.assertFalse(self.agent.spare_table)
        self.assertIsNone(self.agent.spare_deadline)
        self.assertEqual(self.agent.relocate, 0)
        self.assertEqual(self.agent.nav_state, "moving")
        self.assertEqual(self.agent.arb_cd, 0)
        self.assertIsNone(self.agent.walk_anchor)
        self.assertIsNone(self.agent.lock_key)

    def test_gathering_keeps_continuous_attack(self):
        obs = observation(block="wood", distance=2)
        for _ in range(5):
            self.assertEqual(self.agent.act(obs)[5], 3)

    def test_wood_phase_does_not_dig_ground_as_an_exploration_obstacle(self):
        action = self.agent.act(observation(block="grass_block", distance=1))
        self.assertNotEqual(action[5], 3)

    def test_gathering_can_reach_planner(self):
        self.agent.planner = Mock()
        self.agent.planner.decide.return_value = {"goal": "find_tree", "turn": "left", "verb": "walk"}
        action = self.agent.act(observation())
        self.agent.planner.decide.assert_called_once()
        self.assertEqual(action[4], 11)

    def test_navigation_recovery_runs_jump_dig_and_detour_phases(self):
        obs = observation(block="dirt", distance=2)
        for _ in range(12):
            self.agent.nav_step(obs)
        self.assertEqual(self.agent.nav_state, "jumping")
        for _ in range(8):
            self.assertEqual(self.agent.nav_step(obs)[2], 1)
        self.assertEqual(self.agent.nav_step(obs)[3], 10)  # aim up before digging
        obs["orientation"]["pitch"] = -30
        for _ in range(40):
            self.assertEqual(self.agent.nav_step(obs)[5], 3)
        self.assertEqual(self.agent.nav_step(obs)[4], 18)
        for _ in range(10):
            action = self.agent.nav_step(obs)
            self.assertEqual(action[0], 1)
            self.assertEqual(action[5], 0)
        for _ in range(3):
            self.assertEqual(self.agent.nav_step(obs)[4], 8)
        self.agent.nav_step(obs)
        self.assertEqual(self.agent.nav_state, "moving")

    def test_failed_scan_allows_movement_before_rescanning(self):
        obs = observation()
        for _ in range(9):
            self.agent.nav_step(obs)
        for _ in range(12):
            self.assertEqual(self.agent.nav_step(obs)[4], 14)
        self.assertEqual(self.agent.nav_step(obs)[0], 1)
        self.assertEqual(self.agent.nav_step(obs)[0], 1)
        self.assertLess(self.agent.no_sight, 10)

    def test_navigation_tick_does_not_reenter_itself(self):
        obs = observation(block="dirt", distance=2)
        self.agent._walk_hist = [(0, 0)] * 11
        self.agent.nav_step(obs)
        self.assertEqual(self.agent.nav_count, 1)

    # ---------------------------------------------------- 重复槽位装备状态聚合
    def test_inv_duplicate_equipped_row_first_keeps_equipped(self):
        counts, slots, equipped = policy.Agent.inv(observation(inventory=[
            row("wooden_pickaxe", 1, 2, True),
            row("wooden_pickaxe", 2, 5, False),
        ]))
        self.assertEqual(counts["wooden_pickaxe"], 3)
        self.assertTrue(equipped["wooden_pickaxe"])
        self.assertEqual(slots["wooden_pickaxe"], 2)

    def test_inv_duplicate_equipped_row_last_uses_equipped_slot(self):
        counts, slots, equipped = policy.Agent.inv(observation(inventory=[
            row("wooden_pickaxe", 1, 5, False),
            row("wooden_pickaxe", 2, 2, True),
        ]))
        self.assertEqual(counts["wooden_pickaxe"], 3)
        self.assertTrue(equipped["wooden_pickaxe"])
        self.assertEqual(slots["wooden_pickaxe"], 2)

    def test_inv_duplicate_unequipped_keeps_first_available_slot(self):
        counts, slots, equipped = policy.Agent.inv(observation(inventory=[
            row("stone_pickaxe", 1, 3, False),
            row("stone_pickaxe", 2, 6, False),
        ]))
        self.assertEqual(counts["stone_pickaxe"], 3)
        self.assertFalse(equipped["stone_pickaxe"])
        self.assertEqual(slots["stone_pickaxe"], 3)

    def test_inv_duplicate_state_is_isolated_per_item(self):
        counts, slots, equipped = policy.Agent.inv(observation(inventory=[
            row("wooden_pickaxe", 1, 4, False),
            row("stone_pickaxe", 1, 7, True),
            row("cobblestone", 2, 9, False),
        ]))
        self.assertFalse(equipped["wooden_pickaxe"])
        self.assertTrue(equipped["stone_pickaxe"])
        self.assertFalse(equipped["cobblestone"])
        self.assertEqual(slots, {"wooden_pickaxe": 4, "stone_pickaxe": 7, "cobblestone": 9})
        self.assertEqual(counts["cobblestone"], 2)

    def test_act_attacks_instead_of_reequipping_with_duplicate_unequipped_row(self):
        # 已装备行在前、未装备同类行在后：旧 inv 会把 equipped 覆盖成 False，
        # 于是每步都发 equip(槽位) 而永远不攻击，卡死采矿。
        self.agent.spare_table = True
        obs = observation(inventory=[
            row("wooden_pickaxe", 1, 2, True),
            row("wooden_pickaxe", 1, 5, False),
        ], block="stone", distance=2)
        action = self.agent.act(obs)
        self.assertEqual(action[5], 3)  # 3=attack；出错时是 5=equip
    def test_iron_phase_places_furnace_before_waiting_for_smelt(self):
        obs = observation(
            [("wooden_pickaxe", 1), ("stone_pickaxe", 1),
             ("furnace", 1), ("iron_ore", 3)], [], block="stone", distance=2)
        obs["inventory"][1]["equipped"] = True
        action = self.agent.act(obs)
        self.assertEqual((action[5], action[7]), (6, 2))
        self.assertTrue(self.agent.furnace_pending)

    def test_iron_phase_keeps_legal_smelt_request_ahead_of_placement(self):
        obs = observation(
            [("stone_pickaxe", 1), ("furnace", 1), ("iron_ore", 3)],
            ["iron_ingot"])
        action = self.agent.act(obs)
        self.assertCraft(action, "iron_ingot")

    def test_iron_furnace_progresses_from_place_confirmation_to_smelt(self):
        first = observation(
            [("stone_pickaxe", 1), ("furnace", 1), ("iron_ore", 3)],
            [], block="stone", distance=2)
        place = self.agent.act(first)
        self.assertEqual(place[5], 6)

        confirmed = observation(
            [("stone_pickaxe", 1), ("iron_ore", 3), ("coal", 1)],
            [], block="furnace", distance=2)
        confirmed["last_action"] = {
            "action": place,
            "inventory_delta": {"furnace": -1},
        }
        waiting = self.agent.act(confirmed)
        self.assertNotEqual(waiting[5], 6)

        ready = observation(
            [("stone_pickaxe", 1), ("iron_ore", 3), ("coal", 1)],
            ["iron_ingot"], block="furnace", distance=2)
        smelt = self.agent.act(ready)
        self.assertCraft(smelt, "iron_ingot")

        obs = observation(
            [("stone_pickaxe", 1), ("furnace", 1),
             ("iron_ore", 2), ("iron_ingot", 1)],
            ["iron_ingot"])
        action = self.agent.act(obs)
        self.assertCraft(action, "iron_ingot")

    def test_low_durability_stone_pick_is_replaced_before_furnace_mining(self):
        inventory = [
            row("stone_pickaxe", 1, 0, True),
            row("cobblestone", 3, 1),
        ]
        inventory[0]["cur_durability"] = 20
        inventory[0]["max_durability"] = 131
        obs = observation(inventory=inventory, craftable=["stone_pickaxe"])
        action = self.agent.act(obs)
        self.assertCraft(action, "stone_pickaxe")

        obs = observation(
            [("stone_pickaxe", 1), ("furnace", 1),
             ("iron_ore", 2), ("iron_ingot", 1)],
            ["iron_ingot"])
        action = self.agent.act(obs)
        self.assertCraft(action, "iron_ingot")

    def test_iron_phase_recovers_sticks_before_waiting_for_iron_pickaxe(self):
        obs = observation(
            [("stone_pickaxe", 1), ("furnace", 1),
             ("iron_ingot", 3), ("planks", 2)],
            ["stick"])
        action = self.agent.act(obs)
        self.assertCraft(action, "stick")

    def test_iron_pickaxe_is_crafted_when_recipe_becomes_legal(self):
        obs = observation(
            [("stone_pickaxe", 1), ("furnace", 1),
             ("iron_ingot", 3), ("stick", 2)],
            ["iron_pickaxe"])
        action = self.agent.act(obs)
        self.assertCraft(action, "iron_pickaxe")

    def test_reset_clears_furnace_state(self):
        self.agent.furnace_pending = True
        self.agent.furnace_pending_slot = 4
        self.agent.furnace_fail = 3
        self.agent.furnace_pos = (1, 64, 2)
        self.agent.furnace_placed = True
        self.agent.fuel_search_steps = 20
        self.agent.reset(["iron_pickaxe"])
        self.assertFalse(self.agent.furnace_pending)
        self.assertIsNone(self.agent.furnace_pending_slot)
        self.assertEqual(self.agent.furnace_fail, 0)
        self.assertIsNone(self.agent.furnace_pos)
        self.assertFalse(self.agent.furnace_placed)
        self.assertEqual(self.agent.fuel_search_steps, 0)


if __name__ == "__main__":
    unittest.main()
