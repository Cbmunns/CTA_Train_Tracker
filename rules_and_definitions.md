# Chicago CTA 'L' Active Train Map — Rules & Definitions by Core Function

*Authoritative specification of all operational rules, domain definitions, and hard invariants separated by core process.*

> **Configuration Pointer:** High-level user-tweakable variables live in [cta_config.py](cta_config.py), and low-level engine/geometry/layout/solver constants live separately in [cta_internals_config.py](cta_internals_config.py). **API credentials** (`credentials.py`) and **hard API transaction / rate-limit mechanics** (`cta_rate_limiter.py`, `cta_api.py`) are strictly excluded from BOTH configuration files.

---

## 1. API Access, Credentials & Hard Rate Limiting

**Primary Modules:** `cta_rate_limiter.py`, `cta_api.py`, `credentials.py` (gitignored), `credentials.example.py`

### Definitions
- **API Transaction:** A single outbound HTTP `GET` request to CTA Train Tracker `ttpositions.aspx?outputType=JSON` requesting all configured rail lines (`red,blue,brn,g,org,p,pink,y`) in one combined call.
- **Per-Minute Hard Cap:** `MAX_TX_PER_MINUTE = 30` transactions within any rolling `WINDOW_SECONDS = 60.0` monotonic seconds.
- **Daily Hard Cap:** `MAX_TX_PER_DAY = 50,000` transactions per UTC calendar day (`YYYY-MM-DD`).
- **Rate-Limit State File:** `.cta_rate_state.json` (gitignored), persisting `{utc_day, tx_today, max_per_day, max_per_minute}` across restarts.

### Rules
1. **Strict Separation from Config:** API keys (`CTA_API_KEY`), credential loading, endpoint URLs (`CTA_POSITIONS_URL`), hard rate-limit caps (`MAX_TX_PER_MINUTE`, `MAX_TX_PER_DAY`, `WINDOW_SECONDS`), and HTTP transport calls MUST remain strictly isolated in `credentials.py`, `cta_rate_limiter.py`, and `cta_api.py` — NEVER placed in `cta_config.py` or `cta_internals_config.py`.
2. **Never Exceed Hard Quotas:** Neither the 30 tx/min sliding window nor the 50,000 tx/day UTC cap may ever be exceeded under bursts, multithreaded contention, restarts, or wall-clock changes.
3. **Monotonic Window Enforcement:** The 60-second sliding window MUST use a monotonic clock (`time.monotonic`), preventing wall-clock rollbacks or NTP jumps from bypassing limits.
4. **Atomic Daily Persistence:** Daily counts MUST be written via a PID-scoped temporary file and atomic rename (`tmp_path.replace(...)`), cleaning up `.tmp` files on `OSError` without crashing the UI.
5. **Pre-Quota Validation:** Missing/placeholder credentials (`CredentialsError`) and invalid/empty route lists (`ValueError`) MUST fail **before** acquiring a rate-limit slot.
6. **Failed Calls Count & Zero Hidden Retries:** Rate-limit slots MUST be acquired **before** executing the HTTP transport so failed network/HTTP calls still consume quota. No silent retry loops may bypass `RateLimiter`.
7. **Single-Transaction Multi-Line Polling:** All 8 lines are fetched in 1 transaction per poll. UI polling intervals are clamped to `>= MIN_SAFE_POLL_INTERVAL_SECONDS` (`2.0s`).
8. **Credential & Test Privacy:** Never read, print, log, modify, or commit `credentials.py`. Redact API keys in URLs (`***REDACTED***`). Automated tests MUST NEVER hit the live CTA API (use fake transports / `CTATrainSimulator`).
9. **Spec Parity Lock:** `RATE_LIMIT_SPEC_VERSION` (`"1.0.0"`) and `API_SPEC_VERSION` (`"1.1.0"`) MUST remain synchronized with `test_cta_app.py`.

---

## 2. Data Ingestion, Live Filtering & Movement Tracking

**Primary Modules:** `cta_api.py`, `cta_time.py`, `cta_logging.py`, `cta_simulator.py`, `cta_bunching.py`, `cta_map_app.py`

