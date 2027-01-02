# Chicago CTA 'L' Active Train Map — Rules & Definitions

*Authoritative operational rules & invariants by core function. User-tweakable settings live in [config/cta_config.py](../config/cta_config.py); low-level solver constants live in [config/cta_internals_config.py](../config/cta_internals_config.py). Credentials (`credentials.py` at repo root) and hard quota/transport mechanics (`backend/cta_rate_limiter.py`, `backend/cta_api.py`) are strictly excluded from both.*

---

## 1. API Access, Credentials & Hard Rate Limiting
**Modules:** `backend/cta_rate_limiter.py`, `backend/cta_api.py`, `credentials.py` (gitignored at repo root)

- **Caps:** `MAX_TX_PER_MINUTE = 30` over a rolling `WINDOW_SECONDS = 60.0` **monotonic** window; `MAX_TX_PER_DAY = 50,000` per UTC day persisted atomically via PID-scoped `.tmp` + `replace()` in `.cta_rate_state.json` (cleaning up `.tmp` on `OSError`).
- **Single-Call Batching:** All 8 lines (`red,blue,brn,g,org,p,pink,y`) fetch in **1** `ttpositions.aspx?outputType=JSON` call per poll; UI poll interval clamps `>= MIN_SAFE_POLL_INTERVAL_SECONDS` (`2.0s`), with a UI `Poll` slider adjustable in `1s` increments across `2–10s` (never overriding active rate-limit backoff).
- **Pre-Quota Validation & Counting:** Missing/placeholder keys (`CredentialsError`) and invalid/empty routes (`ValueError`) fail **before** acquiring quota. Quota is acquired **before** HTTP transport so failed calls consume slots; no silent retries bypass `RateLimiter`.
- **Error Wrapping & Privacy:** `default_http_transport()` wraps `HTTPError`, `URLError`, `TimeoutError`, `HTTPException`, and `OSError` into redacted `CTAAPIError` (`from None`, closing `HTTPError` handles). Never read, log, or commit `credentials.py`; automated tests never hit live endpoints.
- **Spec Lock:** `RATE_LIMIT_SPEC_VERSION` (`"1.0.0"`) and `API_SPEC_VERSION` (`"1.1.0"`) stay synchronized with `tests/test_config_and_rules.py`.

## 2. Data Ingestion, Live Filtering & Movement Tracking
**Modules:** `backend/cta_api.py`, `backend/cta_time.py`, `backend/cta_logging.py`, `backend/cta_simulator.py`, `engine/cta_bunching.py`, `frontend/cta_map_app.py`

- **Canonical Key:** `train_key = "<route_code>:<run_number>"`.
- **Live-Only Exclusion:** Drop any item with truthy `isSch`/`issch`/`isScheduled`/`is_scheduled` (`1`/`true`/`yes`) or `"sched"` in `flags`; count drops in `skipped_scheduled_count`.
- **Sanitization & Deduplication:** Normalize `pnk -> pink`; coerce single-dict `route`/`train` to lists; drop missing, non-finite (`NaN`/`inf`), zero, or out-of-range coordinates (`|lat|>90`, `|lon|>180`); default bad headings to `0.0`; deduplicate repeated `train_key` entries per poll (keeping fresher `prediction_time`), plus defensive dedup in `ActiveTrainsSidebar.refresh()`.
- **Three Distinct Timestamps:** `prdt` (server prediction time, used for explicit Prediction Time display & ETA), **Last Moved** (client-side timestamp when `(lat, lon)` changes `> MOVEMENT_EPS_DEG = 1e-5°`, used for all live staleness/age visuals), and `tmst` (API feed timestamp).
- **Timezone, Concurrency & Logging:** Interpret CTA timestamps in `America/Chicago` (`cta_time.CHICAGO_TZ` with PEP 495 `fold`/`fromutc` Windows fallback). Share poll observation timestamp (`obs_ts`) across `MovementTracker` and `SmoothMotionController` (`movement_now`); reset trackers and `last_response_ts` on Live ↔ Simulation switches. Tag background polls with `_mode_generation` (discarding stale results) and guard per-mode single-flight execution via `_live_fetch_lock` / `_sim_fetch_lock`. Scrub all log messages, `Exception` args, and tracebacks via `RedactingFilter` + `RedactingFormatter`.
- **Simulator Parity:** `CTATrainSimulator` emits exact CTA `ttpositions.aspx` JSON (with Appendix C `trDr` and `isSch="0"`).

