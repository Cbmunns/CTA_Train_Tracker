# Chicago CTA 'L' Active Train Map — Core Subsystem Flowcharts

Every flowchart below maps directly to the current production source code across the modular Python files in the workspace.

## Core Subsystems Overview

| # | Core Part | Primary File(s) | Key Responsibility |
|---|---|---|---|
| 1 | Startup & Main Event Loop | `cta_map_app.py`, `cta_time.py`, `cta_logging.py` | Bootstrapping, Chicago tz, redacted logging, `_mode_generation` + per-mode single-flight locks, resilient `16 ms` / `1000 ms` tick loop |
| 2 | Hard Rate Limiter | `cta_rate_limiter.py` | Monotonic `<= 30 tx/min` window, UTC `<= 50,000 tx/day` cap, atomic persistence |
| 3 | API Client, Parser & Simulator | `cta_api.py`, `cta_simulator.py` | Pre-quota validation, HTTP/timeout/IO transport, live-only + finite-coord + dedup parser, track snapping |
| 4 | Corridor Geometry & Projection | `cta_geometry.py`, `cta_network.py` | Parallel lane offsets, Y-merge trims, rounded corners, `AT_STATION_MILES = 0.02`, edge bearings/miles, GPS-to-screen projection |
| 5 | Smooth Mode Kinematics | `cta_motion.py` | ETA pacing, bidirectional `0.00 mi` delta trim, strict `> 0.02 mi` station gate, rear-to-front `+0.05 mi` anti-pass cap |
| 6 | Label & Callout Solver | `cta_labels.py` | Progressive zoom tiers, clustering, 64 px spatial grids, 45° E/W labels, callout avoidance |
| 7 | Two-Layer Rendering, Bunching & UI | `cta_renderer.py`, `cta_bunching.py`, `cta_sidebar.py`, `cta_widgets.py` | Static cache vs dynamic layer, real-GPS `BunchingTracker`, `MovementTracker`, hover>select callouts, 7-col `ActiveTrainsSidebar`, `BunchingLogWindow` |

---

## 1. Startup, Threading & Main Event Loop (`cta_map_app.py`, `cta_time.py`, `cta_logging.py`)

```mermaid
flowchart TD
    A["main() calls enable_high_dpi()"] --> B["Parse --simulate, --poll-seconds, --verbose, --log-file; configure_logging()"]
    B --> C["CTAMapApp.__init__() clamps poll_interval >= 2.0s"]
    C --> D["Create live RateLimiter (persisted) & sim_rate_limiter, _live_fetch_lock & _sim_fetch_lock"]
    D --> E["Create CTATrainClient (live + sim), CTATrainSimulator (_sim_lock), MovementTracker, BunchingTracker, SmoothMotionController"]
    E --> F["Check credentials.py existence for initial error banner"]
    F --> G["_build_ui(): header, toolbar, line filters, canvas, key bars, ActiveTrainsSidebar, MapCanvasRenderer, BunchingLogWindow"]
    G --> H["Bind mouse, wheel, configure, and TreeviewSelect events"]
    H --> I["Schedule _fit_map_to_network() at 150ms and _tick_loop() at 200ms"]

    subgraph Loop["_tick_loop() Execution Cycle (try/except/finally guarded by _closing)"]
        I --> J["Record frame_start_mono & chicago_now()"]
        J --> K["_drain_results(): loop queue.get_nowait(); discard stale gen != _mode_generation"]
        K --> L{"Result kind?"}
        L -- "ok (FetchResult)" --> M["Replace self.trains, clear _train_seg_cache, obs_ts = response_timestamp or cur_now"]
        M --> O["Always sync SmoothMotionController(initialize_at_eta=False, movement_now=obs_ts) & snapshot_results()"]
        O --> N{"smooth_mode?"}
        N -- "Yes" --> Q["Update MovementTracker(obs_ts) & BunchingTracker; status & sidebar if visible"]
        N -- "No" --> P["_redraw_map() immediately"]
        P --> Q
        L -- "ratelimit" --> R["Push next_poll_at >= now + retry_after; log warning & show error"]
        L -- "creds / apierr / err" --> S["Log redacted error (with worker exc_info for err); show status banner"]

        Q --> T{"polling_active and not _fetch_in_flight and now >= next_poll_at?"}
        R --> T
        S --> T
        K -- "Queue empty" --> T

        T -- "Yes" --> U["_trigger_fetch(): guard missing live creds, acquire per-mode lock non-blocking, tag gen, spawn cta-api-poll thread"]
        T -- "No" --> V{"self.trains?"}
        U --> V

        V -- "Yes" --> W["dt = now_mono - _last_anim_mono; advance_by(dt, now) -> persistent smooth snapshot"]
        W --> X{"smooth_mode and _drag_state is None?"}
        X -- "Yes" --> Y["_redraw_map() dynamic layer"]
        X -- "No" --> Z{"1 Hz UI timer elapsed or not smooth_mode?"}
        V -- "No" --> Z
        Y --> Z

        Z -- "Yes" --> AA["_update_telemetry_bar() + refresh sidebar/detail if visible"]
        AA --> AB{"Static mode, trains exist, no redraw, not dragging?"}
        AB -- "Yes" --> AC["_redraw_map() for aging timers"]
        AB -- "No" --> AD["finally: if not _closing, compute next_ms"]
        AC --> AD
        Z -- "No" --> AD

        AD --> AE{"smooth_mode?"}
        AE -- "Yes" --> AF["next_ms = max(1, 16 - elapsed_ms) (~60 fps)"]
        AE -- "No" --> AG["next_ms = 1000 (1 Hz)"]
        AF --> J
        AG --> J
    end
```

