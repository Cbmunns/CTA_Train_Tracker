# Chicago CTA 'L' Active Train Map — Long-Term Project Context

*Last updated: 2027-01-01*

---

## 1. Environment & Tooling

- **Local Machine Paths:** Stored separately in `local_env.md` (gitignored) so tracked files contain no personal usernames or local filesystem paths. Read `local_env.md` when running terminal commands on this machine (e.g., if `python` on `PATH` points to the Windows Store stub).
- **Python Runtime:** **Python 3.15.3** with **Tk 9.0.5** (standard library only — `tkinter`, `urllib`, `json`, `threading`, `math`, `unittest`, etc.; no third-party packages required or installed).
- **Standard validation commands** (substitute the local Python executable from `local_env.md` if `python` is not on `PATH`):
  ```powershell
  $files = @(Get-ChildItem -Filter '*.py' | Select-Object -ExpandProperty FullName) + @(Get-ChildItem -Path 'tests' -Filter '*.py' | Select-Object -ExpandProperty FullName)
  python -m py_compile $files
  python -W default -m unittest -v test_cta_app.py
  ```
- **Running the app:**
  - Simulation mode (no key needed): `python cta_map_app.py --simulate`
  - Live CTA API mode (uses local `credentials.py`): `python cta_map_app.py`
- **Version Control:** Git repository on `main` tracking `origin/main`, configured to commit with GitHub's `@users.noreply.github.com` privacy email. Local-only files (`credentials.py`, `credentials.json`, `local_env.md`, `.cta_rate_state.json`, `*.tmp`, `__pycache__/`) are excluded via `.gitignore`.

---

## 2. Hard Rules & Non-Negotiable Constraints

1. **Strict API Rate Limits — NEVER Exceed Under Any Circumstances:**
   - **Per-minute hard cap:** **≤ 30 transactions / 60 seconds** (enforced via monotonic sliding window in `cta_rate_limiter.py` so wall-clock adjustments cannot bypass it).
   - **Daily hard cap:** **≤ 50,000 transactions / UTC day** (CTA base quota, persisted to `.cta_rate_state.json`).
   - All 8 CTA rail lines (`red,blue,brn,g,org,p,pink,y`) are queried in **1 transaction per poll** via `ttpositions.aspx?outputType=JSON`. Default polling cadence is `10s` (`6 tx/min`, `8,640 tx/day`).
   - Failed HTTP calls still consume quota slots; missing credentials fail **before** acquiring a slot; no silent retries may bypass `RateLimiter`.
2. **Credentials & Local Privacy:**
   - The user maintains their real API key locally in `credentials.py` (gitignored; template is `credentials.example.py`).
   - Machine-specific paths and local environment notes live in `local_env.md` (gitignored); keep all tracked files free of usernames, personal paths, and identifiable machine info.
   - **NEVER read, print, log, modify, or commit `credentials.py`.**
   - **NEVER hit the live CTA API from automated tests** — always use fake transports / `CTATrainSimulator`.
3. **Test & Production Parity:**
   - Production code and `test_cta_app.py` **must always be updated together** in the same change and validated with `unittest -v test_cta_app.py`.
   - `RATE_LIMIT_SPEC_VERSION` (`"1.0.0"`) and `API_SPEC_VERSION` (`"1.1.0"`) are guarded by parity assertions in `test_cta_app.py`.
4. **Live-Only Train Data:**
   - Scheduled trains (`isSch="1"` or `"sched"` in `flags`) are **strictly excluded** from display and live results.
5. **Visual Style Preference (Do Not Revert):**
   - Keep the **clean white-background map** (`#FFFFFF`) with subtle grid, Lake Michigan (`#EAF4FB`), and Chicago River (`#D5EAF7`). An earlier experiment restyling the app to match the beige official CTA printed system diagram was explicitly **reverted by the user** — do not reintroduce it.
6. **Zero Third-Party Dependencies:**
   - Keep all code 100% Python 3.15 stdlib + `tkinter` unless the user explicitly asks to add packages.

---

## 3. Codebase Architecture & File Inventory

