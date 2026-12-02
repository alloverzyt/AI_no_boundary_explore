"""Public-observation regressions for the shallow stone-tools route."""
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "agent"))
import agent as policy


GOALS = ["wooden_pickaxe", "cobblestone", "stone_pickaxe", "furnace"]


def frame(y=64, pitch=0, yaw=0, x=0.5, z=0.5, name=None, cell=None, dist=None, cobble=0):
    inventory = [{"slot": 0, "item_id": "wooden_pickaxe", "quantity": 1, "equipped": True}]
    if cobble:
        inventory.append({"slot": 1, "item_id": "cobblestone", "quantity": cobble,
                          "equipped": False})
    hit = {"block_name": name, "block_distance": dist}
    if cell is not None:
        hit.update(zip(("traced_block_x", "traced_block_y", "traced_block_z"), cell))
    return {"position": [x, y, z], "orientation": {"pitch": pitch, "yaw": yaw},
            "inventory": inventory, "crosshair_hit": hit, "craftable": [],
            "noop_action": [0, 0, 0, 12, 12, 0, 0, 0]}


class ShallowMiningTests(unittest.TestCase):
    def setUp(self):
        self.agent = policy.Agent()
        self.agent.configure({"model": {}, "agent": {}})
        self.agent.reset(GOALS)

    def enter_level(self):
        self.agent.act(frame())
        self.agent.act(frame(y=59, pitch=90, name="stone", cell=(0, 58, 0), dist=1.62))
        return self.agent.shallow_mine

    def test_act_limits_vertical_mining_to_five_blocks(self):
        self.assertEqual(self.agent.act(frame())[3], 18)
        for y in range(64, 59, -1):
            stone = frame(y=y, pitch=90, name="stone", cell=(0, y - 1, 0), dist=1.62)
            self.assertEqual(self.agent.act(stone)[5], 3)
        self.assertEqual(self.agent.act(frame(y=59, pitch=90))[5], 0)
        self.assertEqual(self.agent.shallow_mine["floor"], 59)

    def test_clears_head_then_feet_checks_support_and_waits_for_position(self):
        state = self.enter_level()
        head = frame(y=59, name="stone", cell=(0, 60, 1), dist=0.5)
        self.assertEqual(self.agent.act(head)[5], 3)
        self.assertEqual(self.agent.act(head)[5], 3)
        self.agent.act(frame(y=59))
        self.assertEqual(state["phase"], "feet")
        foot = frame(y=59, pitch=45, name="stone", cell=(0, 59, 1), dist=0.9)
        self.assertEqual(self.agent.act(foot)[5], 3)
        support = frame(y=59, pitch=45, name="stone", cell=(0, 58, 1), dist=2.3)
        self.assertEqual(self.agent.act(support)[0], 1)
        self.assertEqual(self.agent.act(support)[0], 1)
        self.assertEqual(state["leg"], 0)
        self.agent.act(frame(y=59, z=1.4))
        self.assertEqual(state["route"], [(0, 0), (0, 1)])
        self.assertEqual(state["leg"], 1)

    def test_turns_after_four_confirmed_cells(self):
        state = self.enter_level()
        state.update(target=(0, 4), phase="move", leg=3, route=[(0, i) for i in range(4)])
        self.agent.act(frame(y=59, z=4.5))
        self.assertEqual((state["heading"], state["leg"]), (1, 0))
        self.agent.act(frame(y=59, z=4.5))
        self.assertEqual(state["target"], (-1, 4))

    def test_observed_fall_uses_pillar_and_ready_batch_backtracks(self):
        state = self.enter_level()
        with patch.object(self.agent, "_climb_out", return_value=[0, 0, 1, 12, 12, 0, 0, 0]) as climb:
            fallen = frame(y=57, pitch=90)
            self.agent.act(fallen)  # First probes overhead clearance.
            clear = frame(y=57, pitch=-90)
            self.assertEqual(self.agent.act(clear)[2], 1)
            climb.assert_called_once_with(clear)
        state["route"] = [(0, 0), (0, 1)]
        self.agent.act(frame(y=59, z=1.5, cobble=3))
        self.assertTrue(state["returning"])
        self.agent.act(frame(y=59, z=0.5, cobble=3))
        self.assertEqual(state["route"], [(0, 0)])

    def test_stalled_ray_switches_direction_and_liquid_is_not_mined(self):
        state = self.enter_level()
        state["target_frames"] = 155
        self.assertNotEqual(self.agent.act(frame(y=59))[5], 3)
        self.assertEqual(state["heading"], 1)
        self.agent.act(frame(y=59, name="water", cell=(-1, 60, 0), dist=0.5))
        self.assertEqual(state["heading"], 2)
        self.agent.reset(GOALS)
        self.assertIsNone(self.agent.shallow_mine)


if __name__ == "__main__":
    unittest.main()