---

## 2. Hard Rate Limiter & Quota Persistence (`cta_rate_limiter.py`)

Every live poll passes through a thread-safe `RateLimiter` lock before any network request can fire. The simulation client uses a separate non-persisted instance with the exact same limits.

```mermaid
flowchart TD
    A["RateLimiter.__init__() validates caps: 1..30/min, 1..50000/day, window >= 60s"] --> B{"persist_state enabled?"}
    B -- "Yes" --> C["_load_daily_state() from .cta_rate_state.json if UTC day matches"]
    B -- "No" --> D["Start _tx_today = 0 in memory"]
    C --> E["Ready for acquire() / try_acquire() / wait_and_acquire()"]
    D --> E

    E --> F["Lock self._lock and read monotonic_fn()"]
    F --> G["_roll_day_if_needed_locked(): compare UTC date"]
    G -- "New UTC day" --> H["Reset _tx_today = 0 and save state atomically"]
    G -- "Same UTC day" --> I["_prune_window_locked(): popleft timestamps <= now_mono - 60s"]
    H --> I

    I --> J{"_tx_today >= max_per_day (50,000)?"}
    J -- "Yes" --> K["Increment _total_blocked; raise RateLimitExceededError('per_day')"]
    J -- "No" --> L{"len(_minute_timestamps) >= max_per_minute (30)?"}
    L -- "Yes" --> M["wait = (oldest + 60s) - now_mono; reason = 'per_minute'"]
    L -- "No" --> N{"min_interval_seconds > 0 and too soon?"}
    N -- "Yes" --> O["wait = (last_tx + min_interval) - now_mono; reason = 'per_minute'"]
    N -- "No" --> P["Record acquisition: append mono ts to window & audit deque (maxlen 2000)"]

    M --> Q{"wait_and_acquire() mode?"}
    O --> Q
    Q -- "No (acquire / try_acquire)" --> R["Increment _total_blocked; raise RateLimitExceededError('per_minute')"]
    Q -- "Yes" --> S{"now_mono + wait > deadline?"}
    S -- "Yes" --> R
    S -- "No" --> T["Release lock, sleep(max(0.01, wait)), retry loop"]
    T --> F

    P --> U["Update _last_tx_monotonic, _tx_today += 1, _total_acquired += 1"]
    U --> V{"persist_state enabled?"}
    V -- "Yes" --> W["Write PID-scoped .tmp file and atomically replace .cta_rate_state.json"]
    W -- "OSError" --> X["Unlink .tmp file safely; never crash app"]
    V -- "No" --> Y["Slot granted — caller invokes transport"]
    W --> Y
    X --> Y
```

---

## 3. API Client, Credential Loading, Parser & Simulator (`cta_api.py`, `cta_simulator.py`)

Missing credentials and invalid routes fail **before** acquiring a rate-limit slot. Failed HTTP calls still consume the slot, and no hidden retries exist.

