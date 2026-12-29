# Codebase Review Audit & Misses Log

*Last updated: 2026-12-29*

This document records rules/definitions audits and concrete bugs or rule inconsistencies caught and fixed during review passes.

---

## 1. Rules & Definitions Audit (Verified)

- **Rate Limiting & Credentials (`cta_rate_limiter.py`, `cta_api.py`):**
  - Monotonic 60-second sliding window (`<= 30 tx/min`) and atomic JSON-persisted UTC daily cap (`<= 50,000 tx/day`) remain intact.
  - All 8 CTA rail lines continue to fetch in **1 transaction per poll** (`ttpositions.aspx?outputType=JSON`).
  - Missing/placeholder credentials and route normalization/deduplication fail **before** acquiring a quota slot; failed HTTP calls still consume slots; no silent retries bypass `RateLimiter`.
- **Privacy, Visual Style & Dependencies:**
  - Verified across all tracked files: zero personal usernames or local filesystem paths, zero leftover `TODO`/`FIXME` or removed symbols (`EDGE_NODE_EPS`, `COLOR_DUE`).
  - Clean white-background map (`#FFFFFF`) preserved; 100% Python stdlib + `tkinter` (zero third-party dependencies).
  - Scheduled trains (`isSch="1"` or `"sched"` in `flags`) strictly excluded from display and live results.
- **Single Source of Truth (`cta_geometry.py`, `cta_data.py`):**
  - Consolidated `AT_STATION_MILES = 0.02` ("at a station" radius) and `MOVEMENT_EPS_DEG = 1e-5` (~1 m movement threshold) into `cta_geometry.py` (re-exported via `cta_data.py`), removing duplicate definitions from `cta_map_app.py` and `cta_motion.py`.
- **Location-Age Migration:**
  - Confirmed Active Trains sidebar `Age` column (display + sort), row tags (`Fresh` / `Aging` / `Stale`), zoomed in-dot counters, and `1.5×` G/Y/R direction arrows all use last-moved age (`_last_moved_ts()`).
  - `Due` is strictly its own sortable sidebar column (no longer a row color tag).
  - `prediction_time` (`prdt`) is intentionally retained only for explicit Prediction Time displays in detail views, Smooth Mode ETA interpolation (`estimate_eta_position()`), and raw API/simulator fields.

---

## 2. Bugs & Rule Inconsistencies Found and Fixed

1. **Smooth Mode Rule 1 boundary gap (`cta_motion.py`):**
   - **Miss:** `_resolve_gate_station()` checked `> AT_STATION_MILES` (`0.02 mi`) only on the *end* station of `edge_idx`, missing the *start* station. If `match_train_to_real_segment()` returned the departing edge at `+0.01 mi` past an intermediate station, the train was still within `±0.02 mi` ("at" that station) yet unlocked the next station ahead.
   - **Fix:** Checked `<= AT_STATION_MILES` symmetrically on intermediate start/end nodes for both `dir_sign >= 0` and `dir_sign < 0`, making Rule 1 invariant to adjacent-edge tie-breaking while still allowing departure from origin terminals and never snapping backward on init.
   - **Related test catch:** `test_loop_repeated_hub_station_never_unlocks_entire_loop` was testing `+0.02 mi` (which is still `<= 0.02 mi`, at the station) as if it were past the station; updated to assert `+0.02 mi` stays gated at index 18 and `+0.03 mi` advances to index 19 (never index 27).

2. **Smooth Mode Rule 2 premature push by a same-station chaser (`cta_motion.py`):**
   - **Miss:** `_compute_anti_pass_ceilings()` allowed a faster-updating rear train whose own gate was the **exact same station** (`chaser.gate_s_miles == lead.gate_s_miles`) to push the held lead train `+0.05 mi` past that station once the chaser came within `0.05 mi` of stopping — even though the chaser itself was stopping at that station and could not pass. Also, `lead.active_pushers` was not pruned when a chasing train left the feed or reversed.
   - **Fix:** Added a `chaser_cap` check requiring the chasing train's own effective gate to be strictly ahead of `lead.gate_s_miles` before pushing, and pruned `lead.active_pushers` against active track-group keys every tick.

