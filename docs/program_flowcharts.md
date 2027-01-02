# Chicago CTA 'L' Active Train Map — Subsystem Flowcharts

*Source-verified Mermaid diagrams (`main` `95e1f7e` + local refactoring).*

| # | Subsystem | Modules | Core Responsibility |
|---|---|---|---|
| 1 | Startup & Event Loop | `frontend/cta_map_app.py`, `backend/cta_time.py`, `backend/cta_logging.py` | CLI, `2–10s` Poll slider, Chicago tz, redacted logging, `_mode_generation` + single-flight locks, cached telemetry/status, resilient `16 ms`/`1000 ms` loop |
| 2 | Hard Rate Limiter | `backend/cta_rate_limiter.py` | Monotonic `<= 30 tx/min`, atomic UTC `<= 50k tx/day` |
| 3 | API Client & Simulator | `backend/cta_api.py`, `backend/cta_simulator.py` | Pre-quota checks, sanitized HTTP/sim transport, live-only/finite/dedup parser |
| 4 | Corridor Geometry | `engine/cta_geometry.py`, `engine/cta_network.py` | Parallel lanes, rounded corners, Y-merge trims, `_find_closest_real_edge()`, `infer_track_direction_sign()`, `RoundedPolyline._edge_arc_cache` projection |
| 5 | Smooth Kinematics | `engine/cta_motion.py` | Persistent background tracking, `_locate_edge_t()` lookup, `>=2` sta warp catch, `5.6 mph/s` accel/decel, `±0.25 mi` stop/`3×` speed, strict `> 0.02 mi` gates |
| 6 | Labels & Callouts | `engine/cta_labels.py` | Progressive zoom tiers, 64 px collision & callout spatial grids, single-pass/targeted station axes, 45° E/W labels, same-color avoidance |
| 7 | Rendering, Bunching & UI | `frontend/cta_renderer.py`, `engine/cta_bunching.py`, `frontend/cta_sidebar.py`, `frontend/cta_widgets.py` | 2-layer `RenderState` canvas + `_counter_measure_cache`, real-GPS `BunchingTracker`, `MovementTracker`, `compute_station_next_trains()` O(1) pre-filter, `BunchingLogWindow` scrollbars, diffed 7-col sidebar |

---

## 1. Startup & Resilient Main Loop (`cta_map_app.py`)

```mermaid
flowchart TD
    A["main(): enable_high_dpi(), parse CLI, configure_logging()"] --> B["CTAMapApp.__init__(): live+sim RateLimiters, single-flight locks, trackers, UI, renderer"]
    B --> C["Schedule _fit_map_to_network() (150ms) & _tick_loop() (200ms)"]
    subgraph Loop["_tick_loop() — try/except/finally guarded by _closing"]
        C --> D["chicago_now() & _drain_results(): drop stale gen != _mode_generation"]
        D -- "ok (FetchResult)" --> E["Update trains, MovementTracker(obs_ts), BunchingTracker, always sync SmoothMotionController(movement_now=obs_ts)"]
        D -- "ratelimit / err" --> F["Back off or log redacted error (with worker exc_info); update status"]
        E --> G{"polling_active & idle & due?"}
        F --> G
        G -- "Yes" --> H["_trigger_fetch(): check creds, non-blocking per-mode lock, spawn cta-api-poll thread"]
        G -- "No" --> I{"self.trains non-empty?"}
        H --> I
        I -- "Yes" --> J["advance_by(dt, now) -> persistent _smooth_results; redraw if smooth_mode & not dragging"]
        I -- "No" --> K{"1 Hz UI due or Realtime?"}
        J --> K
        K -- "Yes" --> L["Update cached telemetry/status, visible sidebar/detail, & Realtime aging redraw"]
        K -- "No" --> M["finally (!closing): schedule 16ms (Smooth) or 1000ms (Realtime)"]
        L --> M
        M --> D
    end
```

---

## 2. Hard Rate Limiter (`cta_rate_limiter.py`)

```mermaid
flowchart TD
    A["__init__(): enforce <=30/min, <=50k/day, window>=60s; load .cta_rate_state.json"] --> B["Lock self._lock & read monotonic_fn()"]
    B --> C["Roll UTC day if changed; popleft window entries <= now - 60s"]
    C --> D{"tx_today >= 50,000?"}
    D -- "Yes" --> E["Block & raise RateLimitExceededError('per_day')"]
    D -- "No" --> F{"len(window) >= 30 or min_interval active?"}
    F -- "Yes & wait_and_acquire" --> G{"Within deadline?"}
    G -- "Yes" --> H["Release lock, sleep(retry_after), retry"]
    H --> B
    G -- "No" --> I["Block & raise RateLimitExceededError('per_minute')"]
    F -- "Yes & acquire" --> I
    F -- "No" --> J["Record monotonic ts, tx_today += 1, PID-scoped atomic .tmp -> replace()"]
```

---

## 3. API Client, Transport, Parser & Simulator (`cta_api.py`, `cta_simulator.py`)

```mermaid
flowchart TD
    A["fetch_train_positions()"] --> B["_resolve_api_key() & _validate_routes() BEFORE quota"]
    B --> C["rate_limiter.acquire() / wait_and_acquire()"]
    C --> D{"Mode?"}
    D -- "Live" --> E["default_http_transport(): HTTPS GET; wrap HTTP/URL/Timeout/IO -> redacted CTAAPIError (from None, close HTTPError)"]
    D -- "Sim" --> F["_simulation_transport() under _sim_lock: advance _SIM_EDGES & build ctatt JSON"]
    E --> G["parse_positions_response(): verify ctatt & errCd=='0', parse America/Chicago tmst"]
    F --> G
    G --> H["Exclude scheduled (isSch / 'sched'); drop non-finite, zero, or out-of-range coords"]
    H --> I["nearest_station(), snap_to_line_track(), dedupe train_key (keep fresher prdt) -> FetchResult"]
```