| File | Responsibility |
|---|---|
| `cta_config.py` | High-level user-tweakable configuration variables (what & where each affects): spatial definitions, status thresholds/colors, marker/label scales, Smooth Mode speeds, window/sidebar/zoom defaults, and Simulation fleet defaults. Strictly excludes API keys and hard API transaction / rate-limit mechanics. |
| `cta_internals_config.py` | Low-level engine, corridor geometry, rounded-corner tessellation, spatial-grid, kinematic solver, pixel-pad, and simulator internal constants (what & where each affects). Strictly excludes API keys and hard API transaction / rate-limit mechanics. |
| `rules_and_definitions.md` | Authoritative process-by-process rules and definitions specification organized across all 8 core functions. |
| `cta_time.py` | Zero-dependency `America/Chicago` timezone helpers (`CHICAGO_TZ`, `chicago_now()`, `ensure_chicago_tz()`, `seconds_between()`) using stdlib `ZoneInfo` with a PEP 495 `fold`/`fromutc`-accurate US Central DST fallback on Windows. |
| `cta_logging.py` | Stdlib structured logging (`cta.*` hierarchy) with `RedactingFilter` + `RedactingFormatter` (scrubs `key=...` params from messages, `Exception`/non-string args, and tracebacks) and optional rotating file output (`--verbose`, `--log-file`). |
| `cta_bunching.py` | Pure Tk-independent analytics: `MovementTracker`, `BunchingTracker`, `find_bunched_edge_details()`, `order_edge_trains_fwd_to_rear()`, `is_train_due()`, `age_color()`, `classify_train_tag()`, and `train_sort_key()`. |
| `cta_renderer.py` | `MapViewport` camera transforms, marker sizing/overlap helpers, and two-layer Tkinter `MapCanvasRenderer` (cached static map/tracks/Loop chevrons/nodes/labels + fast dynamic trains/bunching highlights/callouts/pins). |
| `cta_sidebar.py` | Collapsible 7-column sortable `ActiveTrainsSidebar` (table + detail card) and click-to-jump `BunchingLogWindow` popup. |
| `cta_map_app.py` | Tkinter desktop coordinator wiring viewport, renderer, trackers, sidebar, Bunching Log, resilient Smooth Mode 60 fps tick loop, thread-safe simulator lock, `_mode_generation` + per-mode single-flight fetch locks, and CLI (`--simulate`, `--poll-seconds`, `--verbose`, `--log-file`). |
| `cta_labels.py` | Pure Tk-independent label & callout solver: single-pass station axis map, anti-bunching station layout, 45° rotated E/W labels, 64 px viewport spatial grids, `≤ 42 px` leader cap, progressive `Auto` zoom tiers, `choose_callout_box()` for highlighted train ID cards. |
| `cta_network.py` | Static CTA 'L' network data: official line codes, stations, `STATIONS_BY_ROUTE`, `LINE_TRACKS`, octilinear `DISPLAY_COORDS`, `VIRTUAL_NODES`, `DISPLAY_TRACK_SEQUENCES`, `Y_MERGE_DRAW_SLICE`, `LOOP_ONE_WAY_ARROWS`, `LOOP_LABEL_SIDE`, compact station name aliases, Lake/River outlines, `GEO_LABELS` (colors & map bounds sourced from `cta_config.py`). |
| `cta_motion.py` | Pure ETA-guided Smooth Mode kinematics (all tunable speeds/horizons/thresholds sourced from `cta_config.py`): `TrackSegmentGeometry` arc lengths (`bisect_right`), shared `infer_track_direction_sign()`, linear accel/decel (`2.8 mph/s`), symmetric strict last-moved station-gate holding (`> 0.02 mi`), Rule 2 faster-updating chasing train `+0.05 mi` anti-pass lead cap, Loop hub skip guard, top-speed catch-up (`55 mph`), ETA padding (`12 mph`), active bidirectional 0-delta trim, signed `+/-` offset formatting, `snapshot_results()`. |
| `cta_api.py` | CTA Train Tracker API v1.0 client (`ttpositions.aspx`), shared route validator/deduplicator, dynamic `credentials.py` loader, HTTP/network/timeout error wrapping without leaking URLs, JSON parser (normalizing `pnk -> pink`, handling single-dict `train`, excluding scheduled trains, rejecting non-finite/corrupt coords, deduplicating `train_key`), `train_key()`, countdown/age formatters. Keeps API key loading & hard transaction mechanics separate from `cta_config.py`. |
| `cta_geometry.py` | Pure corridor lane solver (`compute_corridor_lanes`), concentric circular-arc corner tessellator (`round_polyline_corners`, `RoundedPolyline`), fixed non-shifting parallel trunk columns, zero-jog Y-merge alignment, shared spatial constants (`AT_STATION_MILES`, `MOVEMENT_EPS_DEG` from `cta_config.py`), authoritative `infer_track_direction_sign()` & `is_one_way_loop_edge()`, precomputed real-track edge geometry/bearings/miles & monotonic display-slice tables, Haversine distance, bearings, compass & direction labels, full topology `validate_map_data()`. |
| `cta_rate_limiter.py` | Thread-safe hard rate limiter (`≤ 30 tx/min`, `≤ 50,000 tx/day`, monotonic clock, PID-safe atomic JSON daily persistence). Strictly decoupled from `cta_config.py`. |
| `cta_simulator.py` | Realistic CTA-format JSON train simulator (official Appendix C `trDr` mapping across all 8 lines, simulation defaults sourced from `cta_config.py`) with precomputed static track edge distances/bearings for Simulation Mode and tests. |
| `cta_widgets.py` | Shared status color constants & dynamic Map Key bar / Sidebar Key table builders (sourced from `cta_config.py`). |
| `cta_data.py` | Backwards-compatible re-export facade over `cta_network.py` and `cta_geometry.py`. |
| `test_cta_app.py` + `tests/` | Synchronized modular validation suite (`tests/test_config_and_rules.py`, `test_rate_limiter.py`, `test_api_and_simulator.py`, `test_geometry_and_labels.py`, `test_motion.py`, `test_bunching_and_tracking.py`, `test_gui.py`) aggregated by `test_cta_app.py` so both `unittest test_cta_app.py` and `unittest discover -s tests` run every check. |
| `program_flowcharts.md` | Detailed source-verified Mermaid flowcharts covering the 7 core subsystems. |
| `misses.md` | Codebase review audit log: rules/definitions verification and concrete bugs/inconsistencies caught and fixed. |
| `README.md` | User-facing setup, gitignored local files guide, run commands, and file overview. |
| `credentials.example.py` | Template showing `CTA_API_KEY` format. |