3. **Smooth Mode toggle dropping real movement history (`cta_map_app.py`, `cta_motion.py`):**
   - **Miss:** Toggling `Smooth: On` mid-session reset every train's `last_moved_at` in `SmoothMotionController` to `now`, discarding the real movement history already tracked in `CTAMapApp._train_movement` and temporarily skewing Rule 2 update-frequency comparisons.
   - **Fix:** Added optional `movement_timestamps` parameter to `SmoothMotionController.sync_trains()` and passed `_train_movement` timestamps when toggling Smooth Mode on.

4. **Bunching double-highlighting & double-counting at a single station (`cta_map_app.py`):**
   - **Miss:** When 2+ same-direction trains were both within `±0.02 mi` of the same intermediate station node `u`, `find_bunched_edge_details()` counted both trains on the incoming edge `(prev, u)` **and** the departing edge `(u, v)`, triggering two neon-yellow highlights, two pointer arrows, and two novel counts for one station bunch. Also fixed a 7-tuple vs 6-tuple type annotation mismatch on `find_bunched_edge_details()`.
   - **Fix:** Tracked whether any train on a directed edge `(u, v)` is strictly past start node `u` (`> 0.02 mi`), suppressing `(u, v)` when all participating trains are confined to `u` and already bunched on `(prev, u)`.

5. **Bunching Log train-pair jump centering on raw GPS & stale sidebar (`cta_map_app.py`):**
   - **Miss:** Clicking a row in `Bunched Train Pairs` centered the map on raw WGS84 `snapped_lat/lon` instead of rendered schematic display coordinates (causing off-center views in straightened corridors and the Loop), and re-enabling a hidden line filter did not refresh the Active Trains sidebar.
   - **Fix:** Added `_train_display_latlon()` interpolating `get_display_latlon()` along the train's matched edge so `_focus_train_pair()` centers dead-on the rendered markers, and refreshed the sidebar whenever `_focus_bunched_edge()` or `_focus_train_pair()` re-enables a hidden line.

6. **Tk teardown `after()` callback leak (`cta_map_app.py`):**
   - **Miss:** `self.after(150, self._fit_map_to_network)` did not store or cancel its callback ID on `destroy()`, occasionally printing `invalid command name "..._fit_map_to_network"` during rapid test teardowns.
   - **Fix:** Stored `self._fit_after_id` and cancelled both `_fit_after_id` and `_tick_after_id` cleanly in `destroy()`.

7. **Opposite-direction trains falsely triggering/maintaining Bunching (`cta_geometry.py`, `cta_map_app.py`, `cta_motion.py`, `cta_simulator.py`):**
   - **Miss:** `find_bunched_edge_details()` determined travel direction strictly from raw compass `tr.heading` (via `match_train_to_real_segment()`). In live CTA feeds, trains stopped at stations/subways often report `heading="0"` or curved-track angles > 90° from the station-to-station chord, flipping one train into the opposite train's `dir_sign` and falsely raising/maintaining a bunching flag. In addition, `_train_seg_cache` omitted `(tr_dr, next_station_id)` from its cache key (colliding opposite-direction trains at identical station coordinates), outbound Loop-hub trains within `±0.02 mi` could add an adjacent one-way Loop entry edge in reverse, and `cta_simulator.py` had `trDr` `"1"`/`"5"` swapped on Orange and Pink relative to CTA Appendix C.
   - **Fix:** Added `infer_track_direction_sign()` and `is_one_way_loop_edge()` in `cta_geometry.py` (re-exported via `cta_data.py`) prioritizing one-way Loop rules → authoritative CTA `tr_dr` (`"1"` vs `"5"`) → unambiguous `next_station_id` → compass heading. Shared it across `_get_cached_seg_match()`, `find_bunched_edge_details()`, and `cta_motion._infer_direction_sign()`; extended `_train_seg_cache` keys with `(tr_dr, next_station_id)`; blocked reverse adjacency onto one-way Loop edges; and aligned `cta_simulator.py` Orange/Pink `trDr` with CTA Appendix C.