```mermaid
flowchart TD
    subgraph Client["CTATrainClient.fetch_train_positions()"]
        A["Call _resolve_api_key()"] --> B{"Explicit key passed?"}
        B -- "Yes" --> C["Reject empty or PLACEHOLDER_KEYS -> CredentialsError"]
        B -- "No" --> D["load_api_key(): dynamically import credentials.py and validate CTA_API_KEY"]
        C --> E["_validate_routes(): normalize pnk->pink, dedupe, check CTA_LINES"]
        D --> E
        E --> F["Acquire slot via rate_limiter.acquire() or wait_and_acquire()"]
        F --> G["build_request_url(): ttpositions.aspx?key=...&rt=8_lines&outputType=JSON"]
        G --> H["Invoke self._transport(url, timeout=10.0)"]
    end

    subgraph Transport["Transport Implementations"]
        H -- "Live mode" --> I["default_http_transport(): HTTPS GET via urllib.request"]
        I -- "HTTP / URL / Timeout / IO error" --> J["Close HTTPError; raise redacted CTAAPIError from None (slot stays consumed)"]
        H -- "Simulation mode" --> K["_simulation_transport() (under _sim_lock)"]
        K --> L["CTATrainSimulator.advance(elapsed=poll_interval) over _SIM_EDGES"]
        L --> M["Turn around at termini; refresh prdt on staggered 12-28s cadence"]
        M --> N["build_ctatt_json(): emit exact ctatt JSON schema (isSch='0')"]
    end

    subgraph Parser["parse_positions_response(snap_tracks=True)"]
        I --> O["json.loads() and verify 'ctatt' root dict"]
        N --> O
        O --> P{"errCd == '0'?"}
        P -- "No" --> Q["Raise CTAAPIError with errCd and errNm"]
        P -- "Yes" --> R["Parse tmst (America/Chicago); coerce single-dict route/train into lists"]
        R --> S["For each train dict: check _is_scheduled_train()"]
        S -- "isSch truthy or 'sched' in flags" --> T["Increment skipped_scheduled_count and drop"]
        S -- "Live train" --> U["Validate finite non-zero in-bounds lat/lon; parse rn, prdt, arrT, isApp, isDly, heading"]
        U --> V["nearest_station() using STATIONS_BY_ROUTE lookup"]
        V --> W["snap_to_line_track() onto _REAL_TRACK_EDGES"]
        W --> X["format_direction_label() & deduplicate by train_key (keep fresher prdt)"]
        X --> Y["Return FetchResult with redacted URL and transaction_count=1"]
    end
```

---

## 4. Corridor Geometry, Rounded Corners & Train Projection (`cta_geometry.py`, `cta_network.py`)

```mermaid
flowchart TD
    subgraph Import["Module Import Precomputation (cta_geometry.py)"]
        A1["Load LINE_TRACKS, DISPLAY_COORDS, VIRTUAL_NODES, DISPLAY_TRACK_SEQUENCES"] --> A2["Build _REAL_TRACK_EDGES, _REAL_EDGE_BEARINGS, _REAL_EDGE_MILES (AT_STATION_MILES=0.02, MOVEMENT_EPS_DEG=1e-5)"]
        A2 --> A3["Build _REAL_TO_DISPLAY_SLICE monotonic map + infer_track_direction_sign() (trDr + one-way Loop)"]
        A3 --> A4["validate_map_data() guards topology, Y-merges, and arrow definitions"]
    end

    subgraph Lanes["compute_corridor_lanes() (called on static redraw)"]
        B1["Collect active routes on each canonical edge (sorted by LOOP or GLOBAL lane order)"] --> B2["Compute Loop north/west/east lane references for 0px flush joins"]
        B2 --> B3["For each edge: _canonical_screen_normal() (forced East on _SE_BEND->_ROOS_N)"]
        B3 --> B4["_resolve_segment_offset(): lock fixed columns (North Main, Roosevelt, Y-stems)"]
        B4 --> B5["Offset base lines and compute raw intersections (Pink step, Blue Clark/Lake)"]
        B5 --> B6["_apply_y_merge_anti_foldback(): enforce min ahead stem length at low zoom"]
        B6 --> B7["round_polyline_corners(): concentric circular-arc tessellation"]
        B7 --> B8["Return RoundedPolyline (points, node_indices, draw_slice, raw_points)"]
    end

    subgraph Project["match_train_to_real_segment() + project_train_to_screen_lane()"]
        C1["Input: raw (lat, lon, route_code, heading_deg)"] --> C2{"cached_match supplied?"}
        C2 -- "No" --> C3["Scan _REAL_TRACK_EDGES for min dist_sq; align bearing within 90 deg"]
        C2 -- "Yes" --> C4["Reuse (seg_idx, edge_idx, t, heading)"]
        C3 --> C4
        C4 --> C5["Lookup _REAL_TO_DISPLAY_SLICE[(route, seg, edge)]"]
        C5 -- "Found" --> C6["Map via node_indices to rounded arc sub-segments"]
        C6 --> C7["Walk arc length to best_t * total_len; return (sx, sy, aligned_scr_brng)"]
        C5 -- "Missing fallback" --> C8["Project raw screen point onto nearest offset screen polyline edge"]
    end
```

