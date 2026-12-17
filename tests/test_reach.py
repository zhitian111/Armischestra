import unittest

from armischestra.motion import Point
from armischestra.project import example_document, parse_project
from armischestra.reach import check_routes, read_survey, segment_status


class ReachTests(unittest.TestCase):
    def test_checks_entire_segment_and_prioritizes_blocked_regions(self):
        left = (Point(0, 0), Point(4, 2))
        right = (Point(6, 0), Point(10, 2))
        bridge = (Point(4, 0), Point(6, 2))
        start, end = Point(1, 1), Point(9, 1)
        layer = {"reachable": [left, right], "blocked": []}
        self.assertEqual(segment_status(layer, start, end), "经过未确认区域")
        layer["reachable"].append(bridge)
        self.assertIsNone(segment_status(layer, start, end))
        layer["blocked"].append(bridge)
        self.assertEqual(segment_status(layer, start, end), "触及死区")

    def test_low_survey_cannot_be_replaced_by_high_coverage(self):
        project = parse_project(example_document())
        full_board = [[[0, 0], [project.stage.width, project.stage.height]]]
        raw = {"size_mm": full_board[0][1], "high": {"reachable": full_board, "blocked": []},
               "low": {"reachable": [], "blocked": []}}
        issues = list(check_routes(project.stage, project.show, read_survey(raw, project.stage)))
        self.assertTrue(issues)
        self.assertTrue(all("低位 经过未确认区域" in issue for issue in issues))
        raw["low"]["reachable"] = full_board
        self.assertEqual(list(check_routes(project.stage, project.show, read_survey(raw, project.stage))), [])