### Definitions
- **Train Key (`train_key`):** Canonical unique identifier `<route_code>:<run_number>` (e.g., `red:801`).
- **Scheduled Train:** Any feed item where `isSch` / `issch` / `isScheduled` / `is_scheduled` is truthy (`"1"`, `"true"`, `"yes"`) OR whose `flags` string contains `"sched"` (case-insensitive).
- **Live Train:** Any non-scheduled feed item with valid non-zero `(lat, lon)` coordinates on a recognized CTA route.
- **Moved (`MOVEMENT_EPS_DEG`):** A train is considered to have moved on a poll if `|lat - prev_lat| > MOVEMENT_EPS_DEG` or `|lon - prev_lon| > MOVEMENT_EPS_DEG` (`1e-5°`, ~1 meter).
- **Three Distinct Timestamps:**
  1. **Prediction Time (`prdt`):** CTA's server-generated prediction timestamp (fallback to `tmst` if absent). Used for explicit Prediction Time display and Smooth Mode ETA interpolation.
  2. **Last Moved (`lat/lon`):** Client-side timestamp of when the train's reported `(lat, lon)` last changed by `> MOVEMENT_EPS_DEG` (initialized to poll observation time on first appearance). Used for all live staleness/age visuals.
  3. **API Feed (`tmst`):** Top-level timestamp of the CTA API response payload.

### Rules
1. **Strict Live-Only Exclusion:** Scheduled trains MUST be excluded from parsed live results and never displayed on the map or sidebar; their count is tracked in `skipped_scheduled_count`.
2. **Route Normalization, Finite Coordinates & Deduplication:** Normalize `pnk -> pink`; coerce single-dict `route` or `train` JSON entries into single-element lists; drop entries with missing, non-finite (`NaN`/`inf`), zero, or out-of-range coordinates; deduplicate repeated `train_key` entries within a poll (retaining the fresher `prediction_time`), with a defensive duplicate guard in `ActiveTrainsSidebar.refresh()`.
3. **Client-Side Movement Ledger (`MovementTracker`):** On every successful poll, update movement timestamps strictly from reported `(lat, lon)` normalized to `America/Chicago` (`cta_time.py`), share the exact same poll observation timestamp (`movement_now`) with `SmoothMotionController`, prune trains no longer in the feed, and reset the ledger and `last_response_ts` completely on Live ↔ Simulation mode switches (zero extra API calls).
4. **Timezone, Single-Flight Concurrency & Secret-Safe Logging Guards:** All CTA timestamps (`tmst`, `prdt`, `arrT`) MUST be interpreted in `America/Chicago` (`cta_time.CHICAGO_TZ`, with PEP 495 `fold`/`fromutc`-compliant Windows fallback). Every background poll is tagged with `_mode_generation` and serialized per mode via single-flight locks (`_live_fetch_lock` / `_sim_fetch_lock`) so rapid Live ↔ Simulation toggles cannot pile up overlapping network calls, and stale in-flight results are discarded cleanly. All log output (`cta_logging.py`) MUST pass through `RedactingFilter` + `RedactingFormatter` (covering messages, `Exception` args, and tracebacks), and `default_http_transport()` wraps `HTTPError`, `URLError`, `TimeoutError`, `HTTPException`, and `OSError` into redacted `CTAAPIError` without chaining raw URLs.
5. **Simulator Schema Parity:** `CTATrainSimulator` MUST emit payloads matching the exact CTA `ttpositions.aspx` JSON schema (including official Appendix C `trDr` codes and `isSch="0"`) so Simulation Mode and tests exercise the identical production parser and rendering pipeline.

---

## 3. Network Topology, Corridor Geometry & Projection

**Primary Modules:** `cta_network.py`, `cta_geometry.py`, `cta_data.py`

### Definitions
- **Real Track (`LINE_TRACKS`):** Ordered station-ID sequences representing physical CTA rail topology using true WGS84 GPS coordinates on `STATIONS`.
- **Display Track (`DISPLAY_TRACK_SEQUENCES`):** Octilinear schematic sequences combining `DISPLAY_COORDS` (normalized station positions) and `VIRTUAL_NODES` (corridor bends, Loop corners, and Y-merge join anchors).
- **At a Station (`AT_STATION_MILES`):** A train is considered **at** a station when its real-world distance along the track from that station node is `<= AT_STATION_MILES` (`0.02 mi`).
- **One-Way Loop Routes:** Brown (counter-clockwise) and Purple, Orange, and Pink (clockwise) always traverse elevated Loop edges in the forward (`+1`) direction of `LINE_TRACKS`. Green, Red, and Blue operate two-way.
- **`RoundedPolyline`:** Screen-space polyline carrying tessellated rounded points, `node_indices` (1:1 map to display nodes), `draw_slice` (Y-merge trimmed range), and `raw_points` (un-filleted nodes).