---

## 4. Corridor Geometry & Projection (`cta_geometry.py`, `cta_network.py`)

```mermaid
flowchart TD
    A["Import: build _REAL_TRACK_EDGES, _REAL_EDGE_BEARINGS/MILES, _REAL_TO_DISPLAY_SLICE, validate_map_data()"] --> B["Static redraw: compute_corridor_lanes()"]
    B --> C["Sort routes per edge (LOOP/GLOBAL order); fixed trunk offsets; forced East normal on (_SE_BEND,_ROOS_N)"]
    C --> D["Intersect offset lines, anti-foldback Y-merge clamps, round_polyline_corners() -> RoundedPolyline"]
    D --> E["Train projection: _find_closest_real_edge() -> match_train_to_real_segment() + infer_track_direction_sign() (Loop > GPS > trDr > next_sid > heading)"]
    E --> F["Lookup _REAL_TO_DISPLAY_SLICE -> bisect_left on RoundedPolyline._edge_arc_cache -> (sx, sy, lane_heading)"]
```

---

## 5. Persistent Smooth Mode Kinematics (`cta_motion.py`)

```mermaid
flowchart TD
    subgraph Sync["sync_trains() (every poll, both Realtime & Smooth)"]
        A1["Match GPS -> verified_s; infer_track_direction_sign(); symmetric +/-0.02 mi _resolve_gate_station()"] --> A2{"Same route/seg/dir within 3.5 mi?"}
        A2 -- "No" --> A3["Init SmoothTrainState (seeded from movement_now / movement_timestamps)"]
        A2 -- "Yes" --> A4["Update ETA; if >=2 stations from verified_s: warp to verified_s; else if moved (>1e-5 deg) & strictly > gate+0.02 mi: advance gate"]
    end

    subgraph Step["advance_by(dt, now) -> sub-steps <= 0.25s -> step_all()"]
        B1["Sort each track group rear->front; compute Rule 2 +0.05 mi anti-pass ceilings"] --> B2{"At gate (<= 0.0002 mi & speed <= accel*dt)?"}
        B2 -- "Yes" --> B3["Hold at eff_gate (0 mph, 'Holding')"]
        B2 -- "No" --> B4["Target speed from delta = (s - verified_s)*dir_sign"]
        B4 -- "delta > +0.25 mi" --> B5["0.0 mph ('Stopped')"]
        B4 -- "delta < -0.25 mi" --> B6["3x cruise speed (96 mph, 'Catching up')"]
        B4 -- "Within +/-0.25 mi" --> B7["ETA baseline + bidirectional delta trim (12..55 mph; 0.75x past +0.12 mi)"]
        B5 --> B8["Cap by braking envelope (0.88 safety); ramp <= 5.6 mph/s; trapezoidal ds; return snapshot_results()"]
        B6 --> B8
        B7 --> B8
    end
```

---

## 6. Station Labels & Callout Solver (`cta_labels.py`)

```mermaid
flowchart TD
    A["select_labeled_stations(): Off / Auto zoom tiers (<1.5, <2.6, <4.5, >=4.5) / All"] --> B["Build 64px track & node collision grids; _compute_all_station_axes() (single-pass); cluster close disjoint stops"]
    B --> C["Priority sort (Loop > terminal > transfer > regular); candidates <= 42px leader reach"]
    C --> D["Loop forced side | E/W alternating 45 deg | N/S alternating right/left -> grid clean check -> PlacedLabelItem or hidden_count"]
    E["choose_callout_box(): index obstacles & track AABBs into 64px spatial grids (obs_grid, seg_grid)"] --> F["Search 9 rings (20..355px) x 16 dirs in viewport; stamp-deduped grid lookup minimizes overlap + 450*track_hits + 0.05*dist"]
```

---

## 7. Two-Layer Rendering, Bunching & Sidebar (`cta_renderer.py`, `cta_bunching.py`, `cta_sidebar.py`)

```mermaid
flowchart TD
    subgraph Canvas["MapCanvasRenderer.redraw(RenderState)"]
        A1["Zero-Tcl make_projector(); rebuild static layer only when viewport/filters/sta_mode change"] --> A2["Static: water/grid, track halos+strokes, Loop chevrons (zoom>=2.8), transfer links, station nodes, labels"]
        A2 --> A3["Dynamic: selected station rings, bunching highlights (below station_node) + pointer arrows (above)"]
        A3 --> A4["Project trains (smooth_results if smooth_mode else GPS); 1.25x dots or 1.5x half-circles + 1.5x G/Y/R arrows + _counter_measure_cache"]
        A4 --> A5["Off-mode station pins; hovered/selected train -> _draw_train_callout() else clicked station -> compute_station_next_trains() O(1) route filter -> _draw_station_callout() (3+3)"]
    end

    subgraph Bunching["BunchingTracker.update() (real GPS only)"]
        K1["find_bunched_edge_details(): same line & authoritative dir, +/-0.02 mi adjacency, no reverse Loop/same-node double-count"] --> K2["Inactive->Active: increment edge_counts & fwd/rear train_pair_counts; refresh BunchingLogWindow (vertical scrollbars)"]
    end

    subgraph Sidebar["ActiveTrainsSidebar (skipped when collapsed)"]
        S1["Filter by line + search, dedup train_key, sort 7 cols, diff via _row_cache & _last_detail_text, auto-size cols & launch sash, tag delayed>stale>aging>fresh"]
    end
```
