"""Pure Tk-free tests for CTA network topology, corridor lanes, labels, callouts, and marker math."""

from __future__ import annotations

import unittest

from config import cta_config, cta_internals_config
from backend.cta_api import parse_positions_response
from engine.cta_data import (
    ALL_ROUTE_CODES,
    DISPLAY_COORDS,
    GLOBAL_LANE_ORDER,
    LINE_TRACKS,
    LOOP_LABEL_SIDE,
    LOOP_ORDER_INNER_TO_OUTER,
    RoundedPolyline,
    STATIONS_BY_ROUTE,
    STATION_BY_ID,
    compact_station_name,
    compute_corridor_lanes,
    format_direction_label,
    get_display_latlon,
    get_real_edge_bearing,
    infer_track_direction_sign,
    is_one_way_loop_edge,
    match_train_to_real_segment,
    nearest_station,
    project_train_to_screen_lane,
    readable_label_color,
    snap_to_line_track,
    validate_map_data,
)
from engine.cta_labels import (
    MAX_LEADER_REACH_PX,
    StationLabelInput,
    box_overlap_area,
    choose_callout_box,
    cluster_close_disjoint_stations,
    compute_station_label_layout,
    determine_station_axis,
    rotated_45_label_bbox,
    segment_intersects_rect,
    select_labeled_stations,
)
from frontend.cta_renderer import (
    compute_train_radius,
    find_overlapping_same_line_indices,
    format_center_age_counter,
    right_half_circle_arc_start,
    right_side_unit_vector,
)
from backend.cta_simulator import CTATrainSimulator


