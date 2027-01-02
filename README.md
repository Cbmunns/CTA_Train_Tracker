# Chicago CTA 'L' Active Train Map

Zero-dependency Python desktop app (stdlib + `tkinter`) plotting real-time Chicago CTA 'L' trains across all 8 lines in **1 API transaction per poll** (`ttpositions.aspx?outputType=JSON`).

## Quick Start

1. **Simulation Mode (no API key needed):**
   ```powershell
   python cta_map_app.py --simulate
   ```
2. **Live CTA API Mode:** Copy `credentials.example.py` to `credentials.py` (gitignored) and set `CTA_API_KEY = "YOUR_REAL_CTA_API_KEY"`, then run:
   ```powershell
   python cta_map_app.py
   ```
   Optional flags: `--poll-seconds <N>` (min `2.0s`), `--verbose`, `--log-file <path>` (API keys are always redacted). A UI `Poll` slider also adjusts polling in `1s` steps across `2–10s`.
3. **Run Tests (65 tests, zero live network calls):**
   ```powershell
   python -W default -m unittest -v test_cta_app.py
   ```

## Folder & File Structure

| Path | Purpose |
|---|---|
| `cta_map_app.py`, `test_cta_app.py` | Root CLI launcher (`frontend.cta_map_app:main`) & `unittest` entrypoint (`tests/`). |
| `config/` | **Variables & settings:** `cta_config.py` (user-tweakable), `cta_internals_config.py` (engine/solver constants). Strictly excludes API keys & hard quota mechanics. |
| `backend/` | **API, quotas, simulator & infra:** `cta_api.py`, `cta_rate_limiter.py` (`<= 30 tx/min`, `<= 50k tx/day`), `cta_simulator.py`, `cta_time.py` (`America/Chicago` PEP 495 DST fallback), `cta_logging.py` (`RedactingFilter` + `RedactingFormatter`). |
| `engine/` | **Pure Tk-free core engines:** `cta_network.py`, `cta_geometry.py` (`RoundedPolyline._edge_arc_cache` + `_find_closest_real_edge`), `cta_data.py` (facade), `cta_motion.py` (persistent Smooth Mode kinematics, `_locate_edge_t` + `±0.25 mi` stop/`3×` speed), `cta_bunching.py` (real-GPS bunching, `MovementTracker`, `O(1)` route pre-filter in `compute_station_next_trains`), `cta_labels.py` (45° anti-bunching labels & spatial-grid `choose_callout_box`). |
| `frontend/` | **Tkinter desktop UI:** `cta_map_app.py` (coordinator, `2–10s` Poll slider, telemetry caching & launch auto-fit sash), `cta_renderer.py` (two-layer `RenderState` canvas, `_counter_measure_cache` & station click 3+3 arrival popup), `cta_sidebar.py` (diffed 7-col auto-sizing table & `BunchingLogWindow` scrollbars), `cta_widgets.py` (Map/Sidebar keys). |
| `docs/` | `rules_and_definitions.md` (operational rules & invariants) and `program_flowcharts.md` (Mermaid subsystem diagrams). |
| `tests/` | Synchronized modular `unittest` suite (`tests/test_*.py`). |

## Gitignored Local Files (Repo Root)
- `credentials.py` — Private `CTA_API_KEY` (Live Mode only; template: `credentials.example.py`).
- `.cta_rate_state.json` — Auto-generated UTC daily API counter.
- `local_env.md` — Optional developer notes for local Python paths (never read at runtime).

## Hard Rate-Limit & Parity Policy
- Default `10s` polling = **6 tx/min** / **8,640 tx/day**; fastest slider setting (`2s`) = **30 tx/min** / **43,200 tx/day**; hard caps **30 tx/min** (monotonic 60s window) and **50,000 tx/day** (UTC).
- Missing credentials & invalid routes fail before acquiring quota; failed calls consume quota; no hidden retries.
- `RATE_LIMIT_SPEC_VERSION` and `API_SPEC_VERSION` lock production code and `tests/` together.
