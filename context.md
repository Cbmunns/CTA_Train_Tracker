# Chicago CTA 'L' Active Train Map — Project Context

*Last updated: 2027-01-01 · Branch: `dev` (`5d99cd4`)*

## 1. Environment & Validation
- **Runtime:** Python 3.15.3 + Tk 9.0.5 — **100% stdlib + `tkinter`** (zero third-party packages).
- **Local Paths:** Stored only in gitignored `local_env.md` (substitute that Python path if `python` hits the Windows Store stub).
- **Commands (PowerShell):**
  ```powershell
  $files = @(Get-ChildItem -Filter '*.py' | Select-Object -ExpandProperty FullName) + @(Get-ChildItem -Path 'tests' -Filter '*.py' | Select-Object -ExpandProperty FullName)
  python -m py_compile $files
  python -W default -m unittest -v test_cta_app.py
  python cta_map_app.py --simulate   # Demo mode (no key)
  python cta_map_app.py              # Live mode (uses gitignored credentials.py)
  ```
- **Git & Privacy:** Uses GitHub `@users.noreply.github.com` email. Gitignored: `credentials.py`, `credentials.json`, `local_env.md`, `.cta_rate_state.json`, `*.tmp`, `__pycache__/`.

## 2. Non-Negotiable Constraints
1. **Hard API Rate Limits:** `<= 30 tx/min` (monotonic 60s window) and `<= 50,000 tx/day` (UTC, atomic `.cta_rate_state.json`). All 8 lines fetch in **1 transaction/poll** (`ttpositions.aspx?outputType=JSON`, default `10s`, clamped `>= 2.0s`). Credentials and routes validate **before** acquiring quota; failed calls consume quota; zero hidden retries.
2. **Credential & Config Separation:** API keys (`credentials.py`) and hard quota/transport mechanics (`cta_rate_limiter.py`, `cta_api.py`) are strictly excluded from `cta_config.py` and `cta_internals_config.py`. Never read, print, log, modify, or commit `credentials.py`. Automated tests never hit the live API.
3. **Live-Only Data:** Strictly exclude scheduled trains (`isSch="1"` or `"sched"` in `flags`).
4. **Visual Style:** Keep the clean `#FFFFFF` white-background map (`#EAF4FB` Lake Michigan, `#D5EAF7` Chicago River). Do not revert to beige printed-diagram themes.
5. **Test Parity:** Production code and `tests/` update together; `RATE_LIMIT_SPEC_VERSION` (`"1.0.0"`) and `API_SPEC_VERSION` (`"1.1.0"`) are lock-tested. **53 / 53** tests pass under `-W default` with zero warnings.

## 3. Architecture & File Map

| File | Responsibility |
|---|---|
| `cta_config.py` | High-level user-tweakable settings (spatial defs, thresholds, colors, marker scales, Smooth speeds & `±0.25 mi` / `3×` rules, UI & sim defaults). |
| `cta_internals_config.py` | Low-level engine/solver constants (arc tessellation, miter limits, spatial grid, braking/trim tuning, pixel pads, sim bounds). |
| `cta_rate_limiter.py` | Thread-safe hard limiter (`<= 30/min` monotonic, `<= 50k/day` UTC PID-scoped atomic JSON). Decoupled from configs. |
| `cta_api.py` | CTA `ttpositions.aspx` client, dynamic `credentials.py` loader, sanitized HTTP/timeout/IO error wrapper (`HTTPError.close()`), live-only + finite-coord + `train_key` dedup parser, timers. |
| `cta_simulator.py` | Schema-accurate CTA JSON simulator (Appendix C `trDr`, precomputed `_SIM_EDGES`) for Simulation Mode & tests. |
| `cta_time.py` | Zero-dep `America/Chicago` timezone (`ZoneInfo` with PEP 495 `fold`/`fromutc`-compliant Windows fallback). |
| `cta_logging.py` | Stdlib `cta.*` logging with `RedactingFilter` + `RedactingFormatter` (scrubs `key=...` from messages, `Exception` args, and tracebacks). |
| `cta_network.py` | Static CTA topology: 8 lines, 144 stations, `LINE_TRACKS`, octilinear `DISPLAY_COORDS`, `VIRTUAL_NODES`, `Y_MERGE_DRAW_SLICE`, `LOOP_ONE_WAY_ARROWS`, `LOOP_LABEL_SIDE`, water/geo overlays. |
| `cta_geometry.py` | Non-crossing parallel corridor lane solver, `RoundedPolyline` arc tessellation, fixed trunk columns, Y-merge trims, `AT_STATION_MILES = 0.02`, `MOVEMENT_EPS_DEG = 1e-5`, authoritative `infer_track_direction_sign()`, cached snapping/projection, `validate_map_data()`. |
| `cta_data.py` | Backwards-compatible re-export facade over `cta_network.py` and `cta_geometry.py`. |
| `cta_bunching.py` | Pure Tk-free `MovementTracker`, real-GPS `BunchingTracker` (hysteresis, forward/rear pairs, node adjacency, single-node anti-double-count), classification (`is_train_due`, `age_color`, `classify_train_tag`, `train_sort_key`). |
| `cta_motion.py` | Pure ETA-guided Smooth Mode kinematics: `TrackSegmentGeometry` (`bisect_right`), `2.8 mph/s` linear accel/decel, strict symmetric `> 0.02 mi` gates, rear-to-front `+0.05 mi` anti-pass cap, hard `±0.25 mi` stop / `3×` catch-up overrides, `advance_by()` sub-stepping, isolated `snapshot_results()`. |
| `cta_labels.py` | Pure anti-bunching station labels (progressive `Auto` zoom tiers, 45° rotated E/W labels, 64 px spatial grids, `<= 42 px` leader cap) & same-color obstacle-free `choose_callout_box()`. |
| `cta_renderer.py` | `MapViewport` camera, marker/overlap geometry (`1.25×` dots, `1.5×` half-circles & G/Y/R moved-age arrows), two-layer `MapCanvasRenderer` (static cache + dynamic layer, hover>select callouts). |
| `cta_sidebar.py` | Collapsible 7-column sortable `ActiveTrainsSidebar` (dedup-guarded Treeview + detail card) and click-to-jump `BunchingLogWindow`. |
| `cta_widgets.py` | Shared status color exports and Map Key / Active Trains Key builders. |
| `cta_map_app.py` | Tkinter coordinator: resilient `try/finally` tick loop, `2–10s` (1s step) Poll slider respecting rate-limit backoff, always-on persistent Smooth Mode tracking, `_mode_generation` + per-mode single-flight fetch locks (`_live_fetch_lock`/`_sim_fetch_lock`), `_sim_lock`, CLI (`--simulate`, `--poll-seconds`, `--verbose`, `--log-file`). |
| `test_cta_app.py` + `tests/` | Modular validation suite (`tests/test_*.py`) aggregated via `load_tests` (`53 / 53` passing). |
| `rules_and_definitions.md` | Authoritative operational rules across all 8 core functions. |
| `program_flowcharts.md` | Source-verified Mermaid flowcharts for all 7 subsystems. |
| `misses.md` | Audit log of caught bugs and rule fixes. |

