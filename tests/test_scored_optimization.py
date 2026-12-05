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
                row("stick", 3, 3), row("iron_ingot", 3, 4)]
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

    def test_torch_without_support_yields_to_iron_pickaxe(self):
        inv = [row("stone_pickaxe", 1, 0), row("torch", 4, 1),
               row("stick", 2, 2), row("iron_ingot", 3, 3)]
        frame = obs(inv, ["iron_pickaxe"], pitch=90)
        self.assertLess(self.agent.act(frame)[3], 12)  # Look for wall support.
        for _ in range(23):
            self.assertEqual(self.agent.act(frame)[5], 0)
        self.assertCraft(self.agent.act(frame), "iron_pickaxe")
        self.assertFalse(self.agent.torch_pending)

    def test_torch_failed_placement_changes_surface_before_retrying(self):
        inv = [row("stone_pickaxe", 1, 0), row("torch", 4, 1), row("stick", 2, 2)]
        frame = obs(inv, block="stone", distance=1.6, pitch=90)
        placement = self.agent.act(frame)
        self.assertEqual(placement[5], 6)
        failed = obs(inv, block="stone", distance=1.6, pitch=90,
                     last_action={"action": placement, "inventory_delta": {}})
        recovery = self.agent.act(failed)
        self.assertEqual(recovery[5], 0)
        self.assertNotEqual(recovery[3:5], [12, 12])
        self.assertEqual(self.agent.torch_fail, 1)

    def test_torch_does_not_spend_last_iron_pickaxe_sticks(self):
        inv = [row("stone_pickaxe", 1, 0), row("coal", 1, 1),
               row("stick", 2, 2), row("iron_ingot", 3, 3)]
        self.assertCraft(self.agent.act(obs(inv, ["torch", "iron_pickaxe"])), "iron_pickaxe")
        self.assertCraft(self.agent.act(obs(inv + [row("planks", 2, 4)],
                                           ["torch", "iron_pickaxe", "stick"])), "stick")

    def test_surface_kit_uses_surplus_planks_without_spending_fuel(self):
        inv = [row("wooden_pickaxe", 1, 0, True), row("stick", 9, 1),
               row("crafting_table", 1, 2), row("log", 1, 3)]
        safe = obs(inv + [row("planks", 3, 4)], ["stick", "planks"], position=(0.5, 68.0, 0.5))
        self.assertCraft(self.agent.act(safe), "stick")
        tight = obs(inv + [row("planks", 2, 4)], ["stick", "planks"], position=(0.5, 68.0, 0.5))
        self.assertNotEqual(self.agent.act(tight)[5], 4)

    def test_furnace_alcove_skips_crafting_table_cell(self):
        self.agent.alcove_table_pos = (0, 50, 1)
        self.agent.table_pos = (0, 50, 1)
        inv = [row("stone_pickaxe", 1, 0, True), row("furnace", 1, 4), row("iron_ore", 3, 5)]
        frame = obs(inv, [], block="crafting_table", distance=1.4, pitch=60,
                    yaw=0.0, position=(0.5, 50.0, 0.5), traced=(0, 50, 1))
        action = self.agent.act(frame)
        self.assertNotEqual(action[5], 6)
        self.assertNotEqual(action[4], 12)

    def test_partial_iron_batch_still_reclaims_bench_after_replacement(self):
        inv = [row("stone_pickaxe", 2, 0, True), row("furnace", 1, 1),
               row("iron_ore", 1, 2), row("stick", 5, 3)]
        frame = obs(inv, block="crafting_table", distance=1.5, traced=(0, 50, 1))
        self.assertEqual(self.agent.act(frame)[5], 3)
        self.assertEqual(self.agent.carry_reclaim_stage, "stone")

    def test_iron_batch_returns_to_known_bench_if_none_carried(self):
        self.agent.table_pos = (0, 50, 5)
        self.agent.furnace_placed = True
        inv = [row("stone_pickaxe", 1, 0, True), row("iron_ingot", 3, 1), row("stick", 5, 2)]
        frame = obs(inv, yaw=90)
        with patch.object(self.agent, "_furnace_return_step", wraps=self.agent._furnace_return_step) as ret:
            self.agent.act(frame)
            ret.assert_called_once_with(frame)

    def test_scored_iron_search_keeps_furnace_portable_for_partial_batch(self):
        inv = [row("stone_pickaxe", 1, 0, True), row("furnace", 1, 1),
               row("iron_ore", 2, 2), row("stick", 4, 3)]
        frame = obs(inv, block="stone", distance=1.5, position=(0.5, 40.0, 0.5),
                    traced=(0, 41, 1))
        self.agent.carry_reclaim_done_stone = True
        self.assertEqual(self.agent.act(frame)[5], 3)
        self.assertFalse(self.agent.furnace_pending)

    def test_broken_stone_pick_converts_spare_log_to_restock_sticks(self):
        self.agent.furnace_placed = True
        self.agent.torch_placed = True
        self.agent.carry_reclaim_done_stone = True
        inv = [row("wooden_pickaxe", 1, 0, True), row("stick", 3, 1),
               row("cobblestone", 3, 2), row("log", 1, 3)]
        frame = obs(inv, ["planks", "stone_pickaxe"], position=(0.5, 40.0, 0.5))
        self.assertCraft(self.agent.act(frame), "planks")

    def test_complete_iron_batch_preempts_low_durability_replacement(self):
        self.agent.furnace_placed = True
        self.agent.torch_placed = True
        pick = row("stone_pickaxe", 1, 0, True)
        pick["cur_durability"] = 12
        inv = [pick, row("iron_ore", 3, 1), row("stick", 3, 2),
               row("cobblestone", 3, 3)]
        frame = obs(inv, ["stone_pickaxe", "iron_ingot"], position=(0.5, 40.0, 0.5))
        self.assertCraft(self.agent.act(frame), "iron_ingot")

    def test_vein_scan_turns_eight_times_at_each_pitch(self):
        self.agent.carry_reclaim_done_stone = True
        self.agent.iron_vein_scan = policy.IRON_VEIN_SCAN_STEPS
        inventory = [row("stone_pickaxe", 1, 0, True), row("furnace", 1, 1),
                     row("iron_ore", 1, 2)]
        pitch = yaw = 0
        headings = {angle: [] for angle in policy.IRON_VEIN_PITCHES}
        for _ in range(policy.IRON_VEIN_SCAN_STEPS + 4):
            frame = obs(inventory, pitch=pitch, yaw=yaw, position=(0.5, 40.0, 0.5))
            action = self.agent.act(frame)
            pitch += (action[3] - 12) * 15
            yaw = (yaw + (action[4] - 12) * 15) % 360
            if action[4] != 12:
                headings[pitch].append(yaw)
        self.assertTrue(all(len(set(values)) == 8 for values in headings.values()))
        self.assertEqual(self.agent.iron_vein_scan, 0)

    def test_furnace_fail_limit_resets_instead_of_deadlocking_noop(self):
        self.agent.coal_seen = True
        self.agent.torch_placed = True
        self.agent.furnace_fail = 6
        inv = [row("stone_pickaxe", 1, 0, True), row("furnace", 1, 1), row("iron_ore", 3, 2)]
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

    def test_scored_furnace_uses_carried_table_instead_of_climbing_to_old_alcove(self):
        self.agent.table_pos = self.agent.alcove_table_pos = (0, 58, 1)
        self.agent.table_placed = True
        inv = [row("stone_pickaxe", 1, 0, True), row("crafting_table", 1, 1),
               row("cobblestone", 8, 2), row("dirt", 8, 3)]
        frame = obs(inv, block="stone", distance=1.6, pitch=90,
                    position=(0.5, 50.0, 0.5), traced=(0, 49, 0))
        with patch.object(self.agent, "_table_alcove_step", wraps=self.agent._table_alcove_step) as alcove:
            self.agent.act(frame)
            alcove.assert_called_once_with(frame, 1)
        self.assertIsNone(self.agent.pillar)
        self.assertEqual(self.agent.tbl_wait, 0)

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

    def test_wood_escape_prefers_unvisited_ground(self):
        position = (0.5, 68.0, 0.5)
        self.assertEqual(self.agent._wood_escape_heading(position, 0), 0)
        self.agent.wood_explored_cells.update((0, z) for z in (1, 2, 3))
        self.assertEqual(self.agent._wood_escape_heading(position, 0), 45)

    def test_usable_log_pickup_prioritizes_remaining_trunk(self):
        self.agent.wood_key = (0, 68, 2)
        inventory = [row("log", 1, 0)]
        self.assertCraft(self.agent.act(obs(inventory, ["planks"], position=(0.5, 68.0, 0.5))), "planks")
        frame = obs([row("planks", 2, 0), row("stick", 4, 1)], block="wood", distance=1.5,
                    position=(0.5, 68.0, 0.5), traced=(0, 69, 2))
        self.assertEqual(self.agent.act(frame)[5], 3)

    def test_delayed_log_pickup_retains_trunk_after_approach_ends(self):
        self.agent.wood_key = (0, 68, 2)
        self.agent._start_log_pickup(obs())
        self.agent._clear_pickup()
        self.agent.ticks += 12
        inventory = [row("log", 1, 0)]
        self.assertCraft(self.agent.act(obs(inventory, ["planks"], position=(0.5, 68, 0.5))), "planks")
        self.assertEqual(self.agent.trunk_probes[0], (0, 69, 2))

    def test_delayed_log_pickup_does_not_retry_stale_or_distant_trunks(self):
        for point, age in (((0, 68, 2), 60), ((0, 68, 7), 12)):
            with self.subTest(point=point, age=age):
                self.agent.reset(IRON_AGE_GOALS)
                self.agent.wood_key = point
                self.agent._start_log_pickup(obs())
                self.agent._clear_pickup()
                self.agent.ticks += age
                self.agent.act(obs([row("log")], ["planks"], position=(0.5, 68, 0.5)))
                self.assertEqual(self.agent.trunk_probes, [])

    def test_unknown_trunk_is_not_rejected_by_bark_color(self):
        self.agent.bad_tree_centers = [(30, 30)]
        frame = obs(block="wood", distance=1.5, position=(0.5, 68.0, 0.5),
                    traced=(0, 69, 2))
        with patch.object(policy, "vision") as vision:
            vision.center_wood_is_log2.return_value = True
            action, _ = self.agent.seek_and_break(frame, policy.LOG_BLOCKS, "wood")
        self.assertEqual(action[5], 3)
        self.assertEqual(self.agent.bad_tree_centers, [(30, 30)])

    def test_six_sticks_spends_available_log_to_cover_replacement_pick(self):
        inv = [row("wooden_pickaxe", 1, 0, True), row("stick", 6, 1),
               row("crafting_table", 1, 2), row("log", 1, 3)]
        frame = obs(inv, ["planks"], position=(0.5, 68.0, 0.5))
        self.assertCraft(self.agent.act(frame), "planks")

    def test_six_sticks_hold_last_charcoal_log_when_spare_fuel_is_available(self):
        inv = [row("wooden_pickaxe", 1, 0, True), row("stick", 6, 1),
               row("crafting_table", 1, 2), row("log", 1, 3), row("log2", 1, 4)]
        frame = obs(inv, ["planks"], position=(0.5, 68.0, 0.5))
        self.assertNotEqual(self.agent.act(frame)[5], 4)
        self.assertEqual(self.agent.charcoal_log_steps, 0)

    def test_charcoal_kit_keeps_last_log_with_enough_sticks(self):
        inv = [row("wooden_pickaxe", 1, 0, True), row("stick", 7, 1),
               row("crafting_table", 1, 2), row("log", 1, 3)]
        frame = obs(inv, ["planks"], position=(0.5, 68.0, 0.5))
        action = self.agent.act(frame)
        self.assertNotEqual(action[5:7], [4, CRAFT_ITEMS.index("planks")])
        self.assertEqual(self.agent.charcoal_log_steps, 0)

    def test_charcoal_kit_uses_trunk_seen_before_table_placement(self):
        position = (0.5, 68.0, 0.5)
        trunk = (0, 69, 2)
        materials = [row("planks", 7, 0), row("stick", 4, 1)]
        before_placement = obs(materials, ["crafting_table"], block="wood", distance=1.5,
                               position=position, traced=trunk)
        self.assertCraft(self.agent.act(before_placement), "crafting_table")
        self.assertEqual(self.agent.charcoal_trunk, trunk)
        kit = [row("wooden_pickaxe", 1, 0, True), row("stick", 7, 1),
               row("crafting_table", 1, 2)]
        turned_away = obs(kit, yaw=90, position=position)
        self.assertEqual(self.agent.act(turned_away)[4], 6)
        self.assertEqual(self.agent.trunk_probes[0], trunk)

    def test_surface_reserve_only_extends_an_early_in_progress_harvest(self):
        frame = obs([row("wooden_pickaxe", 1, 0, True), row("stick", 6, 1),
                     row("crafting_table", 1, 2)], block="wood", distance=1.3,
                    traced=(0, 69, 1), position=(0.5, 68, 0.5))
        for tick, used, hits, expected in ((900, 230, 20, 231), (900, 230, 0, 230),
                                            (1500, 230, 20, 230), (900, 320, 20, 320)):
            with self.subTest(tick=tick, used=used, hits=hits):
                self.agent.reset(IRON_AGE_GOALS)
                self.agent.ticks = tick
                self.agent.charcoal_log_steps = used
                self.agent.wood_key, self.agent.wood_hits = (0, 69, 1), hits
                self.agent.act(frame)
                self.assertEqual(self.agent.charcoal_log_steps, expected)

    def test_kit_remembers_trunk_seen_while_positioning_carried_bench(self):
        inv = [row("crafting_table", 1, 0), row("planks", 6, 1), row("stick", 4, 2)]
        trunk = (0, 68, 1)
        frame = obs(inv, block="wood", distance=1.5, pitch=45,
                    position=(0.5, 68.0, 0.5), traced=trunk)
        self.agent.act(frame)
        self.assertEqual(self.agent.charcoal_trunk, trunk)

    def test_charcoal_kit_collects_log_drop_before_searching_again(self):
        inv = [row("wooden_pickaxe", 1, 0, True), row("stick", 10, 1),
               row("crafting_table", 1, 2)]
        frame = obs(inv, position=(0.5, 68.0, 0.5), yaw=0)
        self.agent.wood_key = (0, 68, 3)
        self.agent._start_log_pickup(frame)
        before = self.agent.pickup_steps
        self.assertEqual(self.agent.act(frame)[0], 1)
        self.assertEqual(self.agent.pickup_steps, before - 1)

    def test_furnace_readiness_reclaims_nearby_table_instead_of_wandering(self):
        self.agent.table_pos = (0, 68, 1)
        inv = [row("stone_pickaxe", 1, 0, True), row("planks", 1, 1), row("stick", 4, 2)]
        frame = obs(inv, [], block="crafting_table", distance=1.4, pitch=20.0,
                    position=(0.5, 68.0, 0.5), traced=(0, 68, 1))
        action = self.agent.act(frame)
        # 应直接攻击回收脚边工作台进包，绝不丢台跑去找树
        self.assertEqual(action[5], 3)

    def test_iron_search_switches_from_stairs_to_tunnel_at_level_40(self):
        self.agent.carry_reclaim_done_stone = True
        inventory = [row("stone_pickaxe", 1, 0, True), row("furnace", 1, 1)]
        with patch.object(self.agent, "_iron_stair_step", wraps=self.agent._iron_stair_step) as stairs:
            self.agent.act(obs(inventory, position=(0.5, 41.0, 0.5)))
            self.assertEqual(stairs.call_count, 1)
            frame = obs(inventory, block="stone", distance=1.0,
                        position=(0.5, 40.0, 0.5), traced=(0, 41, 1))
            self.assertEqual(self.agent.act(frame)[5], 3)
            self.assertEqual(stairs.call_count, 1)

    def test_iron_search_descends_after_bounded_unproductive_tunneling(self):
        self.agent.carry_reclaim_done_stone = True
        self.agent.iron_level_search_steps = 750
        inv = [row("stone_pickaxe", 1, 0, True), row("furnace", 1, 1)]
        frame = obs(inv, position=(0.5, 40.0, 0.5))
        with patch.object(self.agent, "_iron_stair_step", wraps=self.agent._iron_stair_step) as stairs:
            self.agent.act(frame)
            stairs.assert_called_once_with(frame)
        self.assertEqual(self.agent.iron_search_level, 28)
        self.assertEqual(self.agent.iron_level_search_steps, 0)

    def test_iron_stair_requires_solid_support_before_walking(self):
        position = (0.5, 44.0, 0.5)
        for block, traced, should_walk in (
                ("stone", (0, 42, 1), True), ("lava", (0, 42, 1), False),
                ("stone", (0, 41, 1), False), ("none_in_range", None, False)):
            with self.subTest(block=block, traced=traced):
                self.agent.iron_stair = {"origin": (0, 0), "target": (0, 1),
                                         "feet": 44, "phase": 2, "budget": 20}
                frame = obs(block=block, distance=2.5 if traced else None,
                            pitch=60, position=position, traced=traced)
                self.assertEqual(self.agent._iron_stair_step(frame)[0] == 1, should_walk)

    def test_wooden_pickaxe_relocates_away_from_iron_without_pitch_loop(self):
        inv = [row("wooden_pickaxe", 1, 0, True)]
        floor = obs(inv, block="iron_ore", distance=1.6, pitch=90,
                    position=(0.5, 58.0, 0.5), traced=(0, 57, 0))
        self.assertNotEqual(self.agent.dig_down(floor)[5], 3)
        self.assertGreater(self.agent.dig_escape, 0)
        self.assertLess(self.agent.dig_down(floor)[3], 12)
        level = obs(inv, pitch=0, position=(0.5, 58.0, 0.5))
        action = self.agent.dig_down(level)
        self.assertEqual(action[0], 1)
        self.assertEqual(action[3], 12)

    def test_replacement_pick_preserves_iron_pickaxe_sticks(self):
        self.agent.furnace_placed = True
        self.agent.carry_reclaim_done_stone = True
        inventory = [row("wooden_pickaxe", 1, 0, True), row("cobblestone", 3, 1)]
        for sticks in (2, 3, 4):
            with self.subTest(sticks=sticks):
                frame = obs(inventory + [row("stick", sticks, 2)], ["stone_pickaxe"],
                            position=(0.5, 30.0, 0.5))
                action = self.agent.act(frame)
                crafted = action[5:7] == [4, CRAFT_ITEMS.index("stone_pickaxe")]
                self.assertEqual(crafted, sticks >= 4)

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
        self.agent.torch_place_steps = 20
        self.agent.charcoal_log_steps = 50
        self.agent.gravel_hits = 25
        self.agent.reset(IRON_AGE_GOALS)
        self.assertFalse(self.agent.coal_seen)
        self.assertFalse(self.agent.torch_seen)
        self.assertFalse(self.agent.torch_placed)
        self.assertFalse(self.agent.torch_pending)
        self.assertEqual(self.agent.torch_fail, 0)
        self.assertEqual(self.agent.torch_place_steps, 0)
        self.assertEqual(self.agent.charcoal_log_steps, 0)
        self.assertEqual(self.agent.gravel_hits, 0)


if __name__ == "__main__":
    unittest.main()