### Rules
1. **Geographic Fidelity Guardrail:** Real WGS84 coordinates on `STATIONS` remain untouched for Haversine math and GPS snapping. Every schematic override in `DISPLAY_COORDS` MUST stay within `MAX_DISPLAY_COORD_DRIFT_DEG` (`0.015°`) of real GPS.
2. **Authoritative Travel Direction Priority (`infer_track_direction_sign`):** Travel direction (`+1` or `-1` along `LINE_TRACKS`) MUST be resolved in strict priority order:
   1. One-way elevated Loop edge (`brn`, `org`, `p`, `pink`) → always `+1`.
   2. Official CTA Appendix C operational direction `trDr` (`"1"` vs `"5"`) on all two-way segments (immune to zero/stale headings and 90° curves).
   3. Unambiguous `next_station_id` strictly ahead or behind `edge_idx`.
   4. Compass alignment of `heading_deg` against the precomputed real-edge bearing (`<= 90°` → `+1`, else `-1`).
3. **Non-Crossing Parallel Lane Ordering:**
   - Elevated Loop lanes stack concentrically inner → outer: `LOOP_ORDER_INNER_TO_OUTER = ("pink", "org", "g", "p", "brn")`.
   - Shared corridors outside the Loop follow `GLOBAL_LANE_ORDER = ("y", "brn", "pink", "p", "red", "org", "g", "blue")`.
   - Fixed non-shifting trunk columns are enforced on North Main (`brn = -1`, `p = 0`, `red = +1`), Roosevelt (`red = 0`, `org = +1`, `g = +2`), and Wells/SE/Lake West stems; `(_SE_BEND, _ROOS_N)` forces an east-facing normal so Orange and Green never cross.
4. **Seamless Single-Width Y-Merges:** `DISPLAY_TRACK_SEQUENCES` retains returning hub nodes so `project_train_to_screen_lane()` maps every real edge 1:1 (including Loop return legs), while `Y_MERGE_DRAW_SLICE` trims canvas stroke drawing to prevent `1.5×` doubled Y-stems and clamps low-zoom foldback.
5. **Topology Validation:** `validate_map_data()` MUST verify line colors, station bounds, monotonic real→display slices, `Y_MERGE_DRAW_SLICE` bounds, and `LOOP_ONE_WAY_ARROWS` membership.

---

## 4. Smooth Mode Kinematics Engine

**Primary Module:** `cta_motion.py` (invoked by `cta_map_app.py`)

### Definitions
- **Verified Position (`verified_s_miles`):** Arc-length position (statute miles along `TrackSegmentGeometry`) of the train's latest confirmed real-time GPS report.
- **Station Gate (`gate_s_miles`, `gate_station_id`):** The immediate station ahead of `verified_s_miles` that the train is NOT permitted to pass without live confirmation (except under Rule 2).
- **Signed Offset vs True (`offset_from_true_miles`):** `(s_miles - verified_s_miles) * dir_sign`. Positive (`+`) = smooth position ahead of last true GPS; negative (`-`) = behind last true GPS.
- **Holding State:** Train decelerated to `0.0 mph` at its gate (within `STATION_STOP_EPS_MILES = 0.0002 mi`), awaiting live confirmation past the station.

### Rules
1. **Zero Extra API Calls:** Smooth Mode runs purely client-side (~60 fps, `SMOOTH_FRAME_TARGET_MS = 16 ms`) and NEVER alters API polling cadence or rate limits.
2. **Rule 1 — Strict Symmetric Station Gate:** A train may NEVER pass a station until its last-moved real GPS location is **strictly past `AT_STATION_MILES` (`> 0.02 mi`)** beyond that station.
   - Both the start and end nodes of the matched edge MUST be checked symmetrically against `<= AT_STATION_MILES` so adjacent-edge tie-breaking near a station boundary never unlocks the next station prematurely.
   - Premature API `next_station_id` jumps cannot skip an unpassed gate, and Loop repeated hub IDs (e.g., Merchandise Mart on Brown/Purple) can never unlock the entire Loop.
   - Reaching the gate without live confirmation forces linear deceleration to `0 mph` and `Holding` status; trains never snap backward on initialization or gate holds.
