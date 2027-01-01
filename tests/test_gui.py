"""End-to-end Tkinter GUI interaction, rendering, callout, Smooth Mode, Bunching, and race-guard tests."""

from __future__ import annotations

from dataclasses import replace
from datetime import timedelta
import time
import unittest
from typing import List

from backend.cta_api import FetchResult, parse_positions_response
from engine.cta_data import LOOP_ONE_WAY_ARROWS, STATION_BY_ID, get_display_latlon
from engine.cta_labels import MAX_LEADER_REACH_PX, box_overlap_area, segment_intersects_rect
from frontend.cta_map_app import (
    ARROW_SIZE_SCALE,
    COLOR_AGING,
    COLOR_BUNCHING,
    COLOR_DELAYED,
    COLOR_FRESH,
    COLOR_HOLDING,
    COLOR_STALE,
    CTAMapApp,
    HALF_CIRCLE_SIZE_SCALE,
    POLL_SLIDER_MAX_SECONDS,
    POLL_SLIDER_MIN_SECONDS,
    TRAIN_COUNTER_MIN_ZOOM,
    compute_train_radius,
)
from engine.cta_motion import SmoothMotionResult
from backend.cta_simulator import CTATrainSimulator
from backend.cta_time import chicago_now
from tests._helpers import make_red_train


