"""Pure Tk-free tests for MovementTracker, BunchingTracker, direction guards, and train sorting."""

from __future__ import annotations

from dataclasses import replace
from datetime import datetime, timedelta
import unittest

from config import cta_config as cfg
from engine.cta_bunching import (
    BunchingTracker,
    MovementTracker,
    age_color,
    classify_train_tag,
    find_bunched_edges,
    format_edge_label,
    format_train_pair_label,
    is_train_due,
    train_sort_key,
)
from engine.cta_data import (
    AT_STATION_MILES,
    LINE_TRACKS,
    MOVEMENT_EPS_DEG,
    STATION_BY_ID,
    get_real_edge_bearing,
    get_real_edge_miles,
    infer_track_direction_sign,
    match_train_to_real_segment,
)
from backend.cta_time import CHICAGO_TZ, ensure_chicago_tz
from tests._helpers import make_red_train


class TestBunchingAndMovementPure(unittest.TestCase):
    def test_movement_tracker_updates_prunes_and_clears(self) -> None:
        tracker = MovementTracker()
        s_sox = STATION_BY_ID["40190"]
        t0 = datetime(2026, 12, 29, 12, 0, 0, tzinfo=CHICAGO_TZ)
        t1 = t0 + timedelta(seconds=15)
        t2 = t0 + timedelta(seconds=35)

        tr0 = make_red_train(s_sox.lat, s_sox.lon, "41230", t0, t0 + timedelta(seconds=90), run_number="801")
        tr_other = make_red_train(s_sox.lat + 0.01, s_sox.lon, "41230", t0, t0 + timedelta(seconds=90), run_number="803")
        tracker.update([tr0, tr_other], t0)
        self.assertEqual(tracker.last_moved_ts("red:801"), ensure_chicago_tz(t0))
        self.assertIn("red:803", tracker.records)

        tr1 = make_red_train(s_sox.lat + MOVEMENT_EPS_DEG * 0.5, s_sox.lon, "41230", t1, t1 + timedelta(seconds=80))
        tracker.update([tr1], t1)
        self.assertEqual(tracker.last_moved_ts("red:801"), ensure_chicago_tz(t0))
        self.assertNotIn("red:803", tracker.records)

        tr2 = make_red_train(s_sox.lat - 0.002, s_sox.lon, "41230", t2, t2 + timedelta(seconds=60))
        tracker.update([tr2], t2)
        self.assertEqual(tracker.last_moved_ts("red:801"), ensure_chicago_tz(t2))
        self.assertIn("12:00:35", tracker.format_last_moved("red:801", t2 + timedelta(seconds=10)))

        tracker.clear()
        self.assertEqual(tracker.records, {})
        self.assertEqual(tracker.format_last_moved("red:801", t2), "N/A")

    def test_classification_due_age_color_and_sort_keys(self) -> None:
        now = datetime(2026, 12, 28, 18, 0, 0, tzinfo=CHICAGO_TZ)
        s_sox = STATION_BY_ID["40190"]
        t_fresh = make_red_train(s_sox.lat, s_sox.lon, "41230", now, now + timedelta(seconds=120), run_number="805")
        t_due = make_red_train(s_sox.lat, s_sox.lon, "41230", now, now + timedelta(seconds=15), is_app=True, run_number="801")
        t_dly = make_red_train(s_sox.lat, s_sox.lon, "41230", now, now + timedelta(seconds=10), is_app=True, is_dly=True, run_number="802")

        self.assertEqual(age_color(10), cfg.COLOR_FRESH)
        self.assertEqual(age_color(60), cfg.COLOR_AGING)
        self.assertEqual(age_color(95), cfg.COLOR_STALE)

        self.assertEqual(classify_train_tag(t_fresh, now, 10), "fresh")
        self.assertEqual(classify_train_tag(t_fresh, now, 60), "aging")
        self.assertEqual(classify_train_tag(t_fresh, now, 95), "stale")
        self.assertEqual(classify_train_tag(t_due, now, 10), "fresh")
        self.assertEqual(classify_train_tag(t_due, now, 95), "stale")
        self.assertEqual(classify_train_tag(t_dly, now, 10), "delayed")
        self.assertFalse(is_train_due(t_fresh, now))
        self.assertTrue(is_train_due(t_due, now))

        # Run sorts numerically (801 < 805); Due/ETA sort earlier arrival first; Next Sta sorts alphabetically
        self.assertLess(train_sort_key(t_due, "run", now, now), train_sort_key(t_fresh, "run", now, now))
        self.assertLess(train_sort_key(t_due, "due", now, now), train_sort_key(t_fresh, "due", now, now))
        self.assertLess(train_sort_key(t_due, "eta", now, now), train_sort_key(t_fresh, "eta", now, now))
        t_alpha = replace(t_fresh, next_station_name="Addison")
        t_beta = replace(t_due, next_station_name="Howard")
        self.assertLess(train_sort_key(t_alpha, "next_sta", now, now), train_sort_key(t_beta, "next_sta", now, now))

    def test_bunching_rules_adjacency_anti_double_count_and_direction_guards(self) -> None:
        e_idx = LINE_TRACKS["red"][0].index("40190")
        fwd = get_real_edge_bearing("red", 0, e_idx)
        rev = (fwd + 180.0) % 360.0

        self.assertEqual(find_bunched_edges([("red", 0, e_idx, 0.2, fwd), ("red", 0, e_idx, 0.7, fwd)]), [("red", 0, e_idx)])
        self.assertEqual(find_bunched_edges([("red", 0, e_idx, 0.2, fwd), ("red", 0, e_idx, 0.7, rev)]), [])

        self.assertEqual(AT_STATION_MILES, 0.02)
        prev_len = get_real_edge_miles("red", 0, e_idx - 1)
        t_within = 1.0 - (0.015 / prev_len)
        t_outside = 1.0 - (0.030 / prev_len)
        self.assertEqual(find_bunched_edges([("red", 0, e_idx - 1, t_within, fwd), ("red", 0, e_idx, 0.4, fwd)]), [("red", 0, e_idx)])
        self.assertEqual(find_bunched_edges([("red", 0, e_idx - 1, t_outside, fwd), ("red", 0, e_idx, 0.4, fwd)]), [])
        self.assertEqual(find_bunched_edges([("red", 0, e_idx - 1, 1.0, fwd), ("red", 0, e_idx, 0.0, fwd)]), [("red", 0, e_idx - 1)])

        # Orange/Pink authoritative trDr & Brown one-way Loop rules
        self.assertEqual(infer_track_direction_sign("org", 0, 2, 0.0, tr_dr="1"), 1)
        self.assertEqual(infer_track_direction_sign("org", 0, 2, 0.0, tr_dr="5"), -1)
        self.assertEqual(infer_track_direction_sign("pink", 0, 2, 0.0, tr_dr="1"), 1)
        self.assertEqual(infer_track_direction_sign("pink", 0, 2, 0.0, tr_dr="5"), -1)
        self.assertEqual(infer_track_direction_sign("brn", 0, 20, 0.0, tr_dr="1"), 1)
        self.assertEqual(infer_track_direction_sign("brn", 0, 20, 0.0, tr_dr="5"), 1)

    def test_bunching_tracker_hysteresis_pair_ordering_and_opposite_trdr(self) -> None:
        s_sox = STATION_BY_ID["40190"]
        s_47th = STATION_BY_ID["41230"]
        now = datetime(2026, 12, 29, 12, 0, 0, tzinfo=CHICAGO_TZ)
        t_a = make_red_train(
            lat=s_sox.lat + (s_47th.lat - s_sox.lat) * 0.25,
            lon=s_sox.lon + (s_47th.lon - s_sox.lon) * 0.25,
            next_sid="41230", prdt=now, arr_t=now + timedelta(seconds=90),
            heading=180.0, run_number="801", tr_dr="5",
        )
        t_b = make_red_train(
            lat=s_sox.lat + (s_47th.lat - s_sox.lat) * 0.65,
            lon=s_sox.lon + (s_47th.lon - s_sox.lon) * 0.65,
            next_sid="41230", prdt=now, arr_t=now + timedelta(seconds=40),
            heading=180.0, run_number="802", tr_dr="5",
        )

        def seg_match(tr):
            return match_train_to_real_segment(tr.lat, tr.lon, tr.route_code, tr.heading)

        tracker = BunchingTracker()
        dir_edge = ("red", "40190", "41230")
        pair_key = ("red:802", "red:801")

        # Initial bunching raises flag and counts once
        newly = tracker.update([t_a, t_b], seg_match)
        self.assertEqual(newly, [dir_edge])
        self.assertEqual(tracker.edge_counts, {dir_edge: 1})
        self.assertEqual(tracker.train_pair_counts, {pair_key: 1})
        self.assertIn("Sox-35th", format_edge_label(dir_edge))
        self.assertIn("(Fwd)", format_train_pair_label(pair_key))

        # Repeated poll while active does not double-count
        self.assertEqual(tracker.update([t_a, t_b], seg_match), [])
        self.assertEqual(tracker.edge_counts[dir_edge], 1)

        # Opposite trDr with heading=0 or identical GPS clears flag and never bunches
        t_b_north = replace(t_b, tr_dr="1", next_station_id="40190", heading=0.0)
        t_a_south = replace(t_a, tr_dr="5", next_station_id="41230", heading=0.0)
        tracker.update([t_a_south, t_b_north], seg_match)
        self.assertEqual(tracker.active_edges, {})

        t_s_same = replace(t_a, lat=s_sox.lat, lon=s_sox.lon, tr_dr="5", heading=0.0)
        t_n_same = replace(t_b, lat=s_sox.lat, lon=s_sox.lon, tr_dr="1", next_station_id="41000", heading=0.0)
        tracker.update([t_s_same, t_n_same], seg_match)
        self.assertEqual(tracker.active_edges, {})

        # Retrigger after clearing increments counts to 2
        self.assertEqual(tracker.update([t_a, t_b], seg_match), [dir_edge])
        self.assertEqual(tracker.edge_counts[dir_edge], 2)
        self.assertEqual(tracker.train_pair_counts[pair_key], 2)

        # reset_counts clears totals while keeping active_edges flag raised
        tracker.reset_counts()
        self.assertEqual(tracker.edge_counts, {})
        self.assertIn(dir_edge, tracker.active_edges)
