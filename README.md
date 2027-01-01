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
   Optional flags: `--poll-seconds <N>` (min `2.0s`), `--verbose`, `--log-file <path>` (API keys are always redacted).
3. **Run Tests (53 tests, zero live network calls):**
   ```powershell
   python -W default -m unittest -v test_cta_app.py
   ```

## File Overview

| File | Purpose |
|---|---|
| `cta_map_app.py` | Tkinter desktop coordinator, resilient tick loop, mode-switch & single-flight poll guards, CLI. |
| `cta_config.py` / `cta_internals_config.py` | Two-tier centralized configs (user-tweakable vs. low-level engine constants). Strictly exclude API keys & hard quota mechanics. |
| `cta_api.py` / `cta_rate_limiter.py` | Rate-limited CTA client (`<= 30 tx/min`, `<= 50k tx/day`), credential loader, live-only / finite-coord / dedup parser. |
| `cta_simulator.py` | Schema-accurate mock CTA payload generator for Simulation Mode and tests. |
| `cta_network.py` / `cta_geometry.py` / `cta_data.py` | Static 8-line / 144-station topology, octilinear parallel lanes, rounded corners, Y-merges, `AT_STATION_MILES = 0.02`, authoritative `trDr` direction, snapping & projection. |
| `cta_motion.py` | Persistent Smooth Mode kinematics (~60 fps, linear `2.8 mph/s`, strict `> 0.02 mi` station gates, `+0.05 mi` anti-pass cap, hard `±0.25 mi` stop / `3×` catch-up overrides). |
| `cta_bunching.py` | Pure Tk-free `MovementTracker`, real-GPS `BunchingTracker` (hysteresis + forward/rear pairs), sorting & status classification. |
| `cta_labels.py` | Anti-bunching 45° rotated station labels, progressive `Auto` zoom tiers, obstacle-free train callouts. |
| `cta_renderer.py` / `cta_sidebar.py` / `cta_widgets.py` | Two-layer canvas renderer, 7-column sortable sidebar, `BunchingLogWindow`, Map/Sidebar keys. |
| `cta_time.py` / `cta_logging.py` | `America/Chicago` timezone (PEP 495 Windows DST fallback) & secret-redacting logging (`RedactingFilter` + `RedactingFormatter`). |
| `test_cta_app.py` + `tests/` | Modular `unittest` suite synchronized with production specs. |
| `rules_and_definitions.md`, `program_flowcharts.md`, `context.md`, `misses.md` | Rules specification, Mermaid subsystem flowcharts, architecture context, and review audit log. |

## Gitignored Local Files
- `credentials.py` — Private `CTA_API_KEY` (Live Mode only; template: `credentials.example.py`).
- `.cta_rate_state.json` — Auto-generated UTC daily API counter.
- `local_env.md` — Optional developer notes for local Python paths (never read at runtime).

## Hard Rate-Limit & Parity Policy
- Default `10s` polling = **6 tx/min** / **8,640 tx/day**; hard caps **30 tx/min** (monotonic 60s window) and **50,000 tx/day** (UTC).
- Missing credentials & invalid routes fail before acquiring quota; failed calls consume quota; no hidden retries.
- `RATE_LIMIT_SPEC_VERSION` and `API_SPEC_VERSION` lock production code and `tests/` together.