## 3. Network Topology, Corridor Geometry & Projection
**Modules:** `engine/cta_network.py`, `engine/cta_geometry.py`, `engine/cta_data.py`

- **At-Station Radius:** A train is **at** a station when track distance to that station node is `<= AT_STATION_MILES` (`0.02 mi`).
- **Geographic Fidelity:** True WGS84 `STATIONS` coords drive Haversine math & GPS snapping; schematic `DISPLAY_COORDS` stay within `MAX_DISPLAY_COORD_DRIFT_DEG` (`0.015°`).
- **Authoritative Direction (`infer_track_direction_sign`):** Strict priority: (1) one-way elevated Loop interior/exit edges (`a_id in LOOP_NODE_IDS`; `brn` CCW, `p`/`org`/`pink` CW; entry stems remain two-way so outbound Lake/Wells/Wabash trains stay outbound) → `+1`; (2) observed real GPS displacement bearing (`>= 0.03 mi`, aligned `<= 60°` to track) overriding stale API `trDr`; (3) CTA Appendix C `trDr` (`"1"`/`"5"`), unless both unambiguous `next_station_id` and non-zero aligned `heading_deg` agree against it; (4) `next_station_id`; (5) `heading_deg` alignment. Shared `_find_closest_real_edge()` backs both `match_train_to_real_segment()` and `snap_to_line_track()`. `project_train_to_screen_lane()` queries `RoundedPolyline._edge_arc_cache` (via `_compute_span_arc_table()` + `bisect_left`) and orients arrows directly along the display polyline from `dir_sign` so sharp schematic corners never flip arrows 180° or allocate per-frame segment lists.
- **Non-Crossing Lanes & Y-Merges:** Loop inner→outer `("pink","org","g","p","brn")`; outside `GLOBAL_LANE_ORDER = ("y","brn","pink","p","red","org","g","blue")`; fixed columns on North Main, Roosevelt, and Wells/SE/Lake West stems; forced east normal on `(_SE_BEND, _ROOS_N)`. `Y_MERGE_DRAW_SLICE` trims canvas strokes while retaining full hub sequences for 1:1 train projection. `validate_map_data()` guards topology invariants.

## 4. Smooth Mode Kinematics Engine
**Module:** `engine/cta_motion.py` (driven by `frontend/cta_map_app.py`)