---

## 5. Smooth Mode ETA Kinematics Engine (`cta_motion.py`)

Runs purely client-side at `~60 fps` with zero extra API calls. Trains never teleport backward or pass an unverified station gate.

```mermaid
flowchart TD
    subgraph Sync["sync_trains() (on poll arrival or Smooth toggle)"]
        A1["Match each train via match_train_to_real_segment() -> verified_s"] --> A2["Lookup TrackSegmentGeometry (precomputed cumulative miles)"]
        A2 --> A3["_infer_direction_sign(+1 or -1) via shared infer_track_direction_sign() (one-way Loop > trDr > next_sid > heading)"]
        A3 --> A4["_resolve_gate_station(): symmetric +/-0.02 mi at-station check on both edge ends"]
        A4 --> A5{"Existing state on same route/seg/dir within 3.5 mi?"}
        A5 -- "No (new or hard reset)" --> A6{"initialize_at_eta and gate ahead?"}
        A6 -- "Yes" --> A7["estimate_eta_position() clamped in [verified_s, gate_s]"]
        A6 -- "No" --> A8["start_s = verified_s"]
        A7 --> A9["Init SmoothTrainState (seeded from movement_timestamps if toggling Smooth On)"]
        A8 --> A9
        A5 -- "Yes (keep smoothly)" --> A10["Check coord movement (> 1e-5 deg); prune move_times (180s window)"]
        A10 --> A11{"Moved AND verified_s > gate_s + 0.02 mi AND new gate ahead?"}
        A11 -- "Yes" --> A12["Clear pushers; advance gate; release Holding -> Accelerating"]
        A11 -- "No" --> A13["Keep holding gate unchanged"]
        A9 --> A14["_store_result() via bisect_right edge_and_t()"]
        A12 --> A14
        A13 --> A14
        A14 --> A15["Drop stale keys no longer in feed"]
    end

    subgraph Step["step_all(dt_seconds, now) (every ~16 ms frame)"]
        B1["Clamp dt to [0, 0.25s]; _compute_anti_pass_ceilings() sorted rear->front along dir_sign"] --> B1B{"Chaser behind updates more often AND chaser_cap > lead.gate_s?"}
        B1B -- "Yes" --> B1C["Rule 2: eff_gate = min(track_end, max(gate_s, chaser.s + 0.05 mi))"]
        B1B -- "No" --> B1D["Rule 1: eff_gate = gate_s (strictly held at station)"]
        B1C --> B2["Compute remaining = (eff_gate - s_miles) * dir_sign"]
        B1D --> B2
        B2 --> B3{"remaining <= 0.0002 mi and nearly stopped?"}
        B3 -- "Yes" --> B4["Hold at eff_gate (never snap backward), speed=0, phase='Holding'"]
        B3 -- "No" --> B5["_compute_target_cruise_mps(effective_gate_s=eff_gate)"]
        B5 --> B6["0. Hard +/-0.25 mi overrides: > +0.25 mi -> Stopped (0 mph); < -0.25 mi -> 3x cruise speed"]
        B6 --> B7["1-2. Within +/-0.25 mi: ETA baseline + bidirectional delta trim (12..55 mph)"]
        B7 -- "delta < -0.005 mi (behind)" --> B8["Boost toward 55 mph over 8s catchup horizon"]
        B7 -- "delta > +0.005 mi (ahead, active ETA)" --> B9["Trim down toward 9-12 mph over 10s horizon"]
        B7 -- "Within deadband or expired ETA" --> B10["Keep cruise/gate approach target"]
        B8 --> B11["Braking cap: sqrt(2 * accel * 0.88 * remaining)"]
        B9 --> B11
        B10 --> B11
        B11 --> B12["Ramp speed linearly at <= 2.8 mph/s; trapezoidal ds = 0.5*(v0+v1)*dt"]
        B12 --> B13{"ds reaches eff_gate?"}
        B13 -- "Yes" --> B14["Clamp at eff_gate; decel linearly to Holding"]
        B13 -- "No" --> B15["Advance s_miles; classify Accelerating / Braking / Cruising / Padding / Catching up"]
        B4 --> B16["_store_result(): (seg, edge, t, heading, speed, phase, hold, offset_mi) -> return snapshot_results()"]
        B14 --> B16
        B15 --> B16
    end
```

