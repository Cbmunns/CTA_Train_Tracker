"""End-to-end Tkinter GUI interaction, rendering, callout, Smooth Mode, Bunching, and race-guard tests."""

from __future__ import annotations

from dataclasses import replace
from datetime import timedelta
import time
from tkinter import ttk
import unittest
from unittest import mock
from typing import List

from config import cta_internals_config as icfg
from backend.cta_api import FetchResult, parse_positions_response
from engine.cta_data import ALL_ROUTE_CODES, LINE_TRACKS, LOOP_ONE_WAY_ARROWS, STATION_BY_ID, get_display_latlon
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
from frontend.cta_renderer import RenderState
from frontend.cta_widgets import MAP_KEY_GROUPS, MAP_KEY_ITEMS, pack_key_items_into_rows
from engine.cta_motion import SmoothMotionResult
from backend.cta_simulator import CTATrainSimulator
from backend.cta_time import chicago_now
from tests._helpers import make_red_train


class TestCTAGuiInteractions(unittest.TestCase):
    @staticmethod
    def _freeze_background_polling(app: CTAMapApp) -> None:
        """Stop automatic background polls and drain any in-flight sim result so synthetic trains stay deterministic."""
        app.polling_active = False
        deadline = time.monotonic() + 1.0
        while app._sim_fetch_lock.locked() and time.monotonic() < deadline:
            time.sleep(0.01)
        while not app._result_queue.empty():
            app._result_queue.get_nowait()
        app._in_flight_generation = None

    def test_station_off_mode_hover_pin_persist_clear_and_sidebar_toggle(self) -> None:
        app = CTAMapApp(start_simulated=True)
        try:
            app.attributes("-alpha", 0.0)
            app.geometry("1440x880+0+0")
            app.update()
            self._freeze_background_polling(app)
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
            self._freeze_background_polling(app)
            sim = CTATrainSimulator(seed=21)
            app.trains = parse_positions_response(sim.build_ctatt_json()).trains
            self.assertGreater(len(app.trains), 10)

            self.assertEqual(tuple(app.train_tree["columns"]), ("run", "line", "dir", "nearest", "next_sta", "eta", "age"))
            self.assertNotIn("due", app.train_tree["columns"])

            for col in ("run", "line", "dir", "nearest", "next_sta", "eta", "age"):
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
            self._freeze_background_polling(app)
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
            self._freeze_background_polling(app)
            app.trains = []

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
            self._freeze_background_polling(app)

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

            app._sort_column = "eta"
            app._sort_reverse = False
            app._refresh_sidebar()
            self.assertEqual(list(app.train_tree.get_children()), ["red:801", "red:805"])
            row_vals = app.train_tree.item("red:801", "values")
            self.assertEqual(len(row_vals), 7)
            self.assertEqual(row_vals[4], "47th (Red)")
            self.assertIn("Due", row_vals[5])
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
            self._freeze_background_polling(app)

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
            self._freeze_background_polling(app)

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

    def test_station_click_callout_avoidance_dismiss_and_launch_sidebar_autofit(self) -> None:
        app = CTAMapApp(start_simulated=True)
        try:
            app.attributes("-alpha", 0.0)
            app.geometry("1440x880+0+0")
            app.update()
            self._freeze_background_polling(app)

            # Launch auto-fit sizes sash so all 7 sidebar columns + full map fit cleanly
            sim = CTATrainSimulator(seed=17)
            now = chicago_now()
            app.trains = parse_positions_response(sim.build_ctatt_json()).trains
            app._refresh_sidebar(now=now)
            app._fit_map_to_network()
            app.update()

            col_total = sum(int(app.train_tree.column(c, "width")) for c in app.train_tree["columns"])
            self.assertGreaterEqual(app.sidebar.winfo_width(), col_total)
            self.assertGreaterEqual(app.canvas.winfo_width(), icfg.CANVAS_MIN_WIDTH)

            # Manual sash adjustment is preserved across later refreshes
            manual_sash_x = 820
            app._user_adjusted_sash = True
            app.paned.sash_place(0, manual_sash_x, 0)
            app.update()
            app._auto_fit_sidebar_pane()
            app.update()
            self.assertAlmostEqual(int(app.paned.sash_coord(0)[0]), manual_sash_x, delta=4)

            # Station click popup shows next 3 trains per direction (6 total), avoids labels, all trains & same-color line
            red_seq = LINE_TRACKS["red"][0]
            sox_idx = red_seq.index("40190")
            trains = []
            for offset, run in ((1, "801"), (2, "802"), (3, "803"), (4, "804")):
                st = STATION_BY_ID[red_seq[sox_idx - offset]]
                trains.append(
                    make_red_train(
                        st.lat, st.lon, red_seq[sox_idx - offset + 1],
                        now, now + timedelta(seconds=25 * offset),
                        heading=180.0, run_number=run, tr_dr="5", is_app=(offset == 1),
                    )
                )
            for offset, run in ((1, "811"), (2, "812"), (3, "813"), (4, "814")):
                st = STATION_BY_ID[red_seq[sox_idx + offset]]
                trains.append(
                    replace(
                        make_red_train(
                            st.lat, st.lon, red_seq[sox_idx + offset - 1],
                            now, now + timedelta(seconds=20 * offset),
                            heading=0.0, run_number=run, tr_dr="1", is_app=(offset == 1),
                        ),
                        dest_name="Howard",
                        direction_label="Northbound (Howard)",
                    )
                )
            # Also include a Green Line train nearby to verify ALL trains are avoided
            g_sta = STATION_BY_ID["41120"]
            trains.append(
                replace(
                    make_red_train(g_sta.lat, g_sta.lon, "40510", now, now + timedelta(seconds=60), heading=180.0, run_number="601", tr_dr="5"),
                    route_code="g",
                    line_name="Green Line",
                    dest_name="Ashland/63rd",
                )
            )
            app.trains = trains
            app.station_label_mode.set("All")
            app._fit_map_to_network()
            app.update()

            sox_hit = next(t for t in app.renderer.station_hit_targets if t[0] == "40190")
            sx = int(round((sox_hit[1] + sox_hit[3]) * 0.5))
            sy = int(round((sox_hit[2] + sox_hit[4]) * 0.5))

            class _Ev:
                def __init__(self, x: int, y: int, widget=None) -> None:
                    self.x, self.y, self.widget = x, y, widget

            app._on_mouse_down(_Ev(sx, sy))
            app._on_mouse_up(_Ev(sx, sy))
            self.assertEqual(app.selected_station_id, "40190")

            c = app.canvas
            callouts = list(c.find_withtag("station_callout"))
            self.assertEqual(len(callouts), 1)
            cb = tuple(float(v) for v in c.coords(callouts[0]))
            self.assertGreaterEqual(cb[0], 0.0)
            self.assertGreaterEqual(cb[1], 0.0)
            self.assertLessEqual(cb[2], c.winfo_width())
            self.assertLessEqual(cb[3], c.winfo_height())

            for vb in app._static_visual_boxes:
                self.assertEqual(box_overlap_area(cb, vb), 0.0)
            for _k, tx, ty, tr_r, _tr in app.renderer.train_hit_targets:
                tbox = (tx - tr_r, ty - tr_r, tx + tr_r, ty + tr_r)
                self.assertEqual(box_overlap_area(cb, tbox), 0.0)
            for p1, p2 in app._static_track_segs_by_route.get("red", ()):
                self.assertFalse(segment_intersects_rect(p1, p2, cb, pad=3.5))

            txt = c.itemcget(c.find_withtag("station_callout_text")[0], "text")
            self.assertIn("Sox-35th", txt)
            self.assertIn("#801", txt)
            self.assertIn("#803", txt)
            self.assertNotIn("#804", txt)
            self.assertIn("#811", txt)
            self.assertIn("#813", txt)
            self.assertNotIn("#814", txt)

            # Clicking empty map dismisses popup
            app._on_mouse_down(_Ev(10, 10))
            app._on_mouse_up(_Ev(10, 10))
            self.assertIsNone(app.selected_station_id)
            self.assertEqual(len(c.find_withtag("station_callout")), 0)

            # Re-open, then dismiss via Escape
            app._on_mouse_down(_Ev(sx, sy))
            app._on_mouse_up(_Ev(sx, sy))
            self.assertEqual(len(c.find_withtag("station_callout")), 1)
            app._on_escape_key()
            self.assertIsNone(app.selected_station_id)
            self.assertEqual(len(c.find_withtag("station_callout")), 0)

            # Re-open, then dismiss by clicking away outside the canvas
            app._on_mouse_down(_Ev(sx, sy))
            app._on_mouse_up(_Ev(sx, sy))
            self.assertEqual(len(c.find_withtag("station_callout")), 1)
            app._on_window_click(_Ev(5, 5, widget=app.sidebar))
            self.assertIsNone(app.selected_station_id)
            self.assertEqual(len(c.find_withtag("station_callout")), 0)

            # Clicking a station's text label (not just its node dot) opens its arrival popup
            self.assertGreater(len(app.renderer.station_label_hit_targets), 10)
            lbl_target = next(
                (t for t in app.renderer.station_label_hit_targets if t[0] == "40190"),
                app.renderer.station_label_hit_targets[0],
            )
            lbl_sid = lbl_target[0]
            lx = int(round((lbl_target[1] + lbl_target[3]) * 0.5))
            ly = int(round((lbl_target[2] + lbl_target[4]) * 0.5))
            # Confirm we are clicking the label itself and it resolves to lbl_sid
            self.assertEqual(app.renderer.find_station_at(lx, ly), lbl_sid)
            app._on_mouse_down(_Ev(lx, ly))
            app._on_mouse_up(_Ev(lx, ly))
            self.assertEqual(app.selected_station_id, lbl_sid)
            self.assertEqual(len(c.find_withtag("station_callout")), 1)
            self.assertIn(STATION_BY_ID[lbl_sid].name, c.itemcget(c.find_withtag("station_callout_text")[0], "text"))
            app._on_escape_key()

            # Responsive Map Key dynamically adapts order & row shape across narrow, medium, and wide widths
            key_bar = app.map_key_bar
            widths = key_bar.item_widths
            self.assertEqual(len(widths), len(MAP_KEY_ITEMS))
            self.assertGreater(min(widths), 80)

            layouts = {}
            for test_w in (420, 680, 1280):
                key_bar.reflow_for_width(test_w)
                rows = key_bar.current_rows
                grouped_rows = key_bar.current_grouped_rows
                layouts[test_w] = rows
                flat = [idx for row in rows for idx in row]
                self.assertEqual(sorted(flat), list(range(len(MAP_KEY_ITEMS))))
                inner_budget = test_w - 22 - (0 if key_bar.header_on_top else key_bar._title_width)
                # Every like-kind pair (stations, trains, train rings, station rings) stays paired together
                # whenever the viewport is wide enough to hold that pair.
                all_emitted_groups = [grp for row in grouped_rows for grp in row]
                for expected_grp in MAP_KEY_GROUPS:
                    grp_w = sum(widths[i] for i in expected_grp) + key_bar._ITEM_GAP_PX * max(0, len(expected_grp) - 1)
                    if grp_w <= inner_budget:
                        self.assertIn(expected_grp, all_emitted_groups)
                for row in grouped_rows:
                    row_w = sum(
                        sum(widths[i] for i in grp) + key_bar._ITEM_GAP_PX * max(0, len(grp) - 1)
                        for grp in row
                    ) + key_bar._GROUP_GAP_PX * max(0, len(row) - 1)
                    if len(row) > 1:
                        self.assertLessEqual(row_w, inner_budget)

            self.assertFalse(key_bar.header_on_top)
            self.assertGreater(len(layouts[420]), len(layouts[680]))
            self.assertGreater(len(layouts[680]), len(layouts[1280]))

            # Real pane resize (collapsing sidebar) triggers <Configure> reflow automatically
            app.update()
            rows_with_sidebar = len(key_bar.current_rows)
            app._toggle_sidebar()
            app.update()
            rows_full_width = len(key_bar.current_rows)
            self.assertLess(rows_full_width, rows_with_sidebar)
            app._toggle_sidebar()
            app.update()

            # Pure bin-packer reorders shorter items beside wider items to minimize rows
            packed = pack_key_items_into_rows([120, 180, 210, 110, 190], max_width=340, gap_px=10)
            self.assertEqual(len(packed), 3)
            self.assertEqual(sorted(i for r in packed for i in r), [0, 1, 2, 3, 4])
        finally:
            app.destroy()

    def test_renderer_render_state_legacy_kwargs_and_counter_measure_cache(self) -> None:
        app = CTAMapApp(start_simulated=True)
        try:
            app.attributes("-alpha", 0.0)
            app.geometry("1440x880+0+0")
            app.update()
            self._freeze_background_polling(app)

            s_sox = STATION_BY_ID["40190"]
            now = chicago_now()
            tr = make_red_train(s_sox.lat, s_sox.lon, "41230", now, now + timedelta(seconds=45), run_number="801")
            moved_at = now - timedelta(seconds=12)
            app.viewport.center_lat = s_sox.lat
            app.viewport.center_lon = s_sox.lon
            app.viewport.zoom = 6.0

            state = RenderState(
                visible_routes=ALL_ROUTE_CODES,
                visible_route_set=set(ALL_ROUTE_CODES),
                sta_mode="Off",
                trains=[tr],
                selected_train=None,
                selected_train_key=None,
                hovered_train_key=None,
                hovered_station_id=None,
                pinned_station_ids=set(),
                smooth_mode=False,
                smooth_results={},
                show_bunching=False,
                active_bunched_refs=[],
                seg_match_fn=app._get_cached_seg_match,
                last_moved_fn=lambda _k: moved_at,
                now=now,
            )
            app.renderer.redraw(state)
            dyn_texts = [
                app.canvas.itemcget(i, "text")
                for i in app.canvas.find_withtag("dynamic")
                if app.canvas.type(i) == "text"
            ]
            self.assertEqual(dyn_texts, ["12"])
            self.assertTrue(any(k[0] == "12" for k in app.renderer._counter_measure_cache))

            # Subsequent redraw with same counter & font size hits _counter_measure_cache without Tcl measuring
            with mock.patch.object(app.renderer, "measure_label_text", wraps=app.renderer.measure_label_text) as spy_measure:
                app.renderer.redraw(state)
                spy_measure.assert_not_called()

            # Legacy kwargs compatibility still renders cleanly, while mixing state + kwargs raises TypeError
            app.renderer.redraw(
                visible_routes=ALL_ROUTE_CODES,
                visible_route_set=set(ALL_ROUTE_CODES),
                sta_mode="Off",
                trains=[tr],
                selected_train=None,
                selected_train_key=None,
                hovered_train_key=None,
                hovered_station_id=None,
                pinned_station_ids=set(),
                smooth_mode=False,
                smooth_results={},
                show_bunching=False,
                active_bunched_refs=[],
                seg_match_fn=app._get_cached_seg_match,
                last_moved_fn=lambda _k: moved_at,
                now=now,
            )
            dyn_texts_legacy = [
                app.canvas.itemcget(i, "text")
                for i in app.canvas.find_withtag("dynamic")
                if app.canvas.type(i) == "text"
            ]
            self.assertEqual(dyn_texts_legacy, ["12"])
            with self.assertRaises(TypeError):
                app.renderer.redraw(state, sta_mode="Off")
        finally:
            app.destroy()

    def test_bunching_log_scrollbars_and_sidebar_row_diffing_and_detail_cache(self) -> None:
        app = CTAMapApp(start_simulated=True)
        try:
            app.attributes("-alpha", 0.0)
            app.geometry("1440x880+0+0")
            app.update()
            self._freeze_background_polling(app)

            s_sox = STATION_BY_ID["40190"]
            s_47th = STATION_BY_ID["41230"]
            now = chicago_now()
            t_a = make_red_train(
                s_sox.lat + (s_47th.lat - s_sox.lat) * 0.25,
                s_sox.lon + (s_47th.lon - s_sox.lon) * 0.25,
                "41230", now, now + timedelta(seconds=90), heading=180.0, run_number="801",
            )
            t_b = make_red_train(
                s_sox.lat + (s_47th.lat - s_sox.lat) * 0.65,
                s_sox.lon + (s_47th.lon - s_sox.lon) * 0.65,
                "41230", now, now + timedelta(seconds=40), heading=180.0, run_number="802",
            )

            # BunchingLogWindow exposes wired vertical ttk.Scrollbars on both edge_tree and train_tree
            app.trains = [t_a, t_b]
            app._update_bunching_state(app.trains)
            app._open_bunching_log()
            for tree in (app._bunching_edge_tree, app._bunching_train_tree):
                self.assertIsNotNone(tree)
                self.assertTrue(str(tree.cget("yscrollcommand")))
                scrollbars = [
                    w for w in tree.master.winfo_children()
                    if isinstance(w, ttk.Scrollbar) and str(w.cget("orient")) == "vertical"
                ]
                self.assertEqual(len(scrollbars), 1)
                self.assertTrue(str(scrollbars[0].cget("command")))
                tree.yview_moveto(0.0)

            # ActiveTrainsSidebar._row_cache skips unchanged .item() calls, reorders via .move(), and prunes deleted rows
            app._sort_column = "eta"
            app._sort_reverse = False
            app.movement_tracker.update([t_a, t_b], now)
            app._refresh_sidebar(now=now)
            self.assertEqual(list(app.train_tree.get_children()), ["red:802", "red:801"])
            self.assertEqual(set(app.sidebar_panel._row_cache.keys()), {"red:801", "red:802"})

            with mock.patch.object(app.train_tree, "item", wraps=app.train_tree.item) as spy_item:
                app._refresh_sidebar(now=now)
                spy_item.assert_not_called()

            # Swap arrival order so red:801 moves ahead of red:802; red:802 stays unchanged so only red:801 updates
            t_a_sooner = replace(t_a, arrival_time=now + timedelta(seconds=15))
            app.trains = [t_a_sooner, t_b]
            with (
                mock.patch.object(app.train_tree, "item", wraps=app.train_tree.item) as spy_item,
                mock.patch.object(app.train_tree, "move", wraps=app.train_tree.move) as spy_move,
            ):
                app._refresh_sidebar(now=now)
                self.assertEqual(list(app.train_tree.get_children()), ["red:801", "red:802"])
                self.assertEqual([c.args[0] for c in spy_item.call_args_list], ["red:801"])
                self.assertGreaterEqual(spy_move.call_count, 1)

            # Dropping red:801 removes it from both train_tree and _row_cache
            app.trains = [t_b]
            app._refresh_sidebar(now=now)
            self.assertEqual(list(app.train_tree.get_children()), ["red:802"])
            self.assertEqual(set(app.sidebar_panel._row_cache.keys()), {"red:802"})

            # update_detail_card() caches formatted text and skips redundant label .configure() calls
            app.selected_train_key = "red:802"
            app._update_detail_card(now=now)
            cached_detail = app.sidebar_panel._last_detail_text
            self.assertEqual(cached_detail, app.detail_text.cget("text"))
            with mock.patch.object(app.detail_text, "configure", wraps=app.detail_text.configure) as spy_cfg:
                app._update_detail_card(now=now)
                spy_cfg.assert_not_called()
            with mock.patch.object(app.detail_text, "configure", wraps=app.detail_text.configure) as spy_cfg:
                app._update_detail_card(now=now + timedelta(seconds=5))
                self.assertEqual(spy_cfg.call_count, 1)
                self.assertNotEqual(app.sidebar_panel._last_detail_text, cached_detail)
        finally:
            app.destroy()