3. **Rule 2 — Faster-Updating Chaser `+0.05 mi` Anti-Pass Lead Cap:** If a chasing train behind a held lead train on the same `(route_code, seg_idx, dir_sign)` track:
   - has moved more recently (`chaser.last_moved_at > lead.last_moved_at`) AND more times within `MOVE_WINDOW_SECONDS` (`180s`) than the lead train,
   - has its own effective gate strictly ahead of `lead.gate_s_miles` (i.e., can actually pass the held station), and
   - is closing from behind (`(chaser.s_miles - lead.s_miles) * dir_sign <= ANTI_PASS_BEHIND_EPS_MILES`) or already pushing the lead,
   then the lead train's effective gate may extend to at most `chaser.s_miles + LEAD_PASS_BUFFER_MILES * dir_sign` (`+0.05 mi`), clamped to track bounds, until the lead train's own GPS moves (which immediately clears `active_pushers` and `push_limit_s_miles`). Groups MUST be evaluated rear-to-front along `dir_sign` so chained pushing (3+ trains) is deterministic regardless of dictionary order, inactive pushers MUST be pruned every tick, and `step_all()` returns an isolated snapshot copy.
4. **Linear Kinematics, No Jumps & Persistent Background Tracking:**
   - All acceleration and deceleration MUST obey `<= MAX_ACCEL_MPH_PER_SEC` (`2.8 mph/s`) using trapezoidal integration and `BRAKE_SAFETY_FACTOR` (`0.88`) so trains brake smoothly to `0 mph` right at the gate.
   - Frame `dt` is clamped to `MAX_DT_SECONDS` (`0.25s`); existing state is preserved across polls unless route/segment/direction changes or position jumps by `> HARD_RESET_GAP_MILES` (`3.5 mi`).
   - Smooth Mode kinematics MUST remain **persistent** across Realtime ↔ Smooth toggles: polls always sync `SmoothMotionController` and 1 Hz Realtime ticks advance it via `advance_by()` (sub-steps `<= MAX_DT_SECONDS`), so toggling between Realtime and Smooth switches only the display without resetting or recalculating smooth positions/velocities. Only Live ↔ Simulation mode switches reset `SmoothMotionController`.
5. **Bidirectional Delta-to-Zero Pacing & Hard `±0.25 mi` Guardrails:**
   - **Far ahead (`delta > +FAR_DELTA_THRESHOLD_MILES`, `> +0.25 mi`):** Target speed drops to **`0.0 mph`** (`Stopped`), decelerating linearly to a complete stop until true GPS catches back up within `<= +0.25 mi`.
   - **Far behind (`delta < -FAR_DELTA_THRESHOLD_MILES`, `< -0.25 mi`):** Target speed boosts to **`FAR_BEHIND_SPEED_MULTIPLIER` (`3×`) cruise speed** (`96.0 mph` nominal, still obeying linear accel and strict station-gate braking) until the gap closes back within `>= -0.25 mi`.
   - **Moderate behind (`-0.25 mi <= delta < -DELTA_DEADBAND_MILES`):** Accelerate up to `MAX_TOP_SPEED_MPH` (`55 mph`) over `CATCHUP_HORIZON_SEC` (`8s`).
   - **Moderate ahead (`+DELTA_DEADBAND_MILES < delta <= +0.25 mi`) while ETA is active:** Smoothly trim speed down over `TRIM_HORIZON_SEC` (`10s`) toward `MIN_CRUISE_MPH` (`12 mph`, or `0.75×` soft floor past `0.12 mi`).
   - **Expired ETA while moderately ahead (`<= +0.25 mi`):** Cruise gently to the gate and hold.

---

## 5. Real-GPS Bunching Detection & Event Logging

**Primary Modules:** `cta_bunching.py`, `cta_geometry.py`, `cta_renderer.py`, `cta_sidebar.py`, `cta_map_app.py`

### Definitions
- **Directed Edge:** `(route_code, from_station_id, to_station_id)` oriented along a train's authoritative travel direction.
- **Bunching:** Two or more live trains on the same line traveling in the **same authoritative direction** occupying the same directed edge (including trains within `±AT_STATION_MILES` of either endpoint node of that edge).
- **Novel Bunching Event:** Transition of a directed edge from inactive (`< 2` trains) to active (`>= 2` trains).
- **Forward / Rear Train Pair:** Each consecutive pair `(ordered[i], ordered[i + 1])` when participating trains on a newly bunched edge are ordered from forward (lead) to rear along the edge vector.