class TestGeometryAndLabels(unittest.TestCase):
    def test_map_data_integrity_and_geometry(self) -> None:
        errors = validate_map_data()
        self.assertEqual(errors, [], f"Map data validation errors: {errors}")

        cl = STATION_BY_ID["40380"]
        sta, dist = nearest_station(cl.lat, cl.lon, route_code="red")
        self.assertIn("red", sta.lines)
        self.assertGreaterEqual(dist, 0.0)

        snapped_lat, snapped_lon, hdg = snap_to_line_track(41.9474, -87.6536, "red", 180.0)
        self.assertAlmostEqual(snapped_lat, 41.9474, places=3)
        self.assertAlmostEqual(snapped_lon, -87.6536, places=3)
        self.assertTrue(0.0 <= hdg < 360.0)

        dir_str = format_direction_label("red", "1", "Howard", 0.0)
        self.assertEqual(dir_str, "N → Howard")

    def test_display_coords_stay_near_gps_and_tracks_straightened(self) -> None:
        for sid, (d_lat, d_lon) in DISPLAY_COORDS.items():
            self.assertIn(sid, STATION_BY_ID)
            real = STATION_BY_ID[sid]
            self.assertLess(
                abs(d_lat - real.lat),
                cta_internals_config.MAX_DISPLAY_COORD_DRIFT_DEG,
                f"{real.name} lat drift too large",
            )
            self.assertLess(
                abs(d_lon - real.lon),
                cta_internals_config.MAX_DISPLAY_COORD_DRIFT_DEG,
                f"{real.name} lon drift too large",
            )

        state_st_lons = {get_display_latlon(sid)[1] for sid in ("41450", "40330", "41660", "41090", "40560", "41490", "41400")}
        self.assertEqual(len(state_st_lons), 1)
        lake_st_lats = {get_display_latlon(sid)[0] for sid in ("40020", "40170", "41510", "41160", "40380", "40260")}
        self.assertEqual(len(lake_st_lats), 1)
        north_main_lons = {get_display_latlon(sid)[1] for sid in ("40660", "41220", "40530", "41210", "41320")}
        self.assertEqual(len(north_main_lons), 1)
        eisenhower_lats = {
            get_display_latlon(sid)[0]
            for sid in ("41340", "40430", "40350", "40470", "40810", "40220", "40390")
        }
        self.assertEqual(len(eisenhower_lats), 1)

    def test_corridor_lanes_non_crossing_and_station_centered(self) -> None:
        def simple_proj(lat: float, lon: float) -> tuple[float, float]:
            return (lon * 1000.0, -lat * 1000.0)

        polys, sta_line_pos, edge_orders = compute_corridor_lanes(
            visible_routes=ALL_ROUTE_CODES,
            geo_to_screen=simple_proj,
            lane_gap_px=6.0,
        )

        for ek in (("41210", "41320"), ("40530", "41210"), ("40530", "41220")):
            self.assertEqual(edge_orders[ek], ("brn", "p", "red"))

        self.assertEqual(edge_orders[("40170", "41510")], ("pink", "g"))
        self.assertEqual(edge_orders[("41160", "41510")], ("pink", "g"))
        self.assertEqual(LOOP_ORDER_INNER_TO_OUTER, ("pink", "org", "g", "p", "brn"))
        self.assertEqual(edge_orders[("40260", "40380")], LOOP_ORDER_INNER_TO_OUTER)
        self.assertEqual(edge_orders[("40680", "41700")], LOOP_ORDER_INNER_TO_OUTER)

        for hub_id in ("41220", "41320"):
            hub_pts = sta_line_pos[hub_id]
            self.assertEqual(set(hub_pts.keys()), {"red", "brn", "p"})
            self.assertAlmostEqual(hub_pts["p"][0] - hub_pts["brn"][0], 6.0, places=2)
            self.assertAlmostEqual(hub_pts["red"][0] - hub_pts["p"][0], 6.0, places=2)
            self.assertAlmostEqual(hub_pts["brn"][1], hub_pts["p"][1], places=2)
            self.assertAlmostEqual(hub_pts["p"][1], hub_pts["red"][1], places=2)
        for local_id in ("40530", "41210"):
            loc_pts = sta_line_pos[local_id]
            self.assertEqual(set(loc_pts.keys()), {"brn", "p"})
            self.assertAlmostEqual(loc_pts["p"][0] - loc_pts["brn"][0], 6.0, places=2)
            self.assertAlmostEqual(loc_pts["brn"][1], loc_pts["p"][1], places=2)

        self.assertAlmostEqual(get_display_latlon("41320")[0], get_display_latlon("40360")[0], places=4)
        self.assertAlmostEqual(get_display_latlon("41320")[0], get_display_latlon("41310")[0], places=4)

        sl_pts = sta_line_pos["40260"]
        self.assertEqual(set(sl_pts.keys()), set(LOOP_ORDER_INNER_TO_OUTER))
        for i in range(len(LOOP_ORDER_INNER_TO_OUTER) - 1):
            a_pt = sl_pts[LOOP_ORDER_INNER_TO_OUTER[i]]
            b_pt = sl_pts[LOOP_ORDER_INNER_TO_OUTER[i + 1]]
            self.assertAlmostEqual(a_pt[1] - b_pt[1], 6.0, places=2)
        self.assertAlmostEqual(get_display_latlon("40260")[1], get_display_latlon("40850")[1], places=4)
        self.assertLess(get_display_latlon("40260")[1], get_display_latlon("41660")[1])

        cl_pts = sta_line_pos["40380"]
        self.assertEqual(set(cl_pts.keys()), {"blue", "pink", "org", "g", "p", "brn"})
        self.assertAlmostEqual(cl_pts["blue"][1] - cl_pts["pink"][1], 6.0, places=2)

        for ek in (("41400", "_ROOS_N"), ("41400", "_ROOS_S")):
            self.assertEqual(edge_orders[ek], ("red", "org", "g"))
        roos_pts = sta_line_pos["41400"]
        self.assertEqual(set(roos_pts.keys()), {"red", "org", "g"})
        self.assertAlmostEqual(roos_pts["org"][0] - roos_pts["red"][0], 6.0, places=2)
        self.assertAlmostEqual(roos_pts["g"][0] - roos_pts["org"][0], 6.0, places=2)
        self.assertAlmostEqual(sta_line_pos["41490"]["red"][0], roos_pts["red"][0], places=2)
        self.assertAlmostEqual(sta_line_pos["41690"]["g"][0], roos_pts["g"][0], places=2)
        self.assertAlmostEqual(sta_line_pos["41120"]["g"][0], roos_pts["g"][0], places=2)
        self.assertEqual(set(sta_line_pos["41490"].keys()), {"red"})

        cd_lat, cd_lon = get_display_latlon("40630")
        nc_lat, nc_lon = get_display_latlon("40650")
        fu_lat, fu_lon = get_display_latlon("41220")
        sed_lon = get_display_latlon("40800")[1]
        arm_lon = get_display_latlon("40660")[1]
        self.assertGreater(nc_lon - sed_lon, 0.006)
        self.assertGreater(nc_lon - arm_lon, 0.012)
        t = (nc_lat - cd_lat) / (fu_lat - cd_lat)
        self.assertAlmostEqual(nc_lon, cd_lon + t * (fu_lon - cd_lon), places=2)

        red_end = polys["red"][0][-1]
        self.assertAlmostEqual(sta_line_pos["40450"]["red"][0], red_end[0], places=3)
        self.assertAlmostEqual(sta_line_pos["40450"]["red"][1], red_end[1], places=3)

        sim = CTATrainSimulator(seed=12)
        res = parse_positions_response(sim.build_ctatt_json())
        for tr in res.trains:
            sx, sy, hdg = project_train_to_screen_lane(
                tr.lat, tr.lon, tr.route_code, tr.heading, polys, simple_proj
            )
            self.assertTrue(0.0 <= hdg < 360.0)
            min_d = float("inf")
            for seg in polys[tr.route_code]:
                for i in range(len(seg) - 1):
                    ax, ay = seg[i]
                    bx, by = seg[i + 1]
                    dx, dy = bx - ax, by - ay
                    l2 = dx * dx + dy * dy
                    t_proj = 0.0 if l2 <= 1e-9 else max(0.0, min(1.0, ((sx - ax) * dx + (sy - ay) * dy) / l2))
                    d = ((sx - (ax + t_proj * dx)) ** 2 + (sy - (ay + t_proj * dy)) ** 2) ** 0.5
                    min_d = min(min_d, d)
            self.assertLess(min_d, 1.0, f"Train {tr.run_number} ({tr.route_code}) drifted off its lane: {min_d:.2f}px")

        self.assertEqual(set(GLOBAL_LANE_ORDER), set(ALL_ROUTE_CODES))

    def test_y_merge_slices_rounded_corners_and_loop_return_projection(self) -> None:
        def loop_proj(lat: float, lon: float) -> tuple[float, float]:
            return (lon * 12000.0, -lat * 12000.0)

        polys, _, _ = compute_corridor_lanes(
            visible_routes=ALL_ROUTE_CODES,
            geo_to_screen=loop_proj,
            lane_gap_px=8.0,
            corner_radius_px=24.0,
        )
        for code in ("brn", "p", "pink", "org"):
            poly = polys[code][0]
            self.assertIsInstance(poly, RoundedPolyline)
            self.assertGreater(len(poly), len(poly.raw_points), f"{code} corners should be rounded")
            self.assertLess(len(poly.drawable_points()), len(poly), f"{code} Y-merge should trim retraced tail")
        self.assertLess(len(polys["g"][1].drawable_points()), len(polys["g"][1]))

        # Returning Loop hub legs still project cleanly within < 1px of their offset lane
        for code in ("brn", "p", "org", "pink"):
            seq = LINE_TRACKS[code][0]
            last_edge = len(seq) - 2
            a_sta = STATION_BY_ID[seq[last_edge]]
            b_sta = STATION_BY_ID[seq[last_edge + 1]]
            mid_lat = (a_sta.lat + b_sta.lat) * 0.5
            mid_lon = (a_sta.lon + b_sta.lon) * 0.5
            sx, sy, hdg = project_train_to_screen_lane(
                mid_lat, mid_lon, code, 0.0, polys, loop_proj,
                cached_match=(0, last_edge, 0.5, 0.0),
            )
            self.assertTrue(0.0 <= hdg < 360.0)
            min_d = float("inf")
            for seg in polys[code]:
                for i in range(len(seg) - 1):
                    ax, ay = seg[i]
                    bx, by = seg[i + 1]
                    dx, dy = bx - ax, by - ay
                    l2 = dx * dx + dy * dy
                    t = 0.0 if l2 <= 1e-9 else max(0.0, min(1.0, ((sx - ax) * dx + (sy - ay) * dy) / l2))
                    d = ((sx - (ax + t * dx)) ** 2 + (sy - (ay + t * dy)) ** 2) ** 0.5
                    min_d = min(min_d, d)
            self.assertLess(min_d, 1.0, f"Loop return leg on {code} drifted {min_d:.2f}px off lane")

    def test_smart_station_labels_axis_loop_clustering_and_callout(self) -> None:
        self.assertEqual(LOOP_LABEL_SIDE["40730"], "left")
        self.assertEqual(LOOP_LABEL_SIDE["40040"], "left")
        self.assertEqual(LOOP_LABEL_SIDE["41700"], "right")
        self.assertEqual(LOOP_LABEL_SIDE["40680"], "right")
        self.assertEqual(LOOP_LABEL_SIDE["40260"], "above")
        self.assertEqual(LOOP_LABEL_SIDE["40380"], "above")
        self.assertEqual(LOOP_LABEL_SIDE["40850"], "below")
        self.assertEqual(LOOP_LABEL_SIDE["40160"], "below")

        self.assertEqual(compact_station_name("Addison (Red)"), "Addison")
        self.assertEqual(compact_station_name("Addison (Red)", keep_qualifier=True), "Addison (Red)")
        self.assertEqual(compact_station_name("Harold Washington Library"), "HW Library")
        self.assertEqual(compact_station_name("Illinois Medical District"), "IMD")
        self.assertEqual(compact_station_name("Conservatory-Central Park"), "Conservatory")
        for code in ALL_ROUTE_CODES:
            col = readable_label_color(code)
            self.assertTrue(col.startswith("#") and len(col) == 7)
            self.assertGreater(len(STATIONS_BY_ROUTE[code]), 0)

        self.assertTrue(segment_intersects_rect((0.0, 50.0), (200.0, 50.0), (40.0, 45.0, 100.0, 55.0)))
        self.assertFalse(segment_intersects_rect((0.0, 50.0), (200.0, 50.0), (40.0, 10.0, 100.0, 25.0)))
        bb_sw = rotated_45_label_bbox(150.0, 150.0, 54.0, 13.0, "sw", pad=0.0)
        self.assertLess(bb_sw[1], 110.0)
        self.assertAlmostEqual(bb_sw[3], 150.0, places=2)

        def simple_proj(lat: float, lon: float) -> tuple[float, float]:
            return (lon * 1000.0, -lat * 1000.0)

        polys, _, _ = compute_corridor_lanes(ALL_ROUTE_CODES, simple_proj, lane_gap_px=6.0)
        self.assertEqual(determine_station_axis("40030", polys), "ew")
        self.assertEqual(determine_station_axis("40240", polys), "ns")

        inputs = [
            StationLabelInput("t1", "Howard", ("red",), True, True, 100.0, 100.0, (95.0, 95.0, 105.0, 105.0)),
            StationLabelInput("x1", "Belmont", ("red", "brn"), False, True, 100.0, 200.0, (95.0, 195.0, 105.0, 205.0)),
            StationLabelInput("s1", "Morse", ("red",), False, False, 100.0, 120.0, (95.0, 115.0, 105.0, 125.0)),
            StationLabelInput("s2", "Loyola", ("red",), False, False, 100.0, 260.0, (95.0, 255.0, 105.0, 265.0)),
        ]
        self.assertEqual([s.station_id for s in select_labeled_stations(inputs, "Auto", 1.0)], ["t1"])
        self.assertEqual([s.station_id for s in select_labeled_stations(inputs, "Auto", 2.0)], ["t1", "x1"])
        self.assertEqual([s.station_id for s in select_labeled_stations(inputs, "Auto", 3.5)], ["t1", "x1", "s2"])
        self.assertEqual(len(select_labeled_stations(inputs, "Auto", 5.0)), 4)

        sample = [
            StationLabelInput("40070", "Jackson (Blue)", ("blue",), False, True, 100.0, 100.0, (96.0, 96.0, 104.0, 104.0)),
            StationLabelInput("40560", "Jackson (Red)", ("red",), False, True, 106.0, 101.0, (102.0, 97.0, 110.0, 105.0)),
            StationLabelInput("41490", "Harrison", ("red",), False, False, 106.0, 120.0, (102.0, 116.0, 110.0, 124.0)),
            StationLabelInput("40730", "Washington/Wells", ("brn",), False, True, 300.0, 100.0, (296.0, 96.0, 304.0, 104.0)),
            StationLabelInput("41700", "Washington/Wabash", ("g",), False, True, 310.0, 100.0, (306.0, 96.0, 314.0, 104.0)),
        ]
        clusters = cluster_close_disjoint_stations(sample, threshold_px=16.0)
        names_by_cluster = [{e.name for e in grp} for grp in clusters]
        self.assertIn({"Jackson (Blue)", "Jackson (Red)"}, names_by_cluster)
        for grp in names_by_cluster:
            self.assertFalse({"Washington/Wells", "Washington/Wabash"}.issubset(grp))

        ew_sta = StationLabelInput("40030", "Pulaski (Green)", ("g",), False, False, 200.0, 200.0, (196.0, 196.0, 204.0, 204.0))
        layout = compute_station_label_layout(
            visible_stations=[ew_sta],
            route_polys=polys,
            node_boxes=[ew_sta.bbox],
            sta_mode="All",
            zoom=2.0,
            line_width=4,
            viewport_w=500,
            viewport_h=500,
            measure_fn=lambda txt, sz, _b: (len(txt) * sz * 0.6, sz + 4.0),
        )
        self.assertEqual(len(layout.items), 1)
        self.assertEqual(layout.items[0].angle, 45.0)
        self.assertLessEqual(layout.items[0].displacement, MAX_LEADER_REACH_PX)
        self.assertEqual(layout.items[0].rows[0].text, "Pulaski")

        obs = [(400.0, 260.0, 620.0, 340.0), (220.0, 260.0, 370.0, 360.0)]
        tracks = [((0.0, 300.0), (900.0, 300.0))]
        box, is_clear = choose_callout_box(
            anchor_x=385.0, anchor_y=300.0, box_w=180.0, box_h=90.0,
            viewport_w=900, viewport_h=600,
            obstacle_boxes=obs, track_segments=tracks, track_pad=4.0,
        )
        self.assertTrue(is_clear)
        self.assertGreaterEqual(box[0], 0.0)
        self.assertLessEqual(box[2], 900.0)
        for ob in obs:
            self.assertEqual(box_overlap_area(box, ob), 0.0)
        for p1, p2 in tracks:
            self.assertFalse(segment_intersects_rect(p1, p2, box, pad=4.0))

    def test_marker_radius_vectors_half_circle_and_counter_formatting(self) -> None:
        self.assertEqual(cta_config.TRAIN_SIZE_SCALE, 1.25)
        for lw in (3, 4, 5, 6):
            base_r = max(6.2, min(9.5, lw * 1.42 + 1.8))
            self.assertAlmostEqual(compute_train_radius(lw), base_r * 1.25, places=4)

        self.assertEqual(format_center_age_counter(-1), "")
        self.assertEqual(format_center_age_counter(0), "0")
        self.assertEqual(format_center_age_counter(14), "14")
        self.assertEqual(format_center_age_counter(125), "125")
        self.assertEqual(format_center_age_counter(1200), "20m")

        self.assertAlmostEqual(right_side_unit_vector(0.0)[0], 1.0, places=4)
        self.assertAlmostEqual(right_side_unit_vector(90.0)[1], 1.0, places=4)
        self.assertAlmostEqual(right_side_unit_vector(180.0)[0], -1.0, places=4)
        self.assertAlmostEqual(right_side_unit_vector(270.0)[1], -1.0, places=4)

        self.assertAlmostEqual(right_half_circle_arc_start(0.0), 90.0)
        self.assertAlmostEqual(right_half_circle_arc_start(90.0), 0.0)
        self.assertAlmostEqual(right_half_circle_arc_start(180.0), 270.0)
        self.assertAlmostEqual(right_half_circle_arc_start(270.0), 180.0)

        self.assertEqual(
            find_overlapping_same_line_indices([
                ("red", 100.0, 100.0, 10.0),
                ("red", 105.0, 100.0, 10.0),
                ("blue", 102.0, 100.0, 10.0),
                ("red", 200.0, 100.0, 10.0),
            ]),
            {0, 1},
        )

    def test_pink_loop_exit_corner_headings_api_trdr_crosscheck_and_sim_loop_direction(self) -> None:
        import math
        from engine.cta_geometry import _REAL_TO_DISPLAY_SLICE

        # 1. Pink WB exiting Loop toward Clinton must point West (~270°), NOT East (~90°)
        seg, edge, _t, hdg = match_train_to_real_segment(41.8857, -87.6375, "pink", 270.0)
        ds = infer_track_direction_sign("pink", seg, edge, hdg, tr_dr="5", next_station_id="41160")
        fb = get_real_edge_bearing("pink", seg, edge)
        arrow_hdg = fb if ds >= 0 else (fb + 180.0) % 360.0
        self.assertLess(abs(((arrow_hdg - 270.0 + 180.0) % 360.0) - 180.0), 15.0)

        # Brown NB exiting Loop toward Merchandise Mart must point North (~0°), NOT South (~180°)
        seg_b, edge_b, _tb, hdg_b = match_train_to_real_segment(41.8872, -87.6338, "brn", 0.0)
        ds_b = infer_track_direction_sign("brn", seg_b, edge_b, hdg_b, tr_dr="1", next_station_id="40460")
        fb_b = get_real_edge_bearing("brn", seg_b, edge_b)
        arrow_b = fb_b if ds_b >= 0 else (fb_b + 180.0) % 360.0
        self.assertLess(abs(((arrow_b - 0.0 + 180.0) % 360.0) - 180.0), 15.0)

        # Pink exit leg (Washington/Wells 40730 -> Clinton 41160) stays one-way +1 even with trDr="5"
        pink_seq = LINE_TRACKS["pink"][0]
        exit_edge = len(pink_seq) - 2
        self.assertTrue(is_one_way_loop_edge("pink", pink_seq[exit_edge], pink_seq[exit_edge + 1]))
        self.assertEqual(
            infer_track_direction_sign("pink", 0, exit_edge, 270.0, tr_dr="5", next_station_id="41160"),
            1,
        )

        # 2. Stale/inverted API trDr on Pink Line is overridden by observed GPS motion OR (nextStaId + heading)
        # Edge 4: Central Park (40780) -> Kedzie (41040), forward is East (~90°), Westbound is -1 (~270°)
        self.assertEqual(
            infer_track_direction_sign(
                "pink", 0, 4, 270.0, tr_dr="1", next_station_id="40780", observed_heading_deg=None,
            ),
            -1,
        )
        self.assertEqual(
            infer_track_direction_sign(
                "pink", 0, 4, 0.0, tr_dr="1", next_station_id="", observed_heading_deg=268.0,
            ),
            -1,
        )

        # 3. Sharp schematic bends never flip arrows 180° backwards in project_train_to_screen_lane()
        def test_proj(lat: float, lon: float) -> tuple[float, float]:
            return (500.0 + (lon + 87.75) * 3000.0 * 0.745, 500.0 - (lat - 41.88) * 3000.0)

        polys, _, _ = compute_corridor_lanes(ALL_ROUTE_CODES, test_proj, lane_gap_px=6.0, corner_radius_px=12.0)
        for code, e_idx in (("blue", 16), ("brn", 26), ("g", 18), ("g", 21), ("org", 7), ("org", 15)):
            dp = polys[code][0]
            ni = dp.node_indices
            ia, ib = _REAL_TO_DISPLAY_SLICE[(code, 0, e_idx)]
            p_start, p_stop = ni[ia], ni[ib] + 1
            fb_e = get_real_edge_bearing(code, 0, e_idx)
            # Sample along the edge for both forward (+1) and reverse (-1) travel
            for d_sign in (1, -1):
                hdg_dir = fb_e if d_sign >= 0 else (fb_e + 180.0) % 360.0
                for sample_t in (0.15, 0.5, 0.85):
                    _sx, _sy, scr_hdg = project_train_to_screen_lane(
                        0.0, 0.0, code, hdg_dir, polys, test_proj,
                        cached_match=(0, e_idx, sample_t, hdg_dir),
                    )
                    # Find actual sub-segment tangent at sample_t
                    sub_lens = [
                        math.hypot(dp[k + 1][0] - dp[k][0], dp[k + 1][1] - dp[k][1])
                        for k in range(p_start, p_stop - 1)
                    ]
                    target_d = sample_t * sum(sub_lens)
                    acc = 0.0
                    exp_brng = scr_hdg
                    for k, sl in enumerate(sub_lens):
                        if acc + sl >= target_d or k == len(sub_lens) - 1:
                            p0, p1 = dp[p_start + k], dp[p_start + k + 1]
                            raw_b = (math.degrees(math.atan2(p1[0] - p0[0], -(p1[1] - p0[1]))) + 360.0) % 360.0
                            exp_brng = raw_b if d_sign >= 0 else (raw_b + 180.0) % 360.0
                            break
                        acc += sl
                    self.assertLess(
                        abs(((scr_hdg - exp_brng + 180.0) % 360.0) - 180.0),
                        1.0,
                        f"{code} e={e_idx} dir={d_sign} t={sample_t}: got {scr_hdg:.1f}, expected {exp_brng:.1f}",
                    )

        # 4. Simulator never spawns or reverses trains backwards inside the one-way Loop
        sim = CTATrainSimulator(seed=42)
        for _step in range(40):
            for tr in sim._trains:
                seq = LINE_TRACKS[tr.route_code][tr.segment_index]
                if is_one_way_loop_edge(tr.route_code, seq[tr.station_idx], seq[tr.station_idx + 1]):
                    self.assertEqual(
                        tr.direction, 1,
                        f"Sim train {tr.route_code} #{tr.run_number} moving backwards in Loop!",
                    )
            sim.advance(30.0)
