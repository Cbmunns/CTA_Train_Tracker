"""Pure Tk-free tests for Smooth Mode ETA kinematics, strict station gates, and anti-pass lead cap."""

from __future__ import annotations

from datetime import datetime, timedelta
import unittest

from engine.cta_data import STATION_BY_ID
from engine.cta_motion import (
    FAR_BEHIND_SPEED_MULTIPLIER,
    FAR_DELTA_THRESHOLD_MILES,
    LEAD_PASS_BUFFER_MILES,
    MAX_ACCEL_MPH_PER_SEC,
    MAX_TOP_SPEED_MPH,
    MIN_CRUISE_MPH,
    NORMAL_CRUISE_MPH,
    SMOOTH_WARP_STATIONS_GAP,
    STATION_STOP_EPS_MILES,
    SmoothMotionController,
    TRACK_GEOMETRIES,
    _resolve_gate_station,
    estimate_eta_position,
    format_smooth_offset,
)
from tests._helpers import make_red_train


class TestSmoothModeMotion(unittest.TestCase):
    """Validates ETA-guided smooth motion, linear accel/decel, and station gating."""

    def test_eta_position_interpolation_clamped_before_gate(self) -> None:
        t0 = datetime(2026, 12, 28, 20, 0, 0)
        t_arr = t0 + timedelta(seconds=60)
        self.assertAlmostEqual(estimate_eta_position(1.0, 2.0, t0, t_arr, t0, +1), 1.0, places=5)
        self.assertAlmostEqual(
            estimate_eta_position(1.0, 2.0, t0, t_arr, t0 + timedelta(seconds=30), +1),
            1.5, places=5,
        )
        self.assertAlmostEqual(
            estimate_eta_position(1.0, 2.0, t0, t_arr, t0 + timedelta(seconds=95), +1),
            2.0, places=5,
        )
        self.assertAlmostEqual(
            estimate_eta_position(2.0, 1.0, t0, t_arr, t0 + timedelta(seconds=30), -1),
            1.5, places=5,
        )
        self.assertAlmostEqual(
            estimate_eta_position(2.0, 1.0, t0, t_arr, t0 + timedelta(seconds=120), -1),
            1.0, places=5,
        )

    def test_linear_accel_braking_gate_hold_and_smooth_resume(self) -> None:
        s_cermak = STATION_BY_ID["41000"]
        s_sox = STATION_BY_ID["40190"]
        s_47th = STATION_BY_ID["41230"]
        geom = TRACK_GEOMETRIES[("red", 0)]
        idx_sox = geom.station_ids.index("40190")
        idx_47 = geom.station_ids.index("41230")
        sox_s = geom.station_s[idx_sox]

        now = datetime(2026, 12, 28, 20, 0, 0)
        ctrl = SmoothMotionController()
        # Start within 0.25 mi of Sox-35th so the train reaches the station gate
        # without tripping the +0.25 mi mid-track stop guardrail first.
        tr = make_red_train(
            lat=s_cermak.lat + (s_sox.lat - s_cermak.lat) * 0.88,
            lon=s_cermak.lon + (s_sox.lon - s_cermak.lon) * 0.88,
            next_sid="40190",
            prdt=now,
            arr_t=now + timedelta(seconds=30),
            heading=180.0,
        )
        ctrl.sync_trains([tr], now, initialize_at_eta=False)
        key = "red:801"

        dt = 0.2
        prev_speed = ctrl.get_state(key).speed_mps * 3600.0
        saw_accel = False
        saw_brake = False
        for step in range(1500):
            cur_t = now + timedelta(seconds=(step + 1) * dt)
            res = ctrl.step_all(dt, cur_t)[key]
            st = ctrl.get_state(key)
            dv = abs(res.speed_mph - prev_speed)
            self.assertLessEqual(dv, MAX_ACCEL_MPH_PER_SEC * dt + 0.05)
            if res.phase == "Accelerating":
                saw_accel = True
            if res.phase == "Braking":
                saw_brake = True
            prev_speed = res.speed_mph
            self.assertLessEqual(st.s_miles, sox_s + STATION_STOP_EPS_MILES)

        self.assertTrue(saw_accel)
        self.assertTrue(saw_brake)
        self.assertEqual(ctrl.get_state(key).holding_at_station_id, "40190")
        self.assertAlmostEqual(ctrl.get_result(key).speed_mph, 0.0, places=3)
        self.assertEqual(ctrl.get_result(key).phase, "Holding")

        t_later = now + timedelta(seconds=310)
        tr_same = make_red_train(
            lat=s_cermak.lat + (s_sox.lat - s_cermak.lat) * 0.9,
            lon=s_cermak.lon + (s_sox.lon - s_cermak.lon) * 0.9,
            next_sid="40190",
            prdt=t_later,
            arr_t=t_later + timedelta(seconds=5),
            heading=180.0,
        )
        ctrl.sync_trains([tr_same], t_later)
        res_still = ctrl.step_all(0.2, t_later + timedelta(seconds=0.2))[key]
        self.assertEqual(res_still.holding_station_id, "40190")
        self.assertAlmostEqual(res_still.speed_mph, 0.0, places=3)

        t_pass = now + timedelta(seconds=320)
        tr_passed = make_red_train(
            lat=s_sox.lat + (s_47th.lat - s_sox.lat) * 0.12,
            lon=s_sox.lon + (s_47th.lon - s_sox.lon) * 0.12,
            next_sid="41230",
            prdt=t_pass,
            arr_t=t_pass + timedelta(seconds=120),
            heading=180.0,
        )
        ctrl.sync_trains([tr_passed], t_pass)
        self.assertAlmostEqual(ctrl.get_state(key).s_miles, sox_s, places=3)
        res_resume = ctrl.step_all(0.2, t_pass + timedelta(seconds=0.2))[key]
        self.assertIsNone(res_resume.holding_station_id)
        self.assertGreater(res_resume.speed_mph, 0.0)
        self.assertLessEqual(res_resume.speed_mph, MAX_ACCEL_MPH_PER_SEC * 0.2 + 0.05)
        self.assertLess(ctrl.get_state(key).s_miles, geom.station_s[idx_47])

    def test_top_speed_catchup_and_eta_padding(self) -> None:
        s_sox = STATION_BY_ID["40190"]
        s_47th = STATION_BY_ID["41230"]
        now = datetime(2026, 12, 28, 20, 0, 0)

        ctrl_fast = SmoothMotionController()
        tr_fast = make_red_train(
            lat=s_sox.lat + (s_47th.lat - s_sox.lat) * 0.02,
            lon=s_sox.lon + (s_47th.lon - s_sox.lon) * 0.02,
            next_sid="41230",
            prdt=now, arr_t=now + timedelta(seconds=30), heading=180.0,
        )
        ctrl_fast.sync_trains([tr_fast], now)
        max_seen_mph = 0.0
        for i in range(120):
            r = ctrl_fast.step_all(0.2, now + timedelta(seconds=i * 0.2))["red:801"]
            max_seen_mph = max(max_seen_mph, r.speed_mph)
        self.assertGreater(max_seen_mph, NORMAL_CRUISE_MPH + 5.0)
        self.assertLessEqual(max_seen_mph, MAX_TOP_SPEED_MPH + 0.01)

        ctrl_pad = SmoothMotionController()
        tr_pad = make_red_train(
            lat=s_sox.lat + (s_47th.lat - s_sox.lat) * 0.02,
            lon=s_sox.lon + (s_47th.lon - s_sox.lon) * 0.02,
            next_sid="41230",
            prdt=now, arr_t=now + timedelta(seconds=420), heading=180.0,
        )
        ctrl_pad.sync_trains([tr_pad], now)
        for i in range(80):
            r = ctrl_pad.step_all(0.2, now + timedelta(seconds=i * 0.2))["red:801"]
        self.assertLess(r.speed_mph, NORMAL_CRUISE_MPH - 8.0)
        self.assertGreaterEqual(r.speed_mph, MIN_CRUISE_MPH - 0.1)

    def test_loop_repeated_hub_station_never_unlocks_entire_loop(self) -> None:
        geom = TRACK_GEOMETRIES[("brn", 0)]
        self.assertEqual(geom.station_ids[18], "40460")
        self.assertEqual(geom.station_ids[27], "40460")
        gate_at, _gs_at, _sid_at = _resolve_gate_station(
            geom, edge_idx=18, verified_s=geom.station_s[18] + 0.02,
            dir_sign=+1, next_station_id="40460",
        )
        self.assertEqual(gate_at, 18)
        gate_idx, _gs, gate_sid = _resolve_gate_station(
            geom, edge_idx=18, verified_s=geom.station_s[18] + 0.03,
            dir_sign=+1, next_station_id="40460",
        )
        self.assertEqual(gate_idx, 19)
        self.assertEqual(gate_sid, geom.station_ids[19])

    def test_smooth_signed_offset_distance_and_snapshot_copy(self) -> None:
        self.assertEqual(format_smooth_offset(0.0), "+0.00 mi")
        self.assertEqual(format_smooth_offset(0.146), "+0.15 mi")
        self.assertEqual(format_smooth_offset(-0.072), "-0.07 mi")

        s_cermak = STATION_BY_ID["41000"]
        s_sox = STATION_BY_ID["40190"]
        now = datetime(2026, 12, 28, 20, 0, 0)
        ctrl = SmoothMotionController()
        tr = make_red_train(
            lat=s_cermak.lat + (s_sox.lat - s_cermak.lat) * 0.02,
            lon=s_cermak.lon + (s_sox.lon - s_cermak.lon) * 0.02,
            next_sid="40190",
            prdt=now, arr_t=now + timedelta(seconds=90), heading=180.0,
        )
        ctrl.sync_trains([tr], now)
        for i in range(41):
            res = ctrl.step_all(0.25, now + timedelta(seconds=(i + 1) * 0.25))["red:801"]
        self.assertGreater(res.offset_from_true_miles, 0.01)

        t2 = now + timedelta(seconds=15)
        tr_ahead = make_red_train(
            lat=s_cermak.lat + (s_sox.lat - s_cermak.lat) * 0.75,
            lon=s_cermak.lon + (s_sox.lon - s_cermak.lon) * 0.75,
            next_sid="40190",
            prdt=t2, arr_t=t2 + timedelta(seconds=40), heading=180.0,
        )
        ctrl.sync_trains([tr_ahead], t2)
        self.assertLess(ctrl.get_result("red:801").offset_from_true_miles, -0.05)

        snap = ctrl.snapshot_results()
        self.assertEqual(set(snap.keys()), {"red:801"})
        self.assertEqual(snap["red:801"], ctrl.get_result("red:801"))
        snap.clear()
        self.assertIsNotNone(ctrl.get_result("red:801"))

    def test_smooth_trains_actively_converge_delta_toward_zero(self) -> None:
        s_sox = STATION_BY_ID["40190"]
        s_47th = STATION_BY_ID["41230"]
        now = datetime(2026, 12, 28, 20, 0, 0)
        ctrl = SmoothMotionController()
        tr_start = make_red_train(
            lat=s_sox.lat + (s_47th.lat - s_sox.lat) * 0.02,
            lon=s_sox.lon + (s_47th.lon - s_sox.lon) * 0.02,
            next_sid="41230",
            prdt=now, arr_t=now + timedelta(seconds=160), heading=180.0,
        )
        ctrl.sync_trains([tr_start], now)
        tr_ahead = make_red_train(
            lat=s_sox.lat + (s_47th.lat - s_sox.lat) * 0.28,
            lon=s_sox.lon + (s_47th.lon - s_sox.lon) * 0.28,
            next_sid="41230",
            prdt=now + timedelta(seconds=1), arr_t=now + timedelta(seconds=130), heading=180.0,
        )
        ctrl.sync_trains([tr_ahead], now + timedelta(seconds=1))
        delta_before = ctrl.get_result("red:801").offset_from_true_miles
        self.assertLess(delta_before, -0.25)
        max_mph = 0.0
        for i in range(100):
            r = ctrl.step_all(0.2, now + timedelta(seconds=1 + i * 0.2))["red:801"]
            max_mph = max(max_mph, r.speed_mph)
        delta_after = ctrl.get_result("red:801").offset_from_true_miles
        self.assertGreater(max_mph, NORMAL_CRUISE_MPH + 15.0)
        self.assertLess(abs(delta_after), abs(delta_before) * 0.45)

        # > +0.25 mi ahead of true GPS -> decelerates linearly to a complete stop (0.0 mph)
        ctrl2 = SmoothMotionController()
        tr2 = make_red_train(
            lat=s_sox.lat + (s_47th.lat - s_sox.lat) * 0.02,
            lon=s_sox.lon + (s_47th.lon - s_sox.lon) * 0.02,
            next_sid="41230",
            prdt=now, arr_t=now + timedelta(seconds=160), heading=180.0,
        )
        ctrl2.sync_trains([tr2], now)
        st2 = ctrl2.get_state("red:801")
        st2.s_miles = st2.verified_s_miles + 0.30
        st2.speed_mps = NORMAL_CRUISE_MPH / 3600.0
        for i in range(60):
            r2 = ctrl2.step_all(0.2, now + timedelta(seconds=i * 0.2))["red:801"]
        self.assertEqual(r2.phase, "Stopped")
        self.assertAlmostEqual(r2.speed_mph, 0.0, places=3)

        # Once true GPS catches up within <= +0.25 mi, the stopped train smoothly resumes
        t_catch = now + timedelta(seconds=14)
        tr2_caught = make_red_train(
            lat=s_sox.lat + (s_47th.lat - s_sox.lat) * 0.25,
            lon=s_sox.lon + (s_47th.lon - s_sox.lon) * 0.25,
            next_sid="41230",
            prdt=t_catch, arr_t=t_catch + timedelta(seconds=120), heading=180.0,
        )
        ctrl2.sync_trains([tr2_caught], t_catch)
        r2_resumed = ctrl2.step_all(0.2, t_catch + timedelta(seconds=0.2))["red:801"]
        self.assertGreater(r2_resumed.speed_mph, 0.0)
        self.assertEqual(r2_resumed.phase, "Accelerating")

        # < -0.25 mi behind true GPS -> accelerates past 55 mph up to 3x cruise speed (96 mph)
        ctrl3 = SmoothMotionController()
        tr3_start = make_red_train(
            lat=s_sox.lat + (s_47th.lat - s_sox.lat) * 0.02,
            lon=s_sox.lon + (s_47th.lon - s_sox.lon) * 0.02,
            next_sid="41230",
            prdt=now, arr_t=now + timedelta(seconds=200), heading=180.0,
        )
        ctrl3.sync_trains([tr3_start], now)
        # Advance verified GPS well ahead (> 0.25 mi behind) on a long segment (95th -> 87th / 47th -> Sox)
        st3 = ctrl3.get_state("red:801")
        st3.verified_s_miles = st3.s_miles + 0.90
        st3.gate_s_miles = st3.verified_s_miles + 1.50
        st3.speed_mps = NORMAL_CRUISE_MPH / 3600.0
        target_3x_mph = NORMAL_CRUISE_MPH * FAR_BEHIND_SPEED_MULTIPLIER
        self.assertEqual(FAR_DELTA_THRESHOLD_MILES, 0.25)
        self.assertEqual(FAR_BEHIND_SPEED_MULTIPLIER, 3.0)
        peak_3x_mph = 0.0
        for i in range(130):
            r3 = ctrl3.step_all(0.2, now + timedelta(seconds=(i + 1) * 0.2))["red:801"]
            peak_3x_mph = max(peak_3x_mph, r3.speed_mph)
        self.assertGreater(peak_3x_mph, MAX_TOP_SPEED_MPH + 20.0)
        self.assertLessEqual(peak_3x_mph, target_3x_mph + 0.05)

        # advance_by() sub-steps cleanly for 1 Hz background persistence
        ctrl_a = SmoothMotionController()
        ctrl_b = SmoothMotionController()
        ctrl_a.sync_trains([tr2], now)
        ctrl_b.sync_trains([tr2], now)
        ra = ctrl_a.advance_by(1.0, now + timedelta(seconds=1.0))["red:801"]
        for k in range(1, 5):
            rb = ctrl_b.step_all(0.25, now + timedelta(seconds=0.25 * k))["red:801"]
        self.assertAlmostEqual(ra.t, rb.t, places=6)
        self.assertAlmostEqual(ra.speed_mph, rb.speed_mph, places=6)

    def test_strict_gate_and_anti_pass_lead_buffer(self) -> None:
        s_cermak = STATION_BY_ID["41000"]
        s_sox = STATION_BY_ID["40190"]
        s_47th = STATION_BY_ID["41230"]
        geom = TRACK_GEOMETRIES[("red", 0)]
        idx_cermak = geom.station_ids.index("41000")
        idx_sox = geom.station_ids.index("40190")
        sox_s = geom.station_s[idx_sox]

        gate_idx, _gs, gate_sid = _resolve_gate_station(
            geom, edge_idx=idx_cermak, verified_s=sox_s - 0.15, dir_sign=+1, next_station_id="41230",
        )
        self.assertEqual(gate_idx, idx_sox)
        self.assertEqual(gate_sid, "40190")

        for e_test, offset in ((idx_cermak, 0.0), (idx_cermak, 0.01), (idx_sox, 0.0), (idx_sox, 0.01)):
            gate_idx_at, _gs_at, gate_sid_at = _resolve_gate_station(
                geom, edge_idx=e_test, verified_s=sox_s + offset, dir_sign=+1, next_station_id="41230",
            )
            self.assertEqual(gate_idx_at, idx_sox)
            self.assertEqual(gate_sid_at, "40190")

        for e_test in (idx_cermak, idx_sox):
            gate_idx2, _gs2, gate_sid2 = _resolve_gate_station(
                geom, edge_idx=e_test, verified_s=sox_s + 0.03, dir_sign=+1, next_station_id="41230",
            )
            self.assertEqual(gate_idx2, idx_sox + 1)
            self.assertEqual(gate_sid2, "41230")

        t_hold_chk = datetime(2026, 12, 29, 11, 55, 0)
        ctrl_at = SmoothMotionController()
        tr_before = make_red_train(
            lat=s_cermak.lat + (s_sox.lat - s_cermak.lat) * 0.90,
            lon=s_cermak.lon + (s_sox.lon - s_cermak.lon) * 0.90,
            next_sid="40190", prdt=t_hold_chk, arr_t=t_hold_chk + timedelta(seconds=10),
            heading=180.0, run_number="801",
        )
        ctrl_at.sync_trains([tr_before], t_hold_chk)
        for i in range(150):
            ctrl_at.step_all(0.2, t_hold_chk + timedelta(seconds=i * 0.2))
        tr_exactly_at = make_red_train(
            lat=s_sox.lat, lon=s_sox.lon, next_sid="41230",
            prdt=t_hold_chk + timedelta(seconds=30), arr_t=t_hold_chk + timedelta(seconds=105),
            heading=180.0, run_number="801",
        )
        ctrl_at.sync_trains([tr_exactly_at], t_hold_chk + timedelta(seconds=30))
        self.assertEqual(ctrl_at.get_state("red:801").gate_station_id, "40190")
        res_at = ctrl_at.step_all(0.2, t_hold_chk + timedelta(seconds=30.2))["red:801"]
        self.assertEqual(res_at.holding_station_id, "40190")
        self.assertAlmostEqual(res_at.speed_mph, 0.0, places=3)

        tr_past = make_red_train(
            lat=s_sox.lat + (s_47th.lat - s_sox.lat) * 0.05,
            lon=s_sox.lon + (s_47th.lon - s_sox.lon) * 0.05,
            next_sid="41230", prdt=t_hold_chk + timedelta(seconds=40),
            arr_t=t_hold_chk + timedelta(seconds=115), heading=180.0, run_number="801",
        )
        ctrl_at.sync_trains([tr_past], t_hold_chk + timedelta(seconds=40))
        self.assertEqual(ctrl_at.get_state("red:801").gate_station_id, "41230")

        now = datetime(2026, 12, 29, 12, 0, 0)
        ctrl = SmoothMotionController()
        lead_tr = make_red_train(
            lat=s_cermak.lat + (s_sox.lat - s_cermak.lat) * 0.90,
            lon=s_cermak.lon + (s_sox.lon - s_cermak.lon) * 0.90,
            next_sid="41230", prdt=now, arr_t=now + timedelta(seconds=10),
            heading=180.0, run_number="801",
        )
        chaser_start = make_red_train(
            lat=s_cermak.lat + (s_sox.lat - s_cermak.lat) * 0.72,
            lon=s_cermak.lon + (s_sox.lon - s_cermak.lon) * 0.72,
            next_sid="40190", prdt=now, arr_t=now + timedelta(seconds=60),
            heading=180.0, run_number="802",
        )
        ctrl.sync_trains([lead_tr, chaser_start], now)

        for i in range(60):
            ctrl.step_all(0.2, now + timedelta(seconds=i * 0.2))
        self.assertLessEqual(ctrl.get_state("red:801").s_miles, sox_s + STATION_STOP_EPS_MILES)

        t1 = now + timedelta(seconds=15)
        chaser_mid = make_red_train(
            lat=s_cermak.lat + (s_sox.lat - s_cermak.lat) * 0.98,
            lon=s_cermak.lon + (s_sox.lon - s_cermak.lon) * 0.98,
            next_sid="40190", prdt=t1, arr_t=t1 + timedelta(seconds=5),
            heading=180.0, run_number="802",
        )
        ctrl.sync_trains([lead_tr, chaser_mid], t1)
        for i in range(60):
            ctrl.step_all(0.2, t1 + timedelta(seconds=i * 0.2))
        self.assertLessEqual(ctrl.get_state("red:801").s_miles, sox_s + STATION_STOP_EPS_MILES)

        t2 = now + timedelta(seconds=30)
        chaser_past = make_red_train(
            lat=s_sox.lat + (s_47th.lat - s_sox.lat) * 0.22,
            lon=s_sox.lon + (s_47th.lon - s_sox.lon) * 0.22,
            next_sid="41230", prdt=t2, arr_t=t2 + timedelta(seconds=80),
            heading=180.0, run_number="802",
        )
        ctrl.sync_trains([lead_tr, chaser_past], t2)
        for i in range(300):
            ctrl.step_all(0.2, t2 + timedelta(seconds=i * 0.2))
            st_l = ctrl.get_state("red:801")
            st_c = ctrl.get_state("red:802")
            if st_l.s_miles > sox_s + STATION_STOP_EPS_MILES:
                self.assertLessEqual(
                    st_l.s_miles - st_c.s_miles,
                    LEAD_PASS_BUFFER_MILES + STATION_STOP_EPS_MILES,
                )

        st_lead_after = ctrl.get_state("red:801")
        st_chaser_after = ctrl.get_state("red:802")
        self.assertGreater(st_lead_after.s_miles, sox_s + 0.02)
        self.assertLessEqual(
            st_lead_after.s_miles - st_chaser_after.s_miles,
            LEAD_PASS_BUFFER_MILES + STATION_STOP_EPS_MILES,
        )

        t3 = now + timedelta(seconds=90)
        lead_moved = make_red_train(
            lat=s_sox.lat + (s_47th.lat - s_sox.lat) * 0.30,
            lon=s_sox.lon + (s_47th.lon - s_sox.lon) * 0.30,
            next_sid="41230", prdt=t3, arr_t=t3 + timedelta(seconds=70),
            heading=180.0, run_number="801",
        )
        ctrl.sync_trains([lead_moved, chaser_past], t3)
        self.assertEqual(ctrl.get_state("red:801").active_pushers, set())
        self.assertIsNone(ctrl.get_state("red:801").push_limit_s_miles)

    def test_step_all_snapshot_isolation_movement_now_and_deterministic_chain(self) -> None:
        s_cermak = STATION_BY_ID["41000"]
        s_sox = STATION_BY_ID["40190"]
        s_47th = STATION_BY_ID["41230"]
        t_client = datetime(2026, 12, 29, 12, 0, 0)
        t_server = t_client - timedelta(seconds=12)

        # movement_now stamps movement ledger in the same clock domain as MovementTracker
        ctrl = SmoothMotionController()
        tr = make_red_train(
            lat=s_cermak.lat + (s_sox.lat - s_cermak.lat) * 0.25,
            lon=s_cermak.lon + (s_sox.lon - s_cermak.lon) * 0.25,
            next_sid="40190",
            prdt=t_server,
            arr_t=t_client + timedelta(seconds=60),
            heading=180.0,
        )
        ctrl.sync_trains([tr], t_client, movement_now=t_server)
        self.assertEqual(ctrl.get_state("red:801").last_moved_at.replace(tzinfo=None), t_server)

        # step_all returns an isolated copy (mutating returned dict never alters controller state)
        frame = ctrl.step_all(0.2, t_client + timedelta(seconds=0.2))
        self.assertIn("red:801", frame)
        frame.clear()
        self.assertIsNotNone(ctrl.get_result("red:801"))
        frame_zero = ctrl.step_all(0.0, t_client + timedelta(seconds=0.2))
        frame_zero.clear()
        self.assertIsNotNone(ctrl.get_result("red:801"))

        # 3-train chained pushing produces identical results regardless of input train ordering
        def run_chain(reverse_input: bool) -> dict:
            c = SmoothMotionController()
            t0 = datetime(2026, 12, 29, 12, 0, 0)
            a0 = make_red_train(
                s_cermak.lat + (s_sox.lat - s_cermak.lat) * 0.94,
                s_cermak.lon + (s_sox.lon - s_cermak.lon) * 0.94,
                "40190", t0, t0 + timedelta(seconds=5), heading=180.0, run_number="801",
            )
            b0 = make_red_train(
                s_cermak.lat + (s_sox.lat - s_cermak.lat) * 0.88,
                s_cermak.lon + (s_sox.lon - s_cermak.lon) * 0.88,
                "40190", t0, t0 + timedelta(seconds=10), heading=180.0, run_number="802",
            )
            c0 = make_red_train(
                s_cermak.lat + (s_sox.lat - s_cermak.lat) * 0.78,
                s_cermak.lon + (s_sox.lon - s_cermak.lon) * 0.78,
                "40190", t0, t0 + timedelta(seconds=15), heading=180.0, run_number="803",
            )
            batch0 = [c0, b0, a0] if reverse_input else [a0, b0, c0]
            c.sync_trains(batch0, t0)
            for i in range(40):
                c.step_all(0.2, t0 + timedelta(seconds=(i + 1) * 0.2))

            t1 = t0 + timedelta(seconds=12)
            b1 = make_red_train(
                s_cermak.lat + (s_sox.lat - s_cermak.lat) * 0.92,
                s_cermak.lon + (s_sox.lon - s_cermak.lon) * 0.92,
                "40190", t1, t1 + timedelta(seconds=6), heading=180.0, run_number="802",
            )
            c1 = make_red_train(
                s_sox.lat + (s_47th.lat - s_sox.lat) * 0.12,
                s_sox.lon + (s_47th.lon - s_sox.lon) * 0.12,
                "41230", t1, t1 + timedelta(seconds=60), heading=180.0, run_number="803",
            )
            t2 = t0 + timedelta(seconds=22)
            c2 = make_red_train(
                s_sox.lat + (s_47th.lat - s_sox.lat) * 0.20,
                s_sox.lon + (s_47th.lon - s_sox.lon) * 0.20,
                "41230", t2, t2 + timedelta(seconds=50), heading=180.0, run_number="803",
            )
            c.sync_trains([c1, b1, a0] if reverse_input else [a0, b1, c1], t1)
            c.sync_trains([c2, b1, a0] if reverse_input else [a0, b1, c2], t2)
            for i in range(50):
                c.step_all(0.2, t2 + timedelta(seconds=(i + 1) * 0.2))
            return {k: round(c.get_state(k).s_miles, 6) for k in ("red:801", "red:802", "red:803")}

        self.assertEqual(run_chain(False), run_chain(True))

    def test_doubled_accel_decel_and_two_station_warp_catch(self) -> None:
        self.assertAlmostEqual(MAX_ACCEL_MPH_PER_SEC, 5.6, places=4)
        self.assertAlmostEqual(SMOOTH_WARP_STATIONS_GAP, 2.0, places=4)

        geom = TRACK_GEOMETRIES[("red", 0)]
        # Red Line North Main stations (~0.3-0.5 mi apart):
        # Addison (idx 10) -> Belmont (11) -> Fullerton (12) -> North/Clybourn (13) -> Clark/Division (14)
        idx_add = geom.station_ids.index("41420")  # Addison
        s_add = STATION_BY_ID[geom.station_ids[idx_add]]
        s_bel = STATION_BY_ID[geom.station_ids[idx_add + 1]]
        s_ful = STATION_BY_ID[geom.station_ids[idx_add + 2]]
        s_nc = STATION_BY_ID[geom.station_ids[idx_add + 3]]

        now = datetime(2026, 12, 29, 13, 0, 0)
        ctrl = SmoothMotionController()
        tr_start = make_red_train(
            s_add.lat + (s_bel.lat - s_add.lat) * 0.20,
            s_add.lon + (s_bel.lon - s_add.lon) * 0.20,
            geom.station_ids[idx_add + 1],
            now, now + timedelta(seconds=60), heading=180.0, run_number="801",
        )
        ctrl.sync_trains([tr_start], now)
        st = ctrl.get_state("red:801")
        st.speed_mps = 0.0

        # Doubled linear acceleration (~5.6 mph/s): 0.25s from rest reaches ~1.4 mph
        r_acc = ctrl.step_all(0.25, now + timedelta(seconds=0.25))["red:801"]
        self.assertAlmostEqual(r_acc.speed_mph, 5.6 * 0.25, places=2)

        # Doubled linear deceleration (~5.6 mph/s): stopping from > +0.25 mi ahead brakes at 5.6 mph/s
        st.s_miles = st.verified_s_miles + 0.30
        st.gate_s_miles = st.s_miles + 0.50
        st.speed_mps = 22.4 / 3600.0
        r_dec = ctrl.step_all(0.25, now + timedelta(seconds=0.50))["red:801"]
        self.assertAlmostEqual(r_dec.speed_mph, 22.4 - 5.6 * 0.25, places=2)

        # Moving < 2 stations away (1 station: Addison -> Belmont) does NOT warp
        st.s_miles = geom.station_s[idx_add]
        st.verified_s_miles = geom.station_s[idx_add]
        t1 = now + timedelta(seconds=10)
        tr_1_sta = make_red_train(
            s_bel.lat, s_bel.lon, geom.station_ids[idx_add + 2],
            t1, t1 + timedelta(seconds=60), heading=180.0, run_number="801",
        )
        ctrl.sync_trains([tr_1_sta], t1)
        self.assertAlmostEqual(ctrl.get_state("red:801").s_miles, geom.station_s[idx_add], places=3)

        # Moving >= 2 stations away (Addison -> Fullerton = 2 stations) WARPS immediately to last location
        t2 = now + timedelta(seconds=20)
        tr_2_sta = make_red_train(
            s_ful.lat, s_ful.lon, geom.station_ids[idx_add + 3],
            t2, t2 + timedelta(seconds=60), heading=180.0, run_number="801",
        )
        ctrl.sync_trains([tr_2_sta], t2)
        self.assertAlmostEqual(ctrl.get_state("red:801").s_miles, geom.station_s[idx_add + 2], places=3)
        self.assertAlmostEqual(ctrl.get_result("red:801").offset_from_true_miles, 0.0, places=3)
        self.assertEqual(ctrl.get_state("red:801").gate_station_id, geom.station_ids[idx_add + 2])

        # Moving >= 2 stations away in step_all (e.g. smooth drifted 2+ stations away from verified_s) also warps back
        st2 = ctrl.get_state("red:801")
        st2.verified_s_miles = geom.station_s[idx_add]
        st2.s_miles = geom.station_s[idx_add + 3]  # North/Clybourn (3 stations ahead of Addison)
        res_warp = ctrl.step_all(0.2, t2 + timedelta(seconds=0.2))["red:801"]
        self.assertAlmostEqual(ctrl.get_state("red:801").s_miles, geom.station_s[idx_add], places=3)
        self.assertAlmostEqual(res_warp.offset_from_true_miles, 0.0, places=3)
        _ = s_nc

    def test_track_segment_geometry_edge_and_station_position_consistency(self) -> None:
        for key in (("red", 0), ("brn", 0)):
            geom = TRACK_GEOMETRIES[key]
            n_edges = len(geom.station_ids) - 1

            # Clamped start & end boundaries match _locate_edge_t
            self.assertEqual(geom._locate_edge_t(-1.0), (0, 0.0))
            self.assertEqual(geom._locate_edge_t(0.0), (0, 0.0))
            self.assertEqual(geom.station_position(-1.0), 0.0)
            self.assertEqual(geom._locate_edge_t(geom.total_miles + 5.0), (n_edges - 1, 1.0))
            self.assertAlmostEqual(geom.station_position(geom.total_miles + 5.0), float(n_edges), places=9)

            # Station positions & interior midpoints match _locate_edge_t and flip 180 deg with dir_sign
            for i in range(n_edges):
                s_sta = geom.station_s[i]
                e_sta, t_sta = geom._locate_edge_t(s_sta)
                self.assertEqual(e_sta, i)
                self.assertAlmostEqual(t_sta, 0.0, places=9)
                self.assertAlmostEqual(geom.station_position(s_sta), float(i), places=9)

                s_mid = 0.5 * (geom.station_s[i] + geom.station_s[i + 1])
                e_mid, t_mid = geom._locate_edge_t(s_mid)
                self.assertEqual(e_mid, i)
                self.assertAlmostEqual(t_mid, 0.5, places=9)
                self.assertAlmostEqual(geom.station_position(s_mid), i + 0.5, places=9)

                e_fwd, t_fwd, h_fwd = geom.edge_and_t(s_mid, +1)
                e_rev, t_rev, h_rev = geom.edge_and_t(s_mid, -1)
                self.assertEqual((e_fwd, e_rev), (i, i))
                self.assertAlmostEqual(t_fwd, t_mid, places=9)
                self.assertAlmostEqual(t_rev, t_mid, places=9)
                self.assertAlmostEqual(h_fwd, geom.edge_bearings[i], places=6)
                self.assertAlmostEqual(h_rev, (geom.edge_bearings[i] + 180.0) % 360.0, places=6)