- **Zero Extra API Calls & Persistence:** Pure client-side (~60 fps Smooth / 1 Hz Realtime background `advance_by()` sub-steps `<= MAX_DT_SECONDS = 0.25s`). `TrackSegmentGeometry._locate_edge_t()` centralizes `bisect_right` arc-length interpolation for `edge_and_t()` and `station_position()`. Polls always sync `SmoothMotionController`; toggling Realtime ↔ Smooth switches only the display without resetting or recalculating positions, velocities, gates, or movement history (only Live ↔ Simulation resets it).
- **Rule 1 — Strict Symmetric Station Gate:** Never pass a station until last-moved real GPS is strictly `> AT_STATION_MILES` (`0.02 mi`) past it (checked symmetrically on both edge endpoints; immune to premature `next_station_id` jumps and repeated Loop hub IDs). Reaching the gate decelerates linearly (`<= 5.6 mph/s`, `BRAKE_SAFETY_FACTOR = 0.88`) to `0.0 mph` (`Holding`).
- **Rule 2 — Faster-Updating Chaser `+0.05 mi` Anti-Pass Cap:** If a rear chaser on the same `(route, seg, dir_sign)` moved more recently and more often in `MOVE_WINDOW_SECONDS` (`180s`), has its own gate strictly ahead of `lead.gate_s_miles`, and is closing from behind (or already pushing), `lead` may advance up to `chaser.s_miles + 0.05 * dir_sign` (clamped to track bounds) until `lead` moves (clearing pushers). Groups evaluate rear-to-front along `dir_sign` for deterministic 3+ train chains; `step_all()` returns isolated snapshots.
- **2-Station Warp Catch, Hard `±0.25 mi` Guardrails & Delta-to-Zero Pacing:**
  - `>= 2.0` stations (`SMOOTH_WARP_STATIONS_GAP`) away from last true location (checked on both poll sync and step) → immediately warp straight to `verified_s` and resync gate.
  - `delta > +0.25 mi` (`FAR_DELTA_THRESHOLD_MILES`) ahead of true GPS → target `0.0 mph` (`Stopped`, smooth linear brake at `5.6 mph/s` to complete stop until true GPS catches within `<= +0.25 mi`).
  - `delta < -0.25 mi` behind true GPS → target `3×` cruise speed (`FAR_BEHIND_SPEED_MULTIPLIER = 3.0`, `96 mph` nominal, still obeying linear accel at `5.6 mph/s` & gate braking).
  - Within `±0.25 mi`: catch up up to `55 mph` (`-0.25..-0.005 mi`); trim down toward `12 mph` (`0.75×` past `+0.12 mi`) when ahead with active ETA; hard-reset on route/seg/dir change or jump `> 3.5 mi`.

## 5. Real-GPS Bunching Detection & Event Logging
**Modules:** `engine/cta_bunching.py`, `engine/cta_geometry.py`, `frontend/cta_renderer.py`, `frontend/cta_sidebar.py`, `frontend/cta_map_app.py`

- **Definition:** 2+ live trains on the same line and **same authoritative direction** on the same directed edge `(route, from_id, to_id)` (including within `±0.02 mi` of either endpoint). Evaluated once per poll strictly from real GPS (Smooth-independent).
- **Guards:** Opposite-direction trains never bunch (uses `infer_track_direction_sign()` + `(tr_dr, next_station_id)` cache key). Reverse adjacency onto one-way Loop edges is forbidden. Suppress departing `(u, v)` when all participating trains are confined to `u` (`<= 0.02 mi`) and already bunched on incoming `(prev, u)`.
- **Hysteresis & UI:** Edge-triggered counters (`edge_counts`, consecutive forward/rear `train_pair_counts`) increment once per inactive→active transition until the edge clears (`< 2` trains). Render neon yellow (`COLOR_BUNCHING`) **below** `station_node` items with an outward pointer arrow **above** station nodes; `Bunching: Off` hides visuals only; `Bunching Log` (`BunchingLogWindow` with vertical scrollbars on both trees) clicks re-enable hidden lines, refresh sidebar, zoom `>= 5.0`, and center on schematic display coords.

## 6. Station Labeling & Obstacle-Free Train Callouts
**Modules:** `engine/cta_labels.py`, `engine/cta_bunching.py`, `frontend/cta_renderer.py`, `frontend/cta_map_app.py`

- **White Map Style:** `#FFFFFF` canvas, `#EAF4FB` Lake, `#D5EAF7` River.
- **Station Label Modes:** `Auto` (`<1.5` terminals; `<2.6` +transfers; `<4.5` +stops `>=45 px` apart; `>=4.5` all), `All` (all non-colliding stops, reporting hidden count in hint), `Off` (hover previews, click toggles persistent pins across mode changes, `Clear Pins` resets).
- **Placement:** Loop stations obey `LOOP_LABEL_SIDE`; E/W single stops prefer alternating `45°` text; N/S alternate right/left; single-pass `_compute_all_station_axes()` drives full layout while targeted `determine_station_axis()` scans only sequences containing `station_id`; zero overlap with labels, nodes, and tracks via 64 px spatial grids; leaders capped at `MAX_LEADER_REACH_PX = 42 px`.
- **Train & Station Callouts:** Train callouts are highlight-only with deterministic priority **hovered > selected**; `choose_callout_box()` indexes `obstacle_boxes` and track segments into 64 px spatial grids (with stamp deduplication), stays inside viewport, and avoids nodes, labels, pins, **same-color tracks**, and **same-color trains**. Clicking any station node **or its text label** pops up a next-arrivals card showing the **next 3 approaching trains per direction (6 total, zero extra API calls)** computed by `compute_station_next_trains()` (with an `O(1)` `STATION_BY_ID` route pre-filter before segment matching) and positioned to avoid labels, nodes, **all visible trains**, and **same-color track lines** (covering other-colored lines is allowed); clicking away (empty map, a train, outside canvas, same station, or `Escape`) dismisses it.

