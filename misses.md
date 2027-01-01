# Codebase Review Audit & Misses Log

*Last updated: 2027-01-01*

Concise log of verified invariants and concrete bugs caught and fixed during review passes.

## Verified Invariants
- **Hard Rate Limiting & Separation:** Monotonic `<= 30 tx/min`, atomic UTC `<= 50k tx/day`, 1 call/poll for all 8 lines, pre-quota validation, failed calls consume quota, zero hidden retries; configs strictly decoupled from credentials & rate limiter.
- **Privacy & Zero Deps:** Zero personal paths, usernames, or secrets in tracked files; 100% Python stdlib + `tkinter`; `#FFFFFF` white map preserved; live-only feed (`isSch`/`sched` excluded); `53 / 53` tests pass under `-W default` with zero warnings.

## Bugs Caught & Fixed

| # | Area | Miss | Fix |
|---|---|---|---|
| 1 | Smooth Rule 1 (`cta_motion.py`) | `_resolve_gate_station()` checked `> 0.02 mi` only on the edge end node, unlocking early on adjacent-edge ties. | Symmetric `<= 0.02 mi` check on intermediate start/end nodes for both directions. |
| 2 | Smooth Rule 2 (`cta_motion.py`) | Chaser gated at the *same* station could push lead past it; `active_pushers` wasn't pruned. | Require `chaser_cap` strictly ahead of `lead.gate_s_miles`; prune `active_pushers` every tick. |
| 3 | Smooth persistence (`cta_map_app.py`, `cta_motion.py`) | Toggling Smooth Mode reset positions/velocities and dropped real movement history. | Always sync on polls + background `advance_by()` sub-stepping; Realtime ↔ Smooth toggles never reset state. |
| 4 | Bunching station double-count (`cta_bunching.py`) | 2+ trains within `±0.02 mi` of one intermediate node bunched both incoming and departing edges. | Suppress departing `(u, v)` when all trains stay `<= 0.02 mi` from `u` and already bunch on `(prev, u)`. |
| 5 | Bunching Log jump (`cta_map_app.py`) | Pair click centered on raw GPS instead of display coords and didn't refresh sidebar on filter re-enable. | Interpolate display coords via `_train_display_latlon()`; refresh sidebar when filter changes. |
| 6 | Tk teardown (`cta_map_app.py`) | `_fit_after_id` wasn't stored/cancelled in `destroy()`. | Store/cancel `_fit_after_id` & `_tick_after_id` and guard `_tick_loop` with `_closing` + `try/finally`. |
| 7 | Opposite-dir bunching (`cta_geometry.py`, `cta_bunching.py`, `cta_simulator.py`) | Stopped/curved `heading=0` flipped `dir_sign`; seg cache omitted `(tr_dr, next_sid)`; Orange/Pink sim `trDr` swapped. | Shared `infer_track_direction_sign()` (Loop → `trDr` → `next_sid` → heading), extended cache key, blocked reverse Loop adjacency, fixed sim `trDr`. |
| 8 | API-key log leak (`cta_logging.py`, `cta_api.py`) | `RedactingFilter` skipped `Exception` args & tracebacks; `HTTPError` chained raw URL & leaked open handle (`ResourceWarning`). | Added `_redact_arg()` + `RedactingFormatter`; wrapped `TimeoutError`/`HTTPException`/`OSError`; called `exc.close()` and raised `from None`. |
| 9 | Windows DST fallback (`cta_time.py`) | `_USCentralFallbackTz` ignored `dt.fold` and misconverted November fall-back `07:00–08:00 UTC` by +1h. | Implemented PEP 495 `fold`-aware `dst()` and exact UTC-boundary `fromutc()`. |
| 10 | Feed & UI resilience (`cta_api.py`, `cta_sidebar.py`, `cta_renderer.py`, `cta_motion.py`, `cta_map_app.py`) | `NaN`/corrupt coords slipped through; duplicate `train_key` could crash Treeview; hover/select callout order depended on list order; chained pushing was dict-order dependent; `step_all()` aliased `_results`; final gate snap allowed `1.5×` decel; mode switch kept stale `last_response_ts` and allowed overlapping Live threads. | Added `math.isfinite` & bounds checks, parser + sidebar `train_key` dedup, `hovered > selected` callout priority, rear-to-front anti-pass sort, isolated `snapshot_results()`, `1.0×` final decel clamp, `last_response_ts = None`, per-mode single-flight locks, and unified `movement_now`. |
