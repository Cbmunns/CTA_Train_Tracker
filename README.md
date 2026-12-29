# Chicago CTA 'L' Active Train Map

A zero-dependency Python desktop application (standard library + `tkinter`) that fetches real-time active train positions from the **CTA Train Tracker API** (`ttpositions.aspx`) and plots them on a clean white-background Chicago map with all 8 'L' lines in their official brand colors.

## Files

- `cta_config.py` — Centralized, documented configuration variables (what & where each affects) for spatial thresholds, colors, track/marker sizing, Smooth Mode kinematics, label/callout layout, UI layout, and Simulation defaults. Strictly excludes API keys and hard API transaction / rate-limit mechanics.
- `rules_and_definitions.md` — Authoritative specification of all operational rules and domain definitions separated by core function.
- `cta_map_app.py` — Interactive Tkinter desktop map GUI (smooth pan, zoom, line filters, station nodes/labels, `1.5×` G/Y/R last-moved heading arrows & right-side overlapping half-circles, centered last-moved age counter, client-side movement tracking, **Bunching** neon yellow highlights + pointer arrow + toggle + click-to-jump novel event & `(forward, rear)` pair log, **Smooth Mode** toggle, collapsible 7-column sortable Active Trains sidebar with `Due` column, live rate-limit telemetry).
- `cta_motion.py` — Pure ETA-guided smooth train motion engine (linear acceleration/braking ramps, top-speed gap catch-up & timing padding, strict station-gate holding until last-moved location is strictly past `±0.02 mi`, `+0.05 mi` anti-pass lead cap for faster-updating chasing trains).
- `cta_labels.py` — Pure anti-bunching station label placement engine (compact on-map names, 45° rotated East/West corridor labels, alternating corridor sides, spatial-grid collision avoidance, tight leader-line cap, progressive Auto zoom tiers).
- `cta_widgets.py` — Shared status color palette (`Fresh`, `Aging`, `Stale`, `Delayed`, `Holding`, `Bunching`) and reusable Map Key / Active Trains Key UI builders.
- `cta_network.py` — Static CTA 'L' network data (official line colors/codes, active stations, normalized display coordinates, Loop label side rules, compact name aliases, Lake Michigan / Chicago River outlines).
- `cta_geometry.py` — Pure corridor lane offsets, non-crossing parallel track solver, `AT_STATION_MILES = 0.02`, precomputed edge bearings/miles/display slices, cached train-to-lane projection, Haversine nearest-station lookup, and compass formatting.
- `cta_data.py` — Backwards-compatible re-export facade over `cta_network.py` and `cta_geometry.py`.
- `cta_api.py` — CTA Train Tracker API v1.0 client, credentials loader, and JSON response parser (`ttpositions.aspx?outputType=JSON`, strictly excluding scheduled trains). Requests all 8 lines in **1 transaction per poll**.
- `cta_rate_limiter.py` — Thread-safe hard rate limiter enforcing:
  - **≤ 30 transactions / minute** (monotonic sliding 60-second window)
  - **≤ 50,000 transactions / day** (CTA base daily quota, persisted in `.cta_rate_state.json`)
- `cta_simulator.py` — Realistic CTA-format JSON simulator for Demo/Simulation Mode and tests.
- `test_cta_app.py` — Synchronized validation suite simulating every outbound transaction against the exact production `CTATrainClient` and `RateLimiter`, plus geometry, label-collision, and UI interaction checks.
- `credentials.example.py` — Template for your private `credentials.py` file (gitignored).
- `program_flowcharts.md` — Source-verified Mermaid flowcharts breaking the app into 7 core subsystems.
- `context.md` — Architecture, rate-limit constraints, and project reference (points to optional gitignored `local_env.md` for local machine paths).

## Setup

### 1. Add your CTA API key (later, when ready)
Copy `credentials.example.py` to `credentials.py` in this folder and set your key:

```python
CTA_API_KEY = "YOUR_REAL_CTA_API_KEY"
```

`credentials.py` is listed in `.gitignore` and is never hardcoded in the app.

### 2. Run the app

- **Simulation Mode** (works immediately without an API key):
  ```powershell
  python cta_map_app.py --simulate
  ```
- **Live CTA API Mode** (once `credentials.py` is added):
  ```powershell
  python cta_map_app.py
  ```
  (If `credentials.py` is not yet present, the app safely prompts you and lets you click **Switch to Simulation**.)

### 3. Run the validation test suite

```powershell
python -m unittest -v test_cta_app.py
```

## Local & Gitignored Files

The following local files are listed in `.gitignore` so secrets, runtime state, and machine-specific paths are never committed:

- **`credentials.py`** *(required for Live Mode only)* — Holds your personal `CTA_API_KEY`. Copy `credentials.example.py` to `credentials.py` and replace the placeholder value. Not required for `--simulate` mode.
- **`.cta_rate_state.json`** *(auto-generated)* — Created and updated automatically at runtime by `cta_rate_limiter.py` to persist the rolling UTC daily transaction counter. No manual setup needed.
- **`local_env.md`** *(optional, developer/tooling notes only)* — Never read by the Python app at runtime. If your computer uses a custom Python executable path (for example, when `python` on `PATH` points to the Windows Store stub), you can optionally create `local_env.md` in this folder to record your local Python path and commands (referenced by `context.md`). Example:
  ```markdown
  # Local Machine Environment
  - Python executable: `<path-to-your-python-executable>`
  ```

## Rate-Limit & Parity Policy

- **Default polling interval**: `10s` (1 transaction per poll for all 8 lines = **6 tx/min** and **8,640 tx/day**).
- **Hard limits enforced in code**: **30 tx/min** and **50,000 tx/day** — failed HTTP responses also consume quota slots, no silent retries bypass the limiter, and missing credentials fail before acquiring a quota slot.
- **Test/production parity**: Whenever `cta_rate_limiter.py` or `cta_api.py` is modified, `test_cta_app.py` **must** be updated at the same time (guarded by `RATE_LIMIT_SPEC_VERSION` and `API_SPEC_VERSION` assertions).