### Rules
1. **Real GPS Only (Smooth-Independent):** Bunching MUST be evaluated once per poll strictly from real last-location GPS (`_get_cached_seg_match`), completely ignoring Smooth Mode interpolated positions.
2. **Same Authoritative Direction Only:** Opposite-direction trains MUST NEVER trigger or maintain bunching, even when reporting `heading = 0`, sitting at identical station coordinates, or traversing curved tracks (enforced via `infer_track_direction_sign()` and `(tr_dr, next_station_id)` in `_train_seg_cache`).
3. **Node Adjacency & Single-Station Anti-Double-Count:**
   - Trains within `<= AT_STATION_MILES` of an intermediate node count toward both compatible adjacent edges meeting that node.
   - Reverse adjacency onto a one-way Loop edge is strictly forbidden.
   - When all participating trains on a departing edge `(u, v)` remain confined to start node `u` (`<= AT_STATION_MILES`) and are already bunched on incoming edge `(prev, u)`, suppress `(u, v)` so one station bunch never double-highlights or double-counts.
4. **Edge-Triggered Hysteresis:** Increment `_edge_bunching_counts[dir_edge]` and `_train_pair_bunching_counts[(fwd, rear)]` **once** when a directed edge transitions to active; do not re-increment until the edge clears (`< 2` trains) and retriggers.
5. **Visual Layering & Navigation:**
   - Render bunched edges in dark-rimmed neon yellow (`COLOR_BUNCHING`) lowered strictly **below** `station_node` items, with an outward dark-outlined pointer arrow rendered **above** station nodes.
   - Clicking any row in the `Bunching Log` popup re-enables hidden line filters (refreshing the sidebar if visible), zooms to `>= BUNCHING_FOCUS_TARGET_ZOOM`, and centers on schematic display coordinates (`get_display_latlon` / `_train_display_latlon`).
   - Toggling `Bunching: Off` hides map highlights/arrows without clearing active flags or event counts.

---

## 6. Station Labeling & Obstacle-Free Train Callouts

**Primary Modules:** `cta_labels.py`, `cta_map_app.py`

### Definitions
- **Station Label Modes:** `Auto` (progressive zoom tiers), `All` (all visible stations that fit without collision), `Off` (static labels hidden; hover previews and click pins stations).
- **Compact Station Name:** Shortened on-map label (strips trailing parenthetical qualifiers like `(Red)` unless disambiguating two identically named stops in a multi-line stack); full official names always remain in hover/sidebar views.

### Rules
1. **Clean White-Background Map Style:** Maintain the `#FFFFFF` map background with subtle grid, `#EAF4FB` Lake Michigan, and `#D5EAF7` Chicago River. Do not restyle to beige printed-map themes.
2. **Progressive `Auto` Zoom Tiers:**
   - `zoom < 1.5`: terminals only.
   - `1.5 <= zoom < 2.6`: terminals + transfer hubs.
   - `2.6 <= zoom < 4.5`: add intermediate stops spaced `>= 45 px` apart.
   - `zoom >= 4.5`: all visible stops.
3. **Axis, Loop & Zero-Overlap Placement:**
   - Loop stations MUST strictly honor `LOOP_LABEL_SIDE` (west=left, east=right, north=above, south=below) and never cluster across opposite Loop sides.
   - East/West corridor single stops prefer alternating `45°` rotated labels (`sw`/`ne`); North/South corridors alternate right/left horizontally.
   - Every placed label MUST have zero overlap with other placed labels, station nodes, and track segments (checked via `64 px` viewport spatial grids + Liang-Barsky tests) and stay within `MAX_LEADER_REACH_PX` (`42.0 px`). Labels exceeding the cap are omitted and reported in the toolbar hint (`Showing X/Y stops — zoom in for more`).
4. **Interactive `Off`-Mode Pins:** Clicking a station in `Off` mode toggles a persistent pin remembered across `Off ↔ Auto ↔ All`; `Clear Pins` clears all pins.
5. **Highlight-Only Obstacle-Free Train Callouts:**
   - Never draw always-on floating train labels; render the rich detail card ONLY for the hovered or selected train, with deterministic priority **hovered > selected** regardless of train list order.
   - `choose_callout_box()` MUST avoid covering station nodes, station/geo labels, pinned station callouts, **same-color track lines**, and **same-color trains** (while allowed to cover different-color lines/trains to stay nearby), staying strictly inside the viewport and connecting via a dashed leader line when displaced `> 6 px`.