---

## 6. Station Label & Obstacle-Free Callout Solver (`cta_labels.py`)

```mermaid
flowchart TD
    subgraph StationLabels["compute_station_label_layout()"]
        A1["select_labeled_stations()"] --> A2{"sta_mode / zoom tier"}
        A2 -- "Off" --> A3["Return empty layout"]
        A2 -- "Auto: zoom < 1.5" --> A4["Terminals only"]
        A2 -- "Auto: 1.5 <= zoom < 2.6" --> A5["Terminals + transfers"]
        A2 -- "Auto: 2.6 <= zoom < 4.5" --> A6["Add stops >= 45px apart"]
        A2 -- "All or zoom >= 4.5" --> A7["All visible stops"]

        A4 --> A8["_build_collision_grids(): 64px viewport-clamped track & node grids"]
        A5 --> A8
        A6 --> A8
        A7 --> A8
        A8 --> A9["_compute_all_station_axes(): single-pass 'ew' vs 'ns' classification"]
        A9 --> A10["cluster_close_disjoint_stations() (16/14/12 px); keep Loop sides separate"]
        A10 --> A11["Sort: Loop forced > terminals > transfers > regular; spatial sweep"]
        A11 --> A12["Build candidates capped at MAX_LEADER_REACH_PX = 42px"]
        A12 --> A13{"Loop forced side?"}
        A13 -- "Yes" --> A14["Horizontal outside only (west=left, east=right, north=above, south=below)"]
        A13 -- "No, axis=='ew'" --> A15["Prefer alternating 45 deg Tk text (sw/ne), then horizontal fallback"]
        A13 -- "No, axis=='ns'" --> A16["Prefer alternating right / left horizontal"]
        A14 --> A17{"_box_is_clean() via 64px grids (placed, nodes, tracks)?"}
        A15 --> A17
        A16 --> A17
        A17 -- "Found" --> A18["Register in placed_grid and emit PlacedLabelItem"]
        A17 -- "None" --> A19["Tight radial fallback (<= 42px); else increment hidden_count"]
    end

    subgraph Callout["choose_callout_box() (highlighted/selected train ID card)"]
        B1["Inputs: anchor (tx, ty), box size, viewport, obstacle_boxes, SAME-LINE track segs"] --> B2["Precompute AABBs for same-color track segments"]
        B2 --> B3["Search 9 concentric gap rings (20..355 px) x 16 directions, clamped inside viewport"]
        B3 --> B4["Score each unique candidate: overlap_area + 450 * track_hits"]
        B4 --> B5{"Zero overlap and zero track hits?"}
        B5 -- "Yes" --> B6["Return (candidate, True) immediately"]
        B5 -- "No" --> B7["Keep lowest penalty + 0.05 * distance; return (best_box, False)"]
    end
```

---

## 7. Two-Layer Map Rendering, Bunching & Sidebar (`cta_renderer.py`, `cta_bunching.py`, `cta_sidebar.py`, `cta_widgets.py`)