---

## 4. Chronological Operations & Change Log (with Model & Thinking Effort)

### Phase 1 — Core App, Visuals, Controls & Modular Refactor
*Performed by: **Gemini Neon (High thinking effort)***

1. **Initial Application & Rate Limiter:** Built `cta_rate_limiter.py`, `cta_api.py`, `cta_data.py`, `cta_simulator.py`, `cta_map_app.py`, `credentials.example.py`, `.gitignore`, `README.md`, and synchronized `test_cta_app.py` enforcing `≤ 30 tx/min` and `≤ 50,000 tx/day` with dynamic `credentials.py` loading.
2. **Python 3.15.3 / Tk 9.0.5 Validation:** Adapted to Python 3.15.3 and Tk 9.0.5 (handling Tk 9 color objects via `str(...)`, cancelling `after()` loops cleanly in `destroy()`, and enabling Windows high-DPI awareness).
3. **Track Normalization & Corridor Lanes:** Straightened schematic tracks while keeping stations near true GPS; added non-crossing parallel corridor lanes (`+10%` parallel lane gap); uniform integer line width across all 8 lines (including Yellow outer border); ordered south-of-Loop Roosevelt corridor cleanly as `(O, R, G)`; offset Red North/Clybourn east collinearly between Clark/Division and Fullerton; single-line centered circle nodes and multi-line white oval transfer capsules.
4. **Station Labeling Rules:** Implemented axis-aware station placement (E/W above/below, N/S left/right), strict Loop outside-edge rules (west=left, east=right, north=above, south=below), vertical stacking with color-coded dots for close disjoint stations, and zero overlap against neighboring labels and tracks.
5. **Train Visuals & Live Filtering:**
   - Strictly excluded scheduled trains (`isSch="1"` / `"sched"` flags).
   - Scaled train dots `+25%` (`TRAIN_SIZE_SCALE = 1.25`), removed always-on floating train labels (highlight-only rich callout card with `[dir]` compass designator), added zoom-gated centered age-seconds counter (`zoom >= 2.2`).
   - Rendered overlapping same-line trains as **`1.5×` larger right-side half-circles** (`HALF_CIRCLE_SIZE_SCALE = 1.5`, `create_arc(..., style=tk.CHORD, extent=-180)`).
6. **Interactive Controls, Legends & Sorting:**
   - `Stations = Off` interactive hover + click-to-pin station names (remembered across `Off ↔ Auto ↔ All`) + `Clear Pins` button.
   - Added Map Key bar, Sidebar Active Trains Key table, and collapsible right-edge `▶/◀ Trains` tab.
   - Added 6-column Active Trains Treeview sorting (`▲`/`▼`) and updated status colors: **Fresh = Green (`#15803D`)**, **Aging = Yellow (`#CA8A04`)**, **Stale = Red (`#DC2626`)**, **Delayed = Purple (`#7E22CE`)**, **Due = Cyan (`#0891B2`)**.
   - *(Note: Briefly styled app after CTA's printed beige diagram, then cleanly reverted at user's request.)*
7. **Full Refactor, Optimization & Anti-Bunching Labels:**
   - Split `cta_data.py` → `cta_network.py` + `cta_geometry.py` (keeping `cta_data.py` facade); extracted `cta_labels.py` and `cta_widgets.py`; removed dead `choose_best_label_placement()`; unified train drawing into `_draw_train_marker()`; configured Treeview tag colors once at startup.
   - Added anti-bunching labels: compact on-map names (`compact_station_name()`), native Tk 9.0 `45°` rotated E/W corridor labels, tight leader-line cap (`MAX_LEADER_REACH_PX = 42.0`) with toolbar `Showing X/Y stops — zoom in for more` hint, progressive `Auto` zoom tiers, tighter disjoint clustering (`16/14/12 px`), and a viewport-clamped **64 px spatial grid**.
   - Performance wins: smooth drag panning via `canvas.move("all", dx, dy)` (`0.59 ms/frame`), `Default/All` redraw cut from `71.4 ms → 20.3 ms` (**3.5× faster**) and leader lines cut from `73` (up to ~290 px) → `28` (`≤ 35.7 px`), cached real-segment matching (`_train_seg_cache`), `STATIONS_BY_ROUTE` lookup, and collapsed-sidebar skip (`27/27` tests passing).

### Phase 2 — Smooth Mode, Obstacle-Free Callouts & 60 fps Animation
*Performed by: **Gemini Helium (High thinking effort)***

8. **Smooth Mode Motion Engine (`cta_motion.py` + UI toggle):**
   - Added `Smooth: Off` / `Smooth: On` toolbar toggle (defaults to `Off`, leaving static behavior and API polling completely unchanged).
   - Built `SmoothMotionController` with real-world `TrackSegmentGeometry` arc lengths, ETA-guided inter-station interpolation (`estimate_eta_position()`), linear acceleration/deceleration (`MAX_ACCEL_MPH_PER_SEC = 2.8 mph/s`), strict station-gate holding until live confirmation (with amber dashed holding ring `COLOR_HOLDING = "#D97706"` added to Map Key), Loop hub repeated-ID guard (`max_station_skip = 4`), and fixed early braking-snap tolerance (`STATION_STOP_EPS_MILES = 0.0002 mi` with `0.88` braking safety margin).
   - Added top-speed catch-up (`55 mph`) and timing padding (`12 mph`), then refined `_compute_target_cruise_mps()` to actively drive signed delta toward **`0.00 mi`** in **both** directions (accelerating when behind true GPS, smoothly trimming speed down when ahead of true GPS while ETA is active, and cruising to hold at the gate if ETA expired).
   - Added signed `+/-` distance between smooth position and last true GPS report (`offset_from_true_miles`, `format_smooth_offset()`, displayed as `Δ ±X.XX mi vs true` in both hover callout and sidebar detail card).