---

## 7. Train Visuals, Sidebar Classification & UI Rendering

**Primary Modules:** `cta_renderer.py`, `cta_sidebar.py`, `cta_widgets.py`, `cta_map_app.py`

### Definitions
- **Last-Moved Age Status:**
  - **Fresh:** `< 45s` → Green (`COLOR_FRESH = "#15803D"`).
  - **Aging:** `45–89s` → Yellow (`COLOR_AGING = "#CA8A04"`).
  - **Stale:** `>= 90s` → Red (`COLOR_STALE = "#DC2626"`).
- **Due (`_is_train_due`):** Train is flagged approaching (`is_approaching=True`) OR projected arrival is `<= DUE_THRESHOLD_SECONDS` (`30s`).
- **Overlapping Same-Line Trains:** Two or more visible trains on the **same route** whose screen circles touch or overlap within `TRAIN_OVERLAP_TOUCH_MARGIN_PX` (`1.0 px`).

### Rules
1. **Train Marker Geometry & Scaling:**
   - Full circles scale radius by `TRAIN_SIZE_SCALE = 1.25` (`+25%`).
   - Overlapping same-line trains render as **right-side half-circles** (`extent=-180`) scaled by `HALF_CIRCLE_SIZE_SCALE = 1.50` (`+50%`).
   - Direction arrows scale by `ARROW_SIZE_SCALE = 1.50` (`+50%`) and are colored Green / Yellow / Red strictly from **last-moved age** with a `0.9 px` white outline.
   - Centered in-dot age counters show **last-moved age** (seconds `< 1000`, else `Xm`) ONLY when `zoom >= TRAIN_COUNTER_MIN_ZOOM` (`2.2`) and text fits cleanly inside the marker.
2. **Outer Status Ring Priority:** `selected / hovered` (solid slate) > `holding` (dashed amber `COLOR_HOLDING`) > `delayed` (solid purple `COLOR_DELAYED`).
3. **Sidebar Columns, Sorting & Tag Priority:**
   - 7 sortable columns (`▲`/`▼`): `Run` (numeric), `Line`, `Direction / Dest`, `Nearest Sta`, `Next Sta & ETA`, `Due`, `Age` (last-moved age).
   - Row color tag priority: `delayed` (purple) > `stale` (red) > `aging` (yellow) > `fresh` (green), strictly driven by last-moved age. `Due` is exclusively a column indicator and NEVER overrides row color tags.
   - Skip sidebar Treeview and detail-card refreshes while collapsed (`sidebar_visible == False`), refreshing immediately on expand.
4. **Two-Layer Rendering & Smooth Pan Performance:**
   - Cache static background, tracks, Loop chevrons (`zoom >= 2.8`), Loop transfer links, station nodes, and station labels; redraw only the `"dynamic"` layer on ticks, hovers, and 60 fps Smooth Mode frames.
   - Use per-frame zero-Tcl `_make_projector(w, h)` closures, `canvas.move("all", dx, dy)` during active mouse drag (rebuilding static once on release), and cancel all scheduled `after()` callbacks (`_fit_after_id`, `_tick_after_id`) cleanly in `destroy()`.

---

## 8. Configuration Governance, Privacy & Test Parity

**Primary Modules:** `cta_config.py`, `cta_internals_config.py`, `tests/`, `test_cta_app.py`, `local_env.md`, `.gitignore`

### Rules
1. **Two-Tier Single Source of Truth for Adjustable Variables:** High-level user-tweakable variables live in `cta_config.py` and low-level algorithm/engine constants live in `cta_internals_config.py` — both clearly labeled with **what** and **where** each affects, imported via module-qualified `cfg` / `icfg` (never duplicated), and strictly excluding API keys and hard API transaction/quota mechanics.
2. **Zero Third-Party Dependencies:** All code MUST remain 100% Python standard library + `tkinter` unless explicitly approved (including pure-stdlib `America/Chicago` DST fallback on Windows without `tzdata`).
3. **Local Privacy Hygiene:** Tracked files MUST contain no personal usernames, local machine paths, or secrets (keep machine paths in gitignored `local_env.md` and API keys in gitignored `credentials.py`).
4. **Mandatory Test Parity:** Production code changes and the modular `tests/` suite (invoked via `test_cta_app.py` or `unittest discover -s tests`) MUST be updated together and pass `py_compile` + `unittest` with zero failures and zero warnings.