## 4. Major Milestones
- **Core & Visuals (`e35300c`–`128c6b8`):** Rate-limited 8-line polling, octilinear full-network geometry with concentric rounded corners & seamless Y-merges, one-way Loop chevrons, 45° anti-bunching labels, obstacle-free callouts, 60 fps Smooth Mode, smooth drag pan (`canvas.move`).
- **Location-Age, Bunching & Direction (`63e609b`–`35aee3a`):** Client-side `MovementTracker` (`> 1e-5°`), `Due` column, `1.5×` G/Y/R last-moved arrows, strict `±0.02 mi` station gates & `+0.05 mi` anti-pass cap, real-GPS bunching highlights/hysteresis/log popup, authoritative CTA `trDr` direction priority, station nodes stacked above bunching highlights.
- **Modularization & Configs (`dc2465f`, `507c9e0`):** Two-tier config split (`cta_config.py` / `cta_internals_config.py`), `rules_and_definitions.md`, monolith split into `cta_bunching.py`/`cta_renderer.py`/`cta_sidebar.py`/`cta_time.py`/`cta_logging.py`, `_mode_generation` race guard, modular `tests/`.
- **Hardening & Persistent Smooth Mode (`41a958b`, `5d99cd4`):** Full-record `RedactingFormatter` + `Exception`-arg redaction, `HTTPError.close()` + `TimeoutError`/`HTTPException`/`OSError` wrapping, PEP 495 `fold`/`fromutc` DST fallback, `math.isfinite` coord & `train_key` dedup guards, resilient `_tick_loop` `try/finally`, per-mode single-flight locks, unified poll `movement_now`, hover>select callouts, rear-to-front anti-pass ordering, hard `±0.25 mi` stop / `3×` catch-up overrides, and persistent Smooth Mode across Realtime ↔ Smooth toggles.

## 5. Key Technical Gotchas
- **Windows / Tk 9.0:** `after(16, ...)` yields ~50–60 fps due to Windows' ~15.6 ms timer tick; `Treeview.tag_configure(..., "foreground")` returns a Tcl object (coerce with `str(...)`); `Treeview.move` needs a parallel `current_order` list; cancel all `after()` IDs and set `_closing = True` in `destroy()`.
- **Loop Repeated Hubs:** Brown (`40460`), Purple (`40460`), Orange (`41400`), and Pink (`41160`) visit their Loop hub twice in `LINE_TRACKS` — preserve monotonic `_REAL_TO_DISPLAY_SLICE` and symmetric gate checks when editing tracks.
- **Corridor Invariants:** Keep `LINE_TRACKS`, `DISPLAY_TRACK_SEQUENCES`, `Y_MERGE_DRAW_SLICE`, and `LOOP_ONE_WAY_ARROWS` synchronized (`validate_map_data()` enforces bounds/monotonicity). Preserve the forced east normal on `(_SE_BEND, _ROOS_N)` and fixed trunk sets (`NORTH_MAIN_NODE_IDS`, `ROOS_TRUNK_NODE_IDS`, etc.).
- **Performance:** Per-frame zero-Tcl `make_projector(w, h)` closures; `canvas.move("all", dx, dy)` during drag pan; collapsed sidebar skips Treeview/detail updates until expanded; `advance_by()` runs ~0.7 ms/sec in Realtime and ~1 ms/frame in Smooth Mode.