9. **Same-Color Obstacle-Free Train ID Callouts:**
   - Added `choose_callout_box()` in `cta_labels.py` and cached `_static_visual_boxes` + per-route `_static_track_segs_by_route` in `cta_map_app.py`.
   - Highlighted/clicked train ID boxes avoid covering station nodes, station/geo labels, pinned station callouts, **same-color track lines**, and **same-color trains** (while allowed to cover different-color lines and trains so the box stays nearby), connected by a thin dashed leader line in the train's line color.
10. **Higher Smooth Mode Frame Rate (`~60 fps`):**
    - Upgraded Smooth Mode scheduling from `40 ms` (~25 fps) to a drift-compensated **`16 ms` target (`~60 fps`)** while keeping telemetry/sidebar updates throttled at `1 Hz` and API polling untouched (`34/34` tests passing; `0.17 ms` physics / `1.05 ms` total frame cost for 50 trains).

### Phase 3 — Long-Term Context Documentation
*Performed by: **Gemini Neon (High thinking effort)***

11. Created this `context.md` project reference summarizing environment setup, constraints, architecture, chronological changes with model/thinking attributions, and known caveats.

### Phase 4 — Loop & Full-Network Octilinear Layout Redesign
*Performed by: **Gemini Neon (High thinking effort)***