## 7. Train Visuals, Sidebar Classification & UI Rendering
**Modules:** `frontend/cta_renderer.py`, `frontend/cta_sidebar.py`, `frontend/cta_widgets.py`, `frontend/cta_map_app.py`

- **Age & Due:** Last-moved age: Fresh `<45s` Green, Aging `45–89s` Yellow, Stale `>=90s` Red. `Due` = `is_approaching` or ETA `<= 30s`.
- **Markers:** Full circles `1.25×`; overlapping same-line trains render `1.5×` right-side half-circles; direction arrows `1.5×` colored G/Y/R from last-moved age; in-dot last-moved counter at `zoom >= 2.2` (`<1000s` or `Xm`) using `_counter_measure_cache` to avoid per-frame Tcl font measurements. Outer ring priority: `selected/hovered > holding (dashed amber) > delayed (purple)`.
- **Sidebar, Map Key & Performance:** 7 sortable columns (`Run`, `Line`, `Direction / Dest`, `Nearest Sta`, `Next Sta`, `ETA`, `Age`; `"Due"` displays in `ETA`) that auto-size to header/cell text width (manual separator drag disables auto-size until `Reset Cols` is clicked). `ActiveTrainsSidebar` diffs `(values, tag)` via `_row_cache` and caches detail-card text (`_last_detail_text`) to skip redundant Tcl updates, while `BunchingLogWindow` includes vertical `ttk.Scrollbar`s on both edge and train-pair trees. At launch, the `PanedWindow` sash auto-fits so all sidebar columns and the full map remain viewable side-by-side while remaining freely resizable afterward, and `ResponsiveMapKeyBar` dynamically reflows like-kind paired legend groups (`Stations`, `Train markers`, `Train status rings`, `Selected station rings`, `Bunching`) across rows with subtle group dividers (stacking its header on narrow widths) so every key item remains visible. Row tag priority `delayed > stale > aging > fresh` (`Due` never overrides row color); skip refreshes while collapsed. Two-layer canvas (`MapCanvasRenderer.redraw(RenderState)` with cached static + dynamic redraw), `canvas.move("all", dx, dy)` drag pan, cached telemetry/status/hint widget updates in `cta_map_app.py` (with unused private shims removed), resilient `try/finally` `_tick_loop`, and full `after()` cleanup in `destroy()`.

## 8. Configuration Governance, Privacy & Test Parity
**Modules:** `config/cta_config.py`, `config/cta_internals_config.py`, `tests/`, `test_cta_app.py`, `local_env.md`, `.gitignore`

- **Two-Tier Single Source of Truth:** User-tweakable values in `cta_config.py`, engine constants in `cta_internals_config.py` (module-qualified `cfg`/`icfg`, strictly excluding credentials & hard quota mechanics).
- **Zero Dependencies & Privacy:** 100% stdlib + `tkinter`; no usernames, local paths, or secrets in tracked files.
- **Test Parity:** Production code and `tests/` update together (covering `RoundedPolyline` arc-cache + plain-list fallback + `_find_closest_real_edge()`, spatial-grid `choose_callout_box()` + station-axis parity, `TrackSegmentGeometry` edge/station lookup, `compute_station_next_trains()` route pre-filter, `RenderState` + `_counter_measure_cache`, `BunchingLogWindow` scrollbars, and `ActiveTrainsSidebar` row diffing/detail caching) and pass `py_compile` + `python -W default -m unittest -v test_cta_app.py` (65/65 tests) with zero failures and zero warnings.