class TestCTAGuiInteractions(unittest.TestCase):
    def test_station_off_mode_hover_pin_persist_clear_and_sidebar_toggle(self) -> None:
        app = CTAMapApp(start_simulated=True)
        try:
            app.attributes("-alpha", 0.0)
            app.geometry("1440x880+0+0")
            app.update()
            app.trains = []
            app._fit_map_to_network()
            app.station_label_mode.set("Off")
            app._on_station_mode_changed()
            c = app.canvas

            def dynamic_texts() -> List[str]:
                return [
                    c.itemcget(i, "text")
                    for i in c.find_withtag("dynamic")
                    if c.type(i) == "text"
                ]

            self.assertEqual(dynamic_texts(), [])
            self.assertEqual(str(app.clear_pins_btn["state"]), "disabled")

            app.hovered_station_id = "40900"
            app._redraw_map()
            self.assertIn("Howard", dynamic_texts())

            app.hovered_station_id = None
            app._redraw_map()
            self.assertEqual(dynamic_texts(), [])

            app.pinned_station_ids.add("40900")
            app._update_clear_pins_button()
            app._redraw_map()
            self.assertIn("Howard", dynamic_texts())
            self.assertEqual(str(app.clear_pins_btn["state"]), "normal")

            app.station_label_mode.set("All")
            app._on_station_mode_changed()
            self.assertIn("40900", app.pinned_station_ids)
            self.assertEqual(str(app.clear_pins_btn["state"]), "disabled")

            app.station_label_mode.set("Off")
            app._on_station_mode_changed()
            self.assertEqual(dynamic_texts(), ["Howard"])
            self.assertEqual(str(app.clear_pins_btn["state"]), "normal")

            app._clear_pinned_stations()
            self.assertEqual(app.pinned_station_ids, set())
            self.assertEqual(dynamic_texts(), [])
            self.assertEqual(str(app.clear_pins_btn["state"]), "disabled")

            self.assertTrue(app.sidebar_visible)
            self.assertEqual(len(app.paned.panes()), 2)
            app._toggle_sidebar()
            self.assertFalse(app.sidebar_visible)
            self.assertEqual(len(app.paned.panes()), 1)
            self.assertIn("\u25C0", app.sidebar_tab_btn.cget("text"))
            app._toggle_sidebar()
            self.assertTrue(app.sidebar_visible)
            self.assertEqual(len(app.paned.panes()), 2)
            self.assertIn("\u25B6", app.sidebar_tab_btn.cget("text"))
        finally:
            app.destroy()

    def test_sidebar_column_sorting_and_status_colors(self) -> None:
        app = CTAMapApp(start_simulated=True)
        try:
            app.attributes("-alpha", 0.0)
            app.geometry("1440x880+0+0")
            app.update()
            sim = CTATrainSimulator(seed=21)
            app.trains = parse_positions_response(sim.build_ctatt_json()).trains
            self.assertGreater(len(app.trains), 10)

            for col in ("run", "line", "dir", "nearest", "next_sta", "eta", "due", "age"):
                app._sort_by_column(col)
                self.assertEqual(app._sort_column, col)
                self.assertFalse(app._sort_reverse)
                self.assertIn("\u25B2", app.train_tree.heading(col, "text"))

                app._sort_by_column(col)
                self.assertTrue(app._sort_reverse)
                self.assertIn("\u25BC", app.train_tree.heading(col, "text"))

            app._sort_column = "run"
            app._sort_reverse = False
            app._refresh_sidebar()
            runs = [int(app.train_tree.item(iid, "values")[0]) for iid in app.train_tree.get_children()]
            self.assertEqual(runs, sorted(runs))

            self.assertEqual(str(app.train_tree.tag_configure("fresh", "foreground")), COLOR_FRESH)
            self.assertEqual(str(app.train_tree.tag_configure("aging", "foreground")), COLOR_AGING)
            self.assertEqual(str(app.train_tree.tag_configure("stale", "foreground")), COLOR_STALE)
            self.assertEqual(str(app.train_tree.tag_configure("delayed", "foreground")), COLOR_DELAYED)
            self.assertEqual(str(app.train_tree.tag_configure("due", "foreground")), "")
        finally:
            app.destroy()

    def test_overlapping_same_line_trains_render_right_side_half_circles(self) -> None:
        app = CTAMapApp(start_simulated=True)
        try:
            app.attributes("-alpha", 0.0)
            app.geometry("1440x880+0+0")
            app.update()
            sim = CTATrainSimulator(seed=5)
            base_red = next(t for t in parse_positions_response(sim.build_ctatt_json()).trains if t.route_code == "red")
            nb = replace(base_red, run_number="801", lat=41.8807, lon=-87.6278, heading=0.0, track_heading=0.0, is_delayed=False)
            sb = replace(base_red, run_number="802", lat=41.8807, lon=-87.6278, heading=180.0, track_heading=180.0, is_delayed=False)
            app.trains = [nb, sb]
            app.selected_train_key = None
            app.hovered_train_key = None
            app._redraw_map()
            arcs = [i for i in app.canvas.find_withtag("dynamic") if app.canvas.type(i) == "arc"]
            self.assertEqual(len(arcs), 2)
            expected_half_r = compute_train_radius(app._last_line_width) * HALF_CIRCLE_SIZE_SCALE
            self.assertEqual(HALF_CIRCLE_SIZE_SCALE, 1.50)
            for arc_id in arcs:
                x0, y0, x1, y1 = app.canvas.coords(arc_id)
                self.assertAlmostEqual((x1 - x0) * 0.5, expected_half_r, places=2)
                self.assertAlmostEqual((y1 - y0) * 0.5, expected_half_r, places=2)
        finally:
            app.destroy()

    def test_loop_arrows_and_transfer_links_render_when_zoomed(self) -> None:
        app = CTAMapApp(start_simulated=True)
        try:
            app.attributes("-alpha", 0.0)
            app.geometry("1440x880+0+0")
            app.update()

            app._fit_map_to_network()
            self.assertEqual(len(app.canvas.find_withtag("loop_direction_arrow")), 0)

            app._focus_loop()
            arrows = app.canvas.find_withtag("loop_direction_arrow")
            self.assertGreaterEqual(len(arrows), sum(len(v) for v in LOOP_ONE_WAY_ARROWS.values()))
            links = app.canvas.find_withtag("loop_transfer_link")
            self.assertEqual(len(links), 2)

            app.visible_lines["red"].set(False)
            app._redraw_map(force_static=True)
            self.assertEqual(len(app.canvas.find_withtag("loop_transfer_link")), 0)
        finally:
            app.destroy()

    def test_rendered_station_labels_zero_overlap_drag_pan_and_collapsed_sidebar(self) -> None:
        geo_labels = {
            "LAKE MICHIGAN", "CHICAGO", "EVANSTON", "SKOKIE",
            "OAK PARK", "O'HARE", "MIDWAY", "LOOP",
        }
        app = CTAMapApp(start_simulated=True)
        try:
            app.attributes("-alpha", 0.0)
            app.geometry("1440x880+0+0")
            app.update()

            for view_name, setup_fn, sta_mode, min_labels in (
                ("Default/Auto", app._fit_map_to_network, "Auto", 8),
                ("Default/All", app._fit_map_to_network, "All", 60),
                ("Loop/Auto", app._focus_loop, "Auto", 20),
                ("Loop/All", app._focus_loop, "All", 20),
            ):
                setup_fn()
                app.station_label_mode.set(sta_mode)
                app._redraw_map()
                c = app.canvas

                tracks = []
                for polys in app._last_screen_polylines.values():
                    for poly in polys:
                        for i in range(len(poly) - 1):
                            tracks.append((poly[i], poly[i + 1]))

                labels = []
                for item in c.find_all():
                    if c.type(item) == "text":
                        txt = c.itemcget(item, "text")
                        if txt in geo_labels:
                            continue
                        bb = c.bbox(item)
                        if bb:
                            labels.append((txt, bb))

                self.assertGreaterEqual(len(labels), min_labels, f"{view_name} placed too few labels")
                for i in range(len(labels)):
                    for j in range(i + 1, len(labels)):
                        self.assertEqual(box_overlap_area(labels[i][1], labels[j][1]), 0.0)
                for txt, bb in labels:
                    for p1, p2 in tracks:
                        self.assertFalse(segment_intersects_rect(p1, p2, bb, pad=1.5), f"{view_name}: {txt!r}")

                for item in c.find_withtag("static"):
                    if c.type(item) == "line" and str(c.itemcget(item, "fill")).upper() == "#94A3B8":
                        co = c.coords(item)
                        if len(co) >= 4:
                            ldr_len = ((co[2] - co[0]) ** 2 + (co[3] - co[1]) ** 2) ** 0.5
                            self.assertLessEqual(ldr_len, MAX_LEADER_REACH_PX + 1.0)

            sim = CTATrainSimulator(seed=3)
            app.trains = parse_positions_response(sim.build_ctatt_json()).trains
            app._train_seg_cache.clear()
            app._fit_map_to_network()
            self.assertEqual(len(app._train_seg_cache), len(app.trains))

            class _Ev:
                def __init__(self, x: int, y: int) -> None:
                    self.x, self.y = x, y

            key_before = app._static_layer_key
            app._on_mouse_down(_Ev(300, 300))
            app._on_mouse_drag(_Ev(340, 320))
            self.assertEqual(app._static_layer_key, key_before)
            app._on_mouse_up(_Ev(340, 320))
            self.assertNotEqual(app._static_layer_key, key_before)

            app._refresh_sidebar()
            self.assertGreater(len(app.train_tree.get_children()), 0)
            app._toggle_sidebar()
            prev_children = app.train_tree.get_children()
            app.trains = []
            app._refresh_sidebar()
            self.assertEqual(app.train_tree.get_children(), prev_children)
            app._toggle_sidebar()
            self.assertEqual(len(app.train_tree.get_children()), 0)
        finally:
            app.destroy()

    def test_train_counter_zoom_gate_callout_avoidance_and_smooth_holding_ring(self) -> None:
        app = CTAMapApp(start_simulated=True)
        try:
            app.attributes("-alpha", 0.0)
            app.geometry("1440x880+0+0")
            app.update()
            deadline = time.monotonic() + 3.0
            while not app.trains and time.monotonic() < deadline:
                app._drain_results()
                app.update()
                time.sleep(0.05)

            app.station_label_mode.set("Off")
            app.selected_train_key = None
            app.hovered_train_key = None

            app._fit_map_to_network()
            self.assertLess(app.zoom, TRAIN_COUNTER_MIN_ZOOM)
            app._redraw_map()
            c = app.canvas
            geo_set = {"LAKE MICHIGAN", "CHICAGO", "EVANSTON", "SKOKIE", "OAK PARK", "O'HARE", "MIDWAY", "LOOP"}
            low_zoom_texts = [c.itemcget(i, "text") for i in c.find_all() if c.type(i) == "text" and c.itemcget(i, "text") not in geo_set]
            self.assertEqual(low_zoom_texts, [])

            app._focus_loop()
            self.assertGreaterEqual(app.zoom, TRAIN_COUNTER_MIN_ZOOM)
            app._redraw_map()
            loop_texts = [c.itemcget(i, "text") for i in c.find_all() if c.type(i) == "text" and c.itemcget(i, "text") not in geo_set]
            self.assertGreater(len(loop_texts), 0)
            for txt in loop_texts:
                self.assertNotIn("\n", txt)
                self.assertTrue(txt.isdigit() or txt.endswith("m"))

            # Toggle Smooth Mode ON -> callout avoids visuals & shows Δ vs true; holding ring appears
            app.station_label_mode.set("All")
            app._fit_map_to_network()
            app._toggle_smooth_mode()
            self.assertTrue(app.smooth_mode)
            self.assertEqual(app.smooth_btn.cget("text"), "Smooth: On")

            t_cur = chicago_now()
            for _ in range(12):
                t_cur += timedelta(seconds=0.1)
                app._smooth_results = dict(app._motion_ctrl.step_all(0.1, t_cur))

            target = app.trains[0]
            app.selected_train_key = app._train_key(target)
            app._redraw_map()
            app._update_detail_card()

            callouts = list(c.find_withtag("train_callout"))
            self.assertEqual(len(callouts), 1)
            cb = tuple(float(v) for v in c.coords(callouts[0]))
            self.assertGreaterEqual(cb[0], 0.0)
            self.assertGreaterEqual(cb[1], 0.0)
            self.assertLessEqual(cb[2], c.winfo_width())
            self.assertLessEqual(cb[3], c.winfo_height())
            for vb in app._static_visual_boxes:
                self.assertEqual(box_overlap_area(cb, vb), 0.0)
            for p1, p2 in app._static_track_segs_by_route.get(target.route_code, ()):
                self.assertFalse(segment_intersects_rect(p1, p2, cb, pad=3.5))

            callout_txt = c.itemcget(c.find_withtag("train_callout_text")[0], "text")
            self.assertIn("Dir: [", callout_txt)
            self.assertIn("Prediction Time:", callout_txt)
            self.assertIn("Last Moved:", callout_txt)
            self.assertRegex(callout_txt, r"Δ [+-]\d+\.\d{2} mi vs true")
            self.assertRegex(app.detail_text.cget("text"), r"Δ vs true: [+-]\d+\.\d{2} mi")

            for _ in range(400):
                t_cur += timedelta(seconds=0.25)
                app._smooth_results = dict(app._motion_ctrl.step_all(0.25, t_cur))
            app._redraw_map()
            amber_rings = [
                i for i in c.find_withtag("dynamic")
                if c.type(i) in ("oval", "arc")
                and str(c.itemcget(i, "outline")).upper() == COLOR_HOLDING.upper()
            ]
            self.assertGreater(len(amber_rings), 0)

            # Smooth Mode state persists across Smooth -> Realtime -> Smooth switches (no reset/recalc)
            target_key = app._train_key(target)
            saved_state = app._motion_ctrl.get_state(target_key)
            saved_s_before_off = saved_state.s_miles
            saved_speed_before_off = saved_state.speed_mps
            saved_result_count = len(app._smooth_results)

            app._toggle_smooth_mode()
            self.assertFalse(app.smooth_mode)
            self.assertEqual(len(app._smooth_results), saved_result_count)
            self.assertIs(app._motion_ctrl.get_state(target_key), saved_state)
            # In Realtime mode, holding rings are hidden on the map even though Smooth state persists
            amber_rings_realtime = [
                i for i in c.find_withtag("dynamic")
                if c.type(i) in ("oval", "arc")
                and str(c.itemcget(i, "outline")).upper() == COLOR_HOLDING.upper()
            ]
            self.assertEqual(len(amber_rings_realtime), 0)

            app._last_anim_mono = time.monotonic()
            app._toggle_smooth_mode()
            self.assertTrue(app.smooth_mode)
            self.assertIs(app._motion_ctrl.get_state(target_key), saved_state)
            self.assertAlmostEqual(app._motion_ctrl.get_state(target_key).s_miles, saved_s_before_off, places=4)
            self.assertAlmostEqual(app._motion_ctrl.get_state(target_key).speed_mps, saved_speed_before_off, places=4)
        finally:
            app.destroy()

    def test_movement_timestamps_due_column_gyr_arrows_and_bunching_gui(self) -> None:
        app = CTAMapApp(start_simulated=True)
        try:
            app.attributes("-alpha", 0.0)
            app.geometry("1440x880+0+0")
            app.station_label_mode.set("Off")
            app.update()

            s_sox = STATION_BY_ID["40190"]
            s_47th = STATION_BY_ID["41230"]
            now_real = chicago_now()

            tr_fresh_moved = make_red_train(
                s_sox.lat + 0.01, s_sox.lon, "41230",
                prdt=now_real - timedelta(seconds=100), arr_t=now_real + timedelta(seconds=120),
                run_number="805",
            )
            tr_stale_due = make_red_train(
                s_sox.lat - 0.002, s_sox.lon, "41230",
                prdt=now_real - timedelta(seconds=3), arr_t=now_real + timedelta(seconds=12),
                is_app=True, run_number="801",
            )
            app.trains = [tr_stale_due, tr_fresh_moved]
            app.last_response_ts = now_real
            app._train_movement = {
                "red:801": (tr_stale_due.lat, tr_stale_due.lon, now_real - timedelta(seconds=95)),
                "red:805": (tr_fresh_moved.lat, tr_fresh_moved.lon, now_real - timedelta(seconds=8)),
            }

            app.selected_train_key = "red:801"
            app._update_detail_card()
            detail = app.detail_text.cget("text")
            self.assertIn("Prediction Time (prdt):", detail)
            self.assertIn("Last Moved (lat/lon):", detail)
            self.assertIn("API Feed (tmst):", detail)

            app._sort_column = "due"
            app._sort_reverse = False
            app._refresh_sidebar()
            self.assertEqual(list(app.train_tree.get_children()), ["red:801", "red:805"])
            row_vals = app.train_tree.item("red:801", "values")
            self.assertEqual(row_vals[4], "47th (Red)")
            self.assertIn("Due", row_vals[5])
            self.assertEqual(row_vals[6], "Due")
            self.assertEqual(app.train_tree.item("red:801", "tags"), ("stale",))
            self.assertEqual(app.train_tree.item("red:805", "tags"), ("fresh",))

            # Direction arrows use G/Y/R strictly from last-moved age (full & half circles)
            self.assertEqual(ARROW_SIZE_SCALE, 1.50)
            app.selected_train_key = None
            app.center_lat = tr_stale_due.lat
            app.center_lon = tr_stale_due.lon
            app.zoom = 6.0
            for moved_sec, expected_color, is_half in (
                (10, COLOR_FRESH, False),
                (60, COLOR_AGING, False),
                (95, COLOR_STALE, True),
            ):
                app.trains = [tr_stale_due] if not is_half else [tr_stale_due, replace(tr_stale_due, run_number="809")]
                app._train_movement = {
                    "red:801": (tr_stale_due.lat, tr_stale_due.lon, now_real - timedelta(seconds=moved_sec)),
                    "red:809": (tr_stale_due.lat, tr_stale_due.lon, now_real - timedelta(seconds=moved_sec)),
                }
                app._redraw_map()
                arrow_ids = list(app.canvas.find_withtag("train_arrow"))
                self.assertEqual(len(arrow_ids), 2 if is_half else 1)
                for aid in arrow_ids:
                    self.assertEqual(str(app.canvas.itemcget(aid, "fill")), expected_color)

            # Bunching highlight, pointer arrow, layering, toggle, and Bunching Log click-to-jump
            t_a = make_red_train(
                s_sox.lat + (s_47th.lat - s_sox.lat) * 0.25,
                s_sox.lon + (s_47th.lon - s_sox.lon) * 0.25,
                "41230", now_real, now_real + timedelta(seconds=90), heading=180.0, run_number="801",
            )
            t_b = make_red_train(
                s_sox.lat + (s_47th.lat - s_sox.lat) * 0.65,
                s_sox.lon + (s_47th.lon - s_sox.lon) * 0.65,
                "41230", now_real, now_real + timedelta(seconds=40), heading=180.0, run_number="802",
            )
            app.trains = [t_a, t_b]
            app._update_bunching_state(app.trains)
            app._redraw_map()

            hl = list(app.canvas.find_withtag("bunching_highlight"))
            self.assertGreaterEqual(len(hl), 4)
            self.assertIn(COLOR_BUNCHING.upper(), [str(app.canvas.itemcget(i, "fill")).upper() for i in hl])
            arrows = list(app.canvas.find_withtag("bunching_arrow"))
            self.assertEqual(len(arrows), 1)

            all_ids = list(app.canvas.find_all())
            station_nodes = list(app.canvas.find_withtag("station_node"))
            self.assertLess(max(all_ids.index(i) for i in hl), min(all_ids.index(i) for i in station_nodes))
            self.assertGreater(all_ids.index(arrows[0]), max(all_ids.index(i) for i in station_nodes))

            # Smooth Mode offsets do NOT alter real-GPS bunching state
            dir_edge = ("red", "40190", "41230")
            pair_key = ("red:802", "red:801")
            app.smooth_mode = True
            app._smooth_results = {
                "red:801": SmoothMotionResult(0, 26, 0.5, 180.0, 30.0, "Cruising", None, None),
                "red:802": SmoothMotionResult(0, 27, 0.5, 180.0, 30.0, "Cruising", None, None),
            }
            app._update_bunching_state([t_a, t_b])
            self.assertIn(dir_edge, app._active_bunched_edges)
            app.smooth_mode = False
            app._smooth_results = {}

            app._toggle_bunching()
            self.assertEqual(len(app.canvas.find_withtag("bunching_highlight")), 0)
            app._toggle_bunching()
            self.assertGreaterEqual(len(app.canvas.find_withtag("bunching_highlight")), 4)

            app._open_bunching_log()
            self.assertEqual(list(app._bunching_edge_tree.get_children()), ["red|40190|41230"])
            self.assertEqual(list(app._bunching_train_tree.get_children()), ["red:802|red:801"])

            app.zoom = 1.0
            app.visible_lines["red"].set(False)
            app._focus_bunched_edge(dir_edge)
            self.assertTrue(app.visible_lines["red"].get())
            self.assertGreaterEqual(app.zoom, 4.5)
            la, lo = get_display_latlon("40190")
            lb, lob = get_display_latlon("41230")
            self.assertAlmostEqual(app.center_lat, (la + lb) * 0.5, places=4)
            self.assertAlmostEqual(app.center_lon, (lo + lob) * 0.5, places=4)

            app.zoom = 1.0
            app.selected_train_key = None
            app._focus_train_pair(pair_key)
            self.assertEqual(app.selected_train_key, "red:802")
            self.assertGreaterEqual(app.zoom, 4.5)
        finally:
            app.destroy()

    def test_mode_switch_discards_stale_in_flight_poll_results(self) -> None:
        app = CTAMapApp(start_simulated=True)
        try:
            app.update_idletasks()
            old_gen = app._mode_generation
            app._in_flight_generation = old_gen

            # User switches mode while an older background poll is still in flight
            app._toggle_mode()
            self.assertEqual(app._mode_generation, old_gen + 1)
            self.assertEqual(app.trains, [])
            self.assertFalse(app._fetch_in_flight)

            # Stale result from old_gen lands in _result_queue -> MUST be silently discarded
            sim = CTATrainSimulator(seed=11)
            stale_trains = parse_positions_response(sim.build_ctatt_json()).trains
            stale_res = FetchResult(
                response_timestamp=chicago_now(),
                trains=stale_trains,
                raw_url_redacted="redacted",
            )
            app._result_queue.put((old_gen, "ok", stale_res))
            did_redraw = app._drain_results()
            self.assertFalse(did_redraw)
            self.assertEqual(app.trains, [])
            self.assertEqual(app._train_movement, {})

            # Fresh result matching current generation IS accepted cleanly
            app._result_queue.put((app._mode_generation, "ok", stale_res))
            app._drain_results()
            self.assertEqual(len(app.trains), len(stale_trains))

            # Switching mode again clears last_response_ts
            self.assertIsNotNone(app.last_response_ts)
            app._toggle_mode()
            self.assertIsNone(app.last_response_ts)
        finally:
            app.destroy()

    def test_hover_callout_precedence_duplicate_sidebar_guard_and_resilient_tick(self) -> None:
        app = CTAMapApp(start_simulated=True)
        try:
            app.attributes("-alpha", 0.0)
            app.geometry("1440x880+0+0")
            app.station_label_mode.set("Off")
            app.update()

            s_sox = STATION_BY_ID["40190"]
            s_47th = STATION_BY_ID["41230"]
            now = chicago_now()
            tr_first = make_red_train(s_sox.lat, s_sox.lon, "41230", now, now + timedelta(seconds=60), run_number="801")
            tr_second = make_red_train(s_47th.lat, s_47th.lon, "41230", now, now + timedelta(seconds=90), run_number="802")

            # Hovering tr_first (earlier in list) MUST override selected tr_second (later in list)
            app.trains = [tr_first, tr_second]
            app.selected_train_key = "red:802"
            app.hovered_train_key = "red:801"
            app._fit_map_to_network()
            callout_txt = app.canvas.itemcget(app.canvas.find_withtag("train_callout_text")[0], "text")
            self.assertIn("Train #801", callout_txt)

            # Duplicate train keys injected into app.trains must not crash sidebar Treeview
            app.trains = [tr_first, tr_first, tr_second]
            app._refresh_sidebar(now=now)
            self.assertEqual(set(app.train_tree.get_children()), {"red:801", "red:802"})
            self.assertIn("(2)", app.sidebar_panel.train_count_lbl.cget("text"))

            # Worker error tuples with exc_info & malformed ok payloads must not crash _drain_results
            gen = app._mode_generation
            try:
                raise RuntimeError("boom")
            except RuntimeError as exc:
                app._result_queue.put((gen, "err", (exc, (type(exc), exc, exc.__traceback__))))
            app._result_queue.put((gen, "ok", "not-a-fetch-result"))
            app._drain_results(now=now)
            self.assertTrue(app.status_is_error)
            self.assertIn("boom", app.status_message)

            # Per-mode fetch lock blocks overlapping worker launches
            self.assertTrue(app._sim_fetch_lock.acquire(blocking=False))
            try:
                app._in_flight_generation = None
                app._trigger_fetch(manual=True)
                self.assertFalse(app._fetch_in_flight)
            finally:
                app._sim_fetch_lock.release()
        finally:
            app.destroy()

    def test_poll_interval_slider_bounds_steps_next_poll_and_rate_limit_floor(self) -> None:
        app = CTAMapApp(start_simulated=True)
        try:
            app.attributes("-alpha", 0.0)
            app.update_idletasks()

            # Slider is strictly 2..10s in 1s increments, starting at default 10s
            self.assertEqual(POLL_SLIDER_MIN_SECONDS, 2)
            self.assertEqual(POLL_SLIDER_MAX_SECONDS, 10)
            self.assertEqual(float(app.poll_slider.cget("from")), 2.0)
            self.assertEqual(float(app.poll_slider.cget("to")), 10.0)
            self.assertEqual(float(app.poll_slider.cget("resolution")), 1.0)
            self.assertEqual(app.poll_interval_var.get(), 10)
            self.assertEqual(app.poll_value_lbl.cget("text"), "10s")

            # Clamping refuses values below 2s (protecting <= 30 tx/min) or above 10s
            self.assertEqual(app.set_poll_interval(0), 2.0)
            self.assertEqual(app.poll_interval_var.get(), 2)
            self.assertEqual(app.poll_value_lbl.cget("text"), "2s")
            self.assertEqual(app.set_poll_interval(25), 10.0)
            self.assertEqual(app.poll_interval_var.get(), 10)
            self.assertEqual(app.poll_value_lbl.cget("text"), "10s")

            # Adjusting slider updates next_poll_at both downward and upward relative to last poll
            now_mono = time.monotonic()
            app._last_poll_started_mono = now_mono - 1.0
            app.next_poll_at = app._last_poll_started_mono + 10.0
            app.set_poll_interval(3)
            self.assertLessEqual(app.next_poll_at - time.monotonic(), 2.2)

            app.set_poll_interval(9)
            self.assertGreaterEqual(app.next_poll_at - time.monotonic(), 7.5)
            self.assertLessEqual(app.next_poll_at - time.monotonic(), 8.2)

            # Active rate-limit backoff floor cannot be bypassed by dragging slider down to 2s
            backoff = time.monotonic() + 25.0
            app._rate_limit_until_mono = backoff
            app.set_poll_interval(2)
            self.assertGreaterEqual(app.next_poll_at, backoff)
        finally:
            app.destroy()

    def test_sidebar_column_auto_width_manual_override_and_reset(self) -> None:
        app = CTAMapApp(start_simulated=True)
        try:
            app.attributes("-alpha", 0.0)
            app.geometry("1440x880+0+0")
            app.update()

            sb = app.sidebar_panel
            self.assertTrue(sb.auto_size_columns)
            self.assertEqual(str(sb.reset_cols_btn["state"]), "disabled")

            now = chicago_now()
            s_sox = STATION_BY_ID["40190"]
            tr_short = make_red_train(s_sox.lat, s_sox.lon, "41230", now, now + timedelta(seconds=20), run_number="801")
            tr_long = replace(
                tr_short,
                run_number="802",
                direction_label="Southbound Express Toward 95th/Dan Ryan Terminal",
                nearest_station_name="Harold Washington Library-State/Van Buren",
            )

            # Auto-size widens columns to fit longer text
            app.trains = [tr_short]
            app._refresh_sidebar(now=now)
            w_dir_short = int(app.train_tree.column("dir", "width"))
            w_near_short = int(app.train_tree.column("nearest", "width"))

            app.trains = [tr_short, tr_long]
            app._refresh_sidebar(now=now)
            w_dir_long = int(app.train_tree.column("dir", "width"))
            w_near_long = int(app.train_tree.column("nearest", "width"))
            self.assertGreater(w_dir_long, w_dir_short + 30)
            self.assertGreater(w_near_long, w_near_short + 30)

            # Simulated manual separator drag disables auto-size and enables Reset Cols button
            sb._dragging_separator = True
            sb._resize_drag_widths = sb._current_column_widths()
            manual_w = 111
            app.train_tree.column("dir", width=manual_w)
            sb._on_tree_drag_motion(None)
            sb._on_tree_button_release(None)

            self.assertFalse(sb.auto_size_columns)
            self.assertEqual(str(sb.reset_cols_btn["state"]), "normal")

            # Subsequent refreshes must preserve the user's manual width
            app._refresh_sidebar(now=now)
            self.assertEqual(int(app.train_tree.column("dir", "width")), manual_w)

            # Clicking Reset Cols restores auto-sizing and re-fits to text width
            sb.reset_cols_btn.invoke()
            self.assertTrue(sb.auto_size_columns)
            self.assertEqual(str(sb.reset_cols_btn["state"]), "disabled")
            self.assertEqual(int(app.train_tree.column("dir", "width")), w_dir_long)
        finally:
            app.destroy()