```mermaid
flowchart TD
    subgraph Render["MapCanvasRenderer.redraw(force_static=False) (cta_renderer.py)"]
        A1["Build zero-Tcl MapViewport.make_projector(w, h) closure"] --> A2{"force_static or static_layer_key changed?"}
        A2 -- "Yes" --> A3["c.delete('all')"]
        A3 --> A4["_draw_background_and_water(): grid, Lake Michigan, River, GEO_LABELS"]
        A4 --> A5["compute_corridor_lanes() -> _draw_track_lanes() (white halos, then colors; Y double-stroke)"]
        A5 --> A6["If zoom >= 2.8: _draw_loop_direction_arrows() (Brn CCW; P/Org/Pink CW)"]
        A6 --> A7["_draw_loop_transfer_links(): Jackson tunnel & Lake-Washington Pedway"]
        A7 --> A8["_draw_station_nodes(): circles or multi-line white transfer pills; save hit targets"]
        A8 --> A9["compute_station_label_layout() -> _draw_station_labels() + toolbar hidden hint"]
        A9 --> A10["_cache_static_obstacles(): boxes + per-route viewport segments"]
        A2 -- "No" --> A11["c.delete('dynamic')"]
        A10 --> A12["_draw_dynamic_train_layer()"]
        A11 --> A12

        A12 --> A13["If train selected: _draw_selected_station_highlights() (blue nearest, green next)"]
        A13 --> A14["Project visible trains (Smooth match or _train_seg_cache) onto lane"]
        A14 --> A14B["If show_bunching: _draw_bunching_highlights() via bunched_edge_geom_cache + _draw_route_stroke()"]
        A14B --> A15["find_overlapping_same_line_indices() grouped by route (squared distance)"]
        A15 --> A16["_draw_train_marker(): full dot or 1.5x right-side half-circle + 1.5x G/Y/R moved arrow"]
        A16 --> A17["Apply _ring_style() (sel/hov > holding > delayed); zoom >= 2.2 last-moved age counter"]
        A17 --> A18["If Stations=='Off': _draw_off_mode_station_pins()"]
        A18 --> A19["hovered_callout or selected_callout -> _draw_train_callout() (Prediction Time + Last Moved)"]
    end

    subgraph Bunching["Real-GPS Bunching State Machine (BunchingTracker in cta_bunching.py)"]
        K1["On poll arrival: match real (lat, lon, trDr, next_sid) ignoring Smooth Mode"] --> K2["find_bunched_edge_details(): infer_track_direction_sign(), +/-0.02 mi adjacency, no reverse Loop, no same-node double-count"]
        K2 --> K3{"Directed edge already in active_edges?"}
        K3 -- "No (novel event)" --> K4["Raise flag; increment edge_counts[dir_edge]"]
        K4 --> K5["order_edge_trains_fwd_to_rear(); increment train_pair_counts[(fwd, rear)]"]
        K3 -- "Yes (still active)" --> K6["Keep flag raised (do not double-count)"]
        K2 -- "Edge cleared (< 2 trains)" --> K7["Clear flag so next bunching event can retrigger"]
        K5 --> K8["Update Bunching Log (XE · YP) & BunchingLogWindow; click row jumps via display coords & syncs sidebar"]
        K6 --> K8
        K7 --> K8
    end

    subgraph Sidebar["Sidebar & Legends (cta_sidebar.py + cta_widgets.py)"]
        S1["build_map_key_bar() & build_sidebar_key_table() source status colors from cta_config.py"]
        S2["ActiveTrainsSidebar.refresh() (skipped if collapsed, dedup-guarded): filter by line + search, sort 7 cols (incl. Due & Age)"]
        S3["Tag priority: delayed (purple) > stale (red) > aging (yellow) > fresh (green) from last-moved age"]
        S4["ActiveTrainsSidebar.update_detail_card(): run, heading, nearest/next, ETA, prdt, Last Moved, tmst, Smooth speed & delta"]
    end

    subgraph User["User Interaction Events"]
        U1["Drag move: canvas.move('all', dx, dy) — instant shift without static rebuild"]
        U2["Mouse up (drag): _redraw_map(force_static=True)"]
        U3["Mouse up (click): select train & sync Treeview, or toggle Off-mode station pin"]
        U4["Mouse move: hit-test trains / Off-mode stations; update cursor & redraw dynamic"]
        U5["Toggle Smooth / Bunching / Mode / Lines / Bunching Log / Collapse Sidebar"]
    end
```
