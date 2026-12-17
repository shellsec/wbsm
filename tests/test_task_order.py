import unittest
from itertools import combinations
from main import _task_move_order, LANGUAGES


class TaskOrder(unittest.TestCase):
    def test_visible_selection(self):
        visible = [0, 2, 4, 7, 8]
        for count in range(1, len(visible)+1):
            for group in combinations(visible, count):
                selected = set(group)
                rest = [i for i in visible if i not in selected]
                for action in ("top", "bottom", -1, 1):
                    result = _task_move_order(visible, selected, action)
                    self.assertEqual([i for i in result if i in selected], list(group))
                    self.assertEqual([i for i in result if i not in selected], rest)
                    if action == "top":
                        self.assertEqual(result, list(group)+rest)
                    elif action == "bottom":
                        self.assertEqual(result, rest+list(group))
                    else:
                        for i in group:
                            self.assertIn(result.index(i)-visible.index(i), (0, action))
                for pos in range(1, len(rest)+2):
                    self.assertEqual(_task_move_order(visible, selected, "position", pos),
                                     rest[:pos-1]+list(group)+rest[pos-1:])

    def test_step_and_boundaries(self):
        self.assertEqual(_task_move_order([1,2,3,4,5], {1,3,4}, -1), [1,3,4,2,5])
        self.assertEqual(_task_move_order([1,2,3,4,5], {2,3,5}, 1), [1,4,2,3,5])
        for pos in [None,0,3]:
            self.assertEqual(_task_move_order([1,2,3], {1,3}, "position", pos), [1,2,3])

    def test_labels(self):
        for catalog in LANGUAGES.values():
            self.assertIn("Alt+Home", catalog["menu_move_top"])
            self.assertIn("Alt+End", catalog["menu_move_bottom"])
            self.assertIn("12", catalog["menu_move_prompt"] % 12)