12. **Loop Topology, Line Ordering & Interior Subways (Mockups v1–v4 → Production):**
    - Iterated through interactive HTML/SVG mockups before modifying production code, matching the user's reference Loop topology and station ordering while preserving the clean white-background visual style (`#FFFFFF`).
    - Reordered the elevated Loop concentrically inner → outer as `LOOP_ORDER_INNER_TO_OUTER = ("pink", "org", "g", "p", "brn")` (outer → inner: Brown, Purple, Green, Orange, Pink) and updated `GLOBAL_LANE_ORDER = ("y", "brn", "pink", "p", "red", "org", "g", "blue")`.
    - Moved `State/Lake` (`40260`) off the NE corner onto the North edge (`LOOP_LABEL_SIDE["40260"] = "above"`) aligned vertically with `Harold Washington Library` (`40850`) just west of Red; kept modern CTA East Loop stations (`Washington/Wabash` and `Adams/Wabash`, reflecting CTA's 2017 Randolph+Madison consolidation).
    - Widened the Loop interior cleanly for Dearborn (Blue) and State (Red), extended Blue's NW diagonal past Green & Pink to run straight parallel directly beneath Pink into a 6-line vertical `Clark/Lake` pill, kept straight-west Eisenhower Blue (`LaSalle → Clinton → Forest Park` at `41.8712`), and added subtle Loop interior transfer links (solid `Jackson` tunnel bar + dotted `Lake ↔ Washington` Pedway curve, tagged `loop_transfer_link`).
13. **Full-Network Octilinear Corridors, Concentric Rounded Corners & Seamless Y-Merges:**
    - Extended octilinear straight corridors and concentric circular-arc rounded corners (`round_polyline_corners()`, `RoundedPolyline`) across all 8 lines / 144 stations (every station within `≤ 0.0102°` of real WGS84 GPS, well under the `0.015°` guardrail), with denser uniform parallel lane spacing (`line_width + 1.5 / 2.1 px`).
    - Locked **North Main** (`Armitage → Fullerton → Diversey → Wellington → Belmont → Wilson → Granville`, `NORTH_MAIN_NODE_IDS`) to fixed non-shifting vertical columns (`Brown = -1`, `Purple = 0`, `Red = +1`) with level horizontal pills and routed **Brown** straight west out of `Belmont` directly to `Southport → Paulina` (zero overlap).
    - Locked **Roosevelt** (`ROOS_TRUNK_NODE_IDS`) to dead-straight vertical `(Red = 0, Orange = +1, Green = +2)` through `Harrison`, `Roosevelt`, `Cermak-McCormick`, and `35th-IIT`, and forced east-facing normals on `(_SE_BEND, _ROOS_N)` so Orange & Green never cross south of Harrison.
    - Eliminated `1.5×` doubled stems at every Y-intersection (`Brown NW`, `Purple NW`, `Pink NW` matching Orange's SE Y-merge, `Orange SE`, and `Green 63rd T-split`) via pixel-exact stem alignment, `Y_MERGE_DRAW_SLICE` draw trimming, low-zoom anti-foldback clamping, and two-pass per-route rendering (all white halos before colored strokes).
14. **One-Way Loop Direction Arrows & Synchronized Test Parity:**
    - Added zoom-gated (`zoom >= 2.8`) crisp white one-way directional chevrons (`LOOP_ONE_WAY_ARROWS`, tagged `loop_direction_arrow`) along all 4 Loop sides for **Brown (counter-clockwise)** and **Purple, Orange, and Pink (clockwise)**, leaving two-way **Green, Red, and Blue** unmarked.
    - Updated `cta_data.py` exports, `cta_labels.py` axis detection on `RoundedPolyline.raw_points`, and `test_cta_app.py` (including new `test_loop_arrows_transfer_links_y_merges_and_rounded_corridors`, **35/35** tests passing).

### Phase 5 — Privacy Separation, Git Setup & Full-Codebase Review / Optimization
*Performed by: **Gemini Neon (High thinking effort)** (privacy separation, README, full refactor) & **Gemini Helium (High thinking effort)** (Git setup & GitHub push)*

15. **Local Privacy & Version Control:** Separated machine-specific paths into gitignored `local_env.md`, documented gitignored local files in `README.md`, initialized Git on `main` with GitHub's noreply email (local + global), and pushed the initial version (`e35300c`) and refactored version (`128c6b8`) to `origin/main`.
16. **Comprehensive Refactor, Bug Fixes & Optimizations:**
    - `cta_rate_limiter.py`: PID-scoped atomic `.tmp` writes with automatic cleanup on `OSError`.
    - `cta_api.py`: Added canonical `train_key()` helper, module-level `frozenset` flags, and shared `_validate_routes()` normalizing/deduplicating routes before quota acquisition in both `__init__` and `fetch_train_positions()`.
    - `cta_simulator.py`: Precomputed static `_SIM_EDGES` (segment miles + forward/reverse bearings) and promoted default train/run tables to module constants while preserving exact seeded determinism.
    - `cta_geometry.py`: Precomputed `_REAL_TRACK_EDGES` (eliminating repeated trig/lookups in `match_train_to_real_segment()` & `snap_to_line_track()`) and monotonic `_REAL_TO_DISPLAY_SLICE` (O(1) Loop-safe display span lookup in `project_train_to_screen_lane()`); decomposed `compute_corridor_lanes()` into `_resolve_segment_offset()` + `_apply_y_merge_anti_foldback()`; extended `validate_map_data()` to validate `DISPLAY_TRACK_SEQUENCES`, `Y_MERGE_DRAW_SLICE`, `VIRTUAL_NODES`, and `LOOP_ONE_WAY_ARROWS`.
    - `cta_motion.py`: Switched `edge_and_t()` to `bisect_right`, named kinematic pacing constants, shared `train_key()`, and added `SmoothMotionController.snapshot_results()`.
    - `cta_labels.py`: Added single-pass `_compute_all_station_axes()` (cutting ~36,000 inner iterations to ~250 per static redraw) and extracted `_build_collision_grids()`.
    - `cta_widgets.py`: Extracted `_draw_key_icon()` and removed dead `"selected"` branch.
    - `cta_map_app.py`: Removed unused imports/dead alias; added zero-Tcl `_make_projector(w, h)` closures for redraws; grouped `find_overlapping_same_line_indices()` by route using squared distances; fixed collapsed-sidebar guard in `_refresh_sidebar()` / `_update_detail_card()`; cleared `hovered_train_key` on mode switch; eliminated double dynamic redraws on poll arrival and 60×/sec dict copies in `_tick_loop()`; decomposed static/dynamic map layers and unified train status ring styling via `_ring_style()`.
    - `test_cta_app.py`: Strengthened collapsed-sidebar test and added tests for pre-quota route validation/deduplication, monotonic Loop return-leg projection, and `snapshot_results()` (**37/37** tests passing; `static_all` median `24.79 ms → 21.54 ms`, `smooth_60fps` median `1.14 ms → 1.00 ms`, `parse+sim` `4.32 ms → 2.58–3.69 ms`).

### Phase 6 — Subsystem Flowcharts, Movement Tracking & Timestamp Clarity
*Performed by: **Gemini Helium (High thinking effort)***

17. **Core Subsystem Flowcharts:** Added `program_flowcharts.md` documenting 7 core subsystems (startup/event loop, rate limiter, API client/simulator, geometry/corridor lanes, Smooth Mode kinematics, label/callout solver, and two-layer rendering/UI) with source-verified Mermaid diagrams.
18. **Client-Side Movement Tracking & Timestamp Clarification:**
    - Added `_train_movement` (`train_key -> (last_lat, last_lon, last_moved_ts)`, threshold `MOVEMENT_EPS_DEG = 1e-5` ~1 m) plus `_update_train_movement()`, `_last_moved_ts()`, and `_format_last_moved()` in `cta_map_app.py` (pruning dropped trains on each poll and clearing on mode switch, zero extra API calls).
    - Switched both the zoom-gated in-dot train timer and the Active Trains sidebar `Age` column (display, sort order, and `Fresh`/`Aging`/`Stale` row tags) to **last-moved age**; updated the Map Key text in `cta_widgets.py` to `"Last-moved age (s) in dot (zoomed)"`.
    - Clarified train detail views so all three timestamps are distinct: sidebar detail card shows `Prediction Time (prdt)`, `Last Moved (lat/lon)`, and `API Feed (tmst)`; floating hover/selected callout shows `Prediction Time: HH:MM:SS (<age>)` and `Last Moved: <age>`.
    - Updated `test_cta_app.py` callout assertions and added `test_movement_tracking_and_timestamp_labels` (**38/38** tests passing).

### Phase 7 — Location-Age Visuals, `Due` Column, Strict Smooth Gates & Real-GPS Bunching
*Performed by: **Gemini Helium (High thinking effort)***

19. **Location-Age Migration, `Due` Column & Scaled G/Y/R Arrows:**
    - Audited all Python modules confirming sidebar row tags (`Fresh`/`Aging`/`Stale`), `Age` column display/sort, and zoomed in-dot counters use **last-moved age** (`_last_moved_ts()`), keeping `prdt` only for explicit Prediction Time details, Smooth Mode ETA interpolation, and raw API/sim schema.
    - Updated `cta_widgets.py` legend copy (`moved < 45s`, `moved 45–89s`, `moved ≥ 90s`), removed `COLOR_DUE` and the `"due"` row tag, and updated `cta_api.py`'s `format_age_timer()` docstring.
    - Added a centered sortable **`Due`** column in the Active Trains sidebar (`("run", "line", "dir", "nearest", "next_arr", "due", "age")`, `_is_train_due()`), widening the sidebar (`490 → 520`, `minsize 380 → 400`).
    - Replaced black train direction arrows with **G/Y/R last-moved-age arrows** (`_age_color()`, `0.9 px` white outline, tagged `"train_arrow"`) scaled up **50%** (`ARROW_SIZE_SCALE = 1.50`) for both full circles and `1.5×` half-circles.
20. **Shared `±0.02 mi` At-Station Definition & Strict Smooth Mode Rules:**
    - Added `AT_STATION_MILES = 0.02`, `_REAL_EDGE_MILES`, `get_real_edge_miles()`, `get_real_edge_bearing()`, and `get_real_edge_display_points()` in `cta_geometry.py` (re-exported via `cta_data.py`).
    - **Rule 1 (Strict Gate):** Tightened `_resolve_gate_station()` and `sync_trains()` in `cta_motion.py` so trains cannot pass a station until their last-moved location is **strictly past `AT_STATION_MILES` (`> 0.02 mi`)** beyond that station (no premature `next_station_id` skips or edge-boundary unlocks). Kept `STATION_STOP_EPS_MILES = 0.0002` solely for smooth braking stop snap.
    - **Rule 2 (`+0.05 mi` Anti-Pass Cap):** Added `last_lat`, `last_lon`, `last_moved_at`, rolling `move_times` (`MOVE_WINDOW_SECONDS = 180.0`), `_updates_more_often()`, and `_compute_anti_pass_ceilings()` (`LEAD_PASS_BUFFER_MILES = 0.05`) so a faster-updating chasing train closing from behind may push a held lead train past its current station gate by **at most `0.05 mi`** ahead of the chaser until the lead train's own last-moved location updates.
21. **Real-GPS Bunching Detection, Highlights, Toggle & Click-to-Jump Counters:**
    - Added `find_bunched_edge_details()` / `find_bunched_edges()` grouping same-line, same-direction trains occupying the same directed station pair `(route_code, from_id, to_id)` (trains within `±AT_STATION_MILES` count toward both adjacent edges meeting that node).
    - Evaluated **once per poll** in `_update_bunching_state()` strictly from **real last-location GPS** (`_get_cached_seg_match(tr)`), completely independent of Smooth Mode coordinates.
    - Added edge-triggered hysteresis (`_active_bunched_edges`): each directed edge raises a flag and increments `_edge_bunching_counts` once per novel event until it clears (`< 2` trains) and retriggers. Consecutive **(forward, rear)** pairs (`_order_edge_trains_fwd_to_rear()`) increment `_train_pair_bunching_counts[(fwd, rear)]` separately.
    - Rendered bunched edges on the dynamic layer in dark-rimmed **neon yellow** (`COLOR_BUNCHING = "#EFFF00"`) with an outward dark-outlined pointer arrow (`_polyline_midpoint_and_normal()`), controlled by a toolbar **`Bunching: On/Off`** toggle (default `On`) and **`Bunching Log (XE · YP)`** popup window with click-to-jump navigation (`_focus_bunched_edge()`, `_focus_train_pair()`) and `Reset Counts`.
    - Updated `test_cta_app.py` with `test_strict_gate_and_anti_pass_lead_buffer` and `test_bunching_highlight_arrow_and_toggle` (**40/40** tests passing).

### Phase 8 — Rules Audit, Bug-Fix Refactor & Hot-Path Optimization
*Performed by: **Gemini Neon (High thinking effort)***

22. **Full Rules Audit & Edge-Case Fixes (documented in `misses.md`):**
    - Consolidated `MOVEMENT_EPS_DEG = 1e-5` alongside `AT_STATION_MILES = 0.02` in `cta_geometry.py` (re-exported via `cta_data.py`), removing duplicate definitions across modules.
    - Fixed Smooth Mode Rule 1 boundary asymmetry in `_resolve_gate_station()` (enforcing `±0.02 mi` symmetrically on both start and end nodes of an edge), Rule 2 premature same-station push (`chaser_cap > lead.gate_s_miles` + pruning `active_pushers`), and Smooth Mode toggle preserving `_train_movement` timestamps via `movement_timestamps`.
    - Fixed Bunching double-highlighting/double-counting when 2+ trains sit together at the exact same intermediate station node (suppressing the departing edge when all trains remain confined to its start node and are already bunched on the incoming edge), fixed `find_bunched_edge_details()`'s type annotation, switched `_focus_train_pair()` to rendered display coordinates (`_train_display_latlon()`) with sidebar refresh on filter re-enable, and cancelled `_fit_after_id` cleanly in `destroy()`.
23. **Refactors, Optimizations & Regression Verification:**
    - Added `_bunched_edge_geom_cache` (invalidated on static redraw) and shared `_draw_route_stroke()` in `cta_map_app.py`; precomputed the 180s `cutoff` once per `step_all()` and skipped single-train track groups in `cta_motion.py`.
    - Added regression tests covering all fixes in `test_cta_app.py` (**40/40** passing in ~7.9s, zero warnings; benchmarks on 50 trains: `static_all` `19.60 ms`, `smooth_physics` `0.18 ms`, `smooth_frame` `0.97 ms`, `bunching_eval` `0.077 ms`).
24. **Authoritative Direction Fix for Opposite-Direction Bunching (`misses.md` #7):**
    - Added shared `infer_track_direction_sign()` and `is_one_way_loop_edge()` in `cta_geometry.py` (prioritizing one-way Loop rules → official CTA Appendix C `trDr` `"1"`/`"5"` → unambiguous `next_station_id` → compass heading) so opposite-direction trains cannot trigger or maintain bunching even on `heading=0`, curved tracks, or identical station coordinates.
    - Extended `_train_seg_cache` keys with `(tr_dr, next_station_id)`, prevented reverse adjacency onto one-way Loop edges at hubs, unified `cta_motion._infer_direction_sign()`, aligned `cta_simulator.py` Orange/Pink `trDr`, and added regression tests in `test_cta_app.py` (**40/40** passing).

### Phase 9 — Rules Specification & Centralized Configuration Rework (`dev` branch)
*Performed by: **Gemini Neon (High thinking effort)***

25. **Centralized Config & Core-Function Rules Specification:**
    - Created `rules_and_definitions.md` documenting all operational rules, domain definitions, and hard invariants separated across 8 core functions.
    - Created `cta_config.py` centralizing all adjustable variables across spatial definitions, status thresholds/colors, corridor rendering, train/bunching visuals, Smooth Mode kinematics, label/callout solver, desktop UI/timing, and Simulation defaults — each labeled with **what** it controls and **where** it affects.
    - Refactored `cta_network.py`, `cta_geometry.py`, `cta_api.py` (only `DUE_THRESHOLD_SECONDS` for display formatting), `cta_widgets.py` (dynamic legend copy tracking centralized thresholds), `cta_simulator.py`, `cta_labels.py`, `cta_motion.py`, and `cta_map_app.py` to reference `cta_config.py`, while keeping `credentials.py`, `cta_rate_limiter.py`, and hard API transaction calls/limits strictly separate.
    - Added `TestCentralizedConfigAndRules` in `test_cta_app.py` enforcing config parity and hard API/credential isolation (**43/43** tests passing).

26. **Modular Architecture Split, Two-Tier Configs, Chicago TZ, Logging & Race Guard (`dev` branch):**
    - Split centralized configuration into high-level user-tweakable `cta_config.py` and low-level engine/algorithm `cta_internals_config.py`, adopting module-qualified `import cta_config as cfg` / `import cta_internals_config as icfg` across all modules (both strictly excluding API keys and hard API transaction/quota mechanics).
    - Decomposed the `CTAMapApp` monolith (~2,650 lines → ~1,150-line coordinator + dedicated modules) into pure Tk-free `cta_bunching.py` (`MovementTracker`, `BunchingTracker`, sorting/classification), `cta_renderer.py` (`MapViewport`, `MapCanvasRenderer`, marker math), and `cta_sidebar.py` (`ActiveTrainsSidebar`, `BunchingLogWindow`).
    - Added `cta_time.py` (zero-dependency `America/Chicago` timezone with pure-stdlib US Central DST fallback on Windows), `cta_logging.py` (stdlib logging with strict API-key `RedactingFilter` + `--verbose` / `--log-file` CLI options), and `_mode_generation` / `_sim_lock` race-condition protection for in-flight polls across Live ↔ Simulation switches.
    - Split `test_cta_app.py` into focused modules under `tests/` (decoupling pure logic tests from Tkinter) while keeping `test_cta_app.py` as a backwards-compatible `load_tests` entrypoint.

27. **Code Review Hardening Pass & Smooth Mode Persistence / `±0.25 mi` Guardrails (`dev` branch):**
    - `cta_logging.py` & `cta_api.py`: Added `_redact_arg()` and `RedactingFormatter` so `Exception` args and tracebacks can never leak `key=...`; wrapped `TimeoutError`, `http.client.HTTPException`, and `OSError` in `default_http_transport()`, closed `HTTPError` handles (`exc.close()`), and raised `from None` to avoid chaining raw URLs.
    - `cta_time.py`: Fixed `_USCentralFallbackTz` to support PEP 495 `fold` and explicit UTC-boundary `fromutc()` across both spring-forward and fall-back DST transitions.
    - `cta_api.py` & `cta_sidebar.py`: Added finite-coordinate validation (`math.isfinite`, rejecting `NaN`/`inf`/non-numeric/zero/out-of-range coords) and `train_key` deduplication in `parse_positions_response()` plus a defensive duplicate guard in `ActiveTrainsSidebar.refresh()`.
    - `cta_map_app.py`, `cta_renderer.py` & `cta_motion.py`: Protected `_tick_loop()` rescheduling with `try/except/finally` + `_closing`, replaced production `assert`s in `_drain_results()` with explicit guards, forwarded worker `exc_info`, cleared `last_response_ts` on mode switch, added per-mode single-flight locks (`_live_fetch_lock` / `_sim_fetch_lock`), unified poll observation timestamps (`movement_now`) across `MovementTracker` and `SmoothMotionController`, made hover callouts deterministically override selected callouts, sorted anti-pass pushing rear-to-front for deterministic 3+ train chains, and returned isolated copies from `step_all()`.
    - `cta_config.py`, `cta_motion.py` & `cta_map_app.py`: Added hard `±0.25 mi` (`FAR_DELTA_THRESHOLD_MILES`) Smooth Mode delta overrides — complete stop (`0.0 mph`, `"Stopped"`) when `> +0.25 mi` ahead of true last location and `3×` cruise speed (`FAR_BEHIND_SPEED_MULTIPLIER = 3.0`) when `< -0.25 mi` behind — and made Smooth Mode state **persistent** across Realtime ↔ Smooth toggles via always-on poll sync + `advance_by()` sub-stepping (**53 / 53** tests passing with `-W default`, zero warnings).

---

## 5. Technical Gotchas & Helpful Long-Term Notes

- **Windows Timer Granularity:** Tkinter `after(16, ...)` on Windows is subject to the OS ~15.6 ms timer tick, yielding ~50–60 fps in Smooth Mode (and zero noticeable CPU load since each frame takes ~1 ms).
- **Tk 9.0 Quirks:**
  - `canvas.create_text(..., angle=45)` works natively and matches `rotated_45_label_bbox()` in `cta_labels.py` within ~1 px.
  - `Treeview.tag_configure(..., "foreground")` returns a Tcl color object in Tk 9.0 — coerce with `str(...)` when comparing in tests.
  - `Treeview.move(key, "", idx)` requires maintaining a parallel `current_order` list during column sorts so ordering stays exact.
- **Loop Repeated Station IDs:** Brown (`40460`), Purple (`40460`), Orange (`41400`), and Pink (`41160`) each visit their Loop entry/exit hub station twice in `LINE_TRACKS`. Both `project_train_to_screen_lane()` and `cta_motion._resolve_gate_station()` handle this explicitly — preserve `max_station_skip` when editing track logic.
- **`RoundedPolyline`, Y-Merge Draw Trimming & Fixed Trunk Columns:**
  - `compute_corridor_lanes()` returns `RoundedPolyline` (a `list` subclass) carrying `.node_indices` (for 1:1 `project_train_to_screen_lane()` projection along rounded arcs), `.raw_points` (for `determine_station_axis()` and Loop chevron placement), and `.drawable_points()` (`Y_MERGE_DRAW_SLICE` stops canvas drawing at `_WELLS_JOIN`, `_SE_JOIN`, `_PINK_STEP_E`, and starts Green seg 1 at `_G_63_JOIN` so Y-stems stay strictly `1.0×` width while full sequences remain intact for train projection).
  - Preserve the explicit east-facing normal override on `(_SE_BEND, _ROOS_N)` in `_canonical_screen_normal()` and the fixed column sets (`NORTH_MAIN_NODE_IDS`, `ROOS_TRUNK_NODE_IDS`, `WELLS_STEM_NODE_IDS`, `SE_STEM_NODE_IDS`, `LAKE_WEST_NODE_IDS`) when editing corridor geometry so diagonal connectors and parallel trunks stay non-crossing and level.
- **Precomputed Geometry & Simulator Tables:** `_REAL_TRACK_EDGES` and `_REAL_TO_DISPLAY_SLICE` (`cta_geometry.py`), `_SIM_EDGES` (`cta_simulator.py`), and `TRACK_GEOMETRIES` (`cta_motion.py`) are built once at import time from `cta_network.py`. Always keep `LINE_TRACKS`, `DISPLAY_TRACK_SEQUENCES`, `Y_MERGE_DRAW_SLICE`, and `LOOP_ONE_WAY_ARROWS` synchronized — `validate_map_data()` enforces monotonic real→display mapping and bounds automatically.
- **Zero-Tcl Redraws & Collapsed Sidebar Guard:** `_redraw_map()` constructs a per-frame `_make_projector(w, h)` closure to avoid repeated `winfo_width()`/`winfo_height()` Tcl calls, and `_refresh_sidebar()` / `_update_detail_card()` early-return while `sidebar_visible` is `False` (`_toggle_sidebar()` refreshes both when expanded).
- **Two-Tier Shared Config (`cta_config.py` & `cta_internals_config.py`):** High-level user-tweakable values live in `cta_config.py` and low-level engine/geometry/layout/solver constants live in `cta_internals_config.py` (imported as `cfg` / `icfg`). API keys (`credentials.py`) and hard API transaction/quota mechanics (`cta_rate_limiter.py`, `cta_api.py`) are strictly excluded from both config files.
- **Current Test Status:** **53 / 53** modular tests under `tests/` (run via `test_cta_app.py` or `unittest discover -s tests`) pass with `-W default`, zero warnings, and zero live network calls.
