"""Active Trains collapsible sidebar (7-column diffed table + detail card) and Bunching Log popup."""
from __future__ import annotations

from datetime import datetime
import tkinter as tk
from tkinter import font as tkfont, ttk
from typing import Callable, Sequence

from backend.cta_api import TrainPosition, format_age_timer, format_arrival_countdown, train_key
from config import cta_config as cfg, cta_internals_config as icfg
from engine.cta_bunching import (
    BunchingTracker, DirectedEdge, classify_train_tag, format_edge_label, format_train_pair_label, train_sort_key,
)
from engine.cta_data import CTA_LINES
from engine.cta_motion import SmoothMotionResult, format_smooth_offset
from frontend.cta_widgets import build_sidebar_key_table


class ActiveTrainsSidebar:
    """Collapsible 7-column sortable table with row diffing, auto-width columns, and detail card."""
    def __init__(
        self, parent: tk.Widget, search_var: tk.StringVar,
        on_search_changed: Callable[[], None], on_sort_changed: Callable[[], None],
        on_select_train: Callable[[str], None], on_columns_resized: Callable[[], None] | None = None,
    ) -> None:
        self.frame = tk.Frame(parent, bg=cfg.COLOR_UI_BG, width=cfg.SIDEBAR_DEFAULT_WIDTH)
        self.search_var = search_var
        self._on_sort_changed, self._on_select_train, self._on_columns_resized = on_sort_changed, on_select_train, on_columns_resized
        self.visible, self.sort_column, self.sort_reverse, self.auto_size_columns = True, "line", False, True
        self._dragging_separator = False
        self._resize_drag_widths: dict[str, int] = {}
        self._last_auto_widths: dict[str, int] = {}
        self._row_cache: dict[str, tuple[tuple[str, ...], str]] = {}
        self._last_detail_text: str | None = None

        hdr = tk.Frame(self.frame, bg=cfg.COLOR_UI_BG, padx=10, pady=8)
        hdr.pack(fill=tk.X)
        self.train_count_lbl = tk.Label(hdr, text="Active Trains (0)", bg=cfg.COLOR_UI_BG, fg=cfg.COLOR_TEXT_PRIMARY, font=(cfg.UI_FONT_FAMILY, 10, "bold"))
        self.train_count_lbl.pack(side=tk.LEFT)
        self.reset_cols_btn = tk.Button(hdr, text="Reset Cols", command=self.reset_column_widths, bg=cfg.COLOR_BTN_BG,
                                        fg=cfg.COLOR_TEXT_PRIMARY, relief=tk.GROOVE, padx=6, pady=1,
                                        font=(cfg.UI_FONT_FAMILY, 8), state=tk.DISABLED, cursor="hand2")
        self.reset_cols_btn.pack(side=tk.RIGHT, padx=(6, 0))
        ttk.Entry(hdr, textvariable=self.search_var, width=14).pack(side=tk.RIGHT)
        self.search_var.trace_add("write", lambda *_: on_search_changed())
        tk.Label(hdr, text="Filter:", bg=cfg.COLOR_UI_BG, fg=cfg.COLOR_TEXT_MUTED, font=(cfg.UI_FONT_FAMILY, 9)).pack(side=tk.RIGHT, padx=(0, 4))

        tf = tk.Frame(self.frame, bg=cfg.COLOR_MAP_BG, highlightbackground=cfg.COLOR_BORDER, highlightthickness=1)
        tf.pack(fill=tk.BOTH, expand=True, padx=10, pady=(0, 8))
        tf.grid_rowconfigure(0, weight=1)
        tf.grid_columnconfigure(0, weight=1)
        self.tree_headings = dict(cfg.SIDEBAR_TREE_COLUMNS)
        self.train_tree = ttk.Treeview(tf, columns=tuple(self.tree_headings), show="headings", selectmode="browse")
        self._cell_font, self._heading_font = self._resolve_tree_fonts()
        for col, (label, width) in self.tree_headings.items():
            self.train_tree.heading(col, text=label, command=lambda c=col: self.sort_by_column(c))
            self.train_tree.column(col, width=width, minwidth=icfg.SIDEBAR_COL_MIN_WIDTH_PX, anchor=tk.W, stretch=False)
        self.update_sort_headings()
        for tag, color in (("fresh", cfg.COLOR_FRESH), ("aging", cfg.COLOR_AGING), ("stale", cfg.COLOR_STALE), ("delayed", cfg.COLOR_DELAYED)):
            self.train_tree.tag_configure(tag, foreground=color)
        vsb = ttk.Scrollbar(tf, orient=tk.VERTICAL, command=self.train_tree.yview)
        hsb = ttk.Scrollbar(tf, orient=tk.HORIZONTAL, command=self.train_tree.xview)
        self.train_tree.configure(yscrollcommand=vsb.set, xscrollcommand=hsb.set)
        self.train_tree.grid(row=0, column=0, sticky=tk.NSEW)
        vsb.grid(row=0, column=1, sticky=tk.NS)
        hsb.grid(row=1, column=0, sticky=tk.EW)
        self.train_tree.bind("<<TreeviewSelect>>", lambda _e: self._on_select_train(self.train_tree.selection()[0]) if self.train_tree.selection() else None)
        self.train_tree.bind("<ButtonPress-1>", self._on_press, add="+")
        self.train_tree.bind("<B1-Motion>", self._on_tree_drag_motion, add="+")
        self.train_tree.bind("<ButtonRelease-1>", self._on_tree_button_release, add="+")
        self.auto_fit_columns()

        self.detail_card = tk.LabelFrame(self.frame, text=" Selected Train Details ", bg=cfg.COLOR_MAP_BG,
                                         fg=cfg.COLOR_TEXT_PRIMARY, font=(cfg.UI_FONT_FAMILY, 9, "bold"), padx=10, pady=8)
        self.detail_card.pack(fill=tk.X, padx=10, pady=(0, 6))
        self.detail_text = tk.Label(self.detail_card, text="Click any train circle on the map or row above to inspect.",
                                    bg=cfg.COLOR_MAP_BG, fg=cfg.COLOR_TEXT_SECONDARY, font=(cfg.UI_FONT_FAMILY, 9),
                                    justify=tk.LEFT, anchor=tk.W, wraplength=390)
        self.detail_text.pack(fill=tk.X)
        self.frame.bind("<Configure>", self._on_cfg, add="+")
        build_sidebar_key_table(self.frame)

    def _on_cfg(self, event: tk.Event) -> None:
        w = max(260, int(event.width) - 42)
        if int(self.detail_text.cget("wraplength")) != w:
            self.detail_text.configure(wraplength=w)

    def required_width(self) -> int:
        return sum(self._current_column_widths().values()) + icfg.SIDEBAR_CHROME_PAD_PX

    def _resolve_tree_fonts(self) -> tuple[tkfont.Font, tkfont.Font]:
        style = ttk.Style(self.frame)
        def _gf(sname: str, fallback: str) -> tkfont.Font:
            spec = style.lookup(sname, "font")
            if spec:
                for fn in (lambda: tkfont.nametofont(spec), lambda: tkfont.Font(root=self.frame, font=spec)):
                    try:
                        return fn()
                    except tk.TclError:
                        pass
            return tkfont.nametofont(fallback)
        return _gf("Treeview", "TkDefaultFont"), _gf("Treeview.Heading", "TkHeadingFont")

    def _current_column_widths(self) -> dict[str, int]:
        return {c: int(self.train_tree.column(c, "width")) for c in self.tree_headings}

    def _on_press(self, event: tk.Event) -> None:
        self._dragging_separator = self.train_tree.identify_region(event.x, event.y) == "separator"
        if self._dragging_separator:
            self._resize_drag_widths = self._current_column_widths()

    def _on_tree_drag_motion(self, _event: tk.Event) -> None:
        if self._dragging_separator and self._current_column_widths() != self._resize_drag_widths:
            self.disable_auto_column_widths()

    def _on_tree_button_release(self, _event: tk.Event) -> None:
        if not self._dragging_separator:
            return
        self._dragging_separator = False
        if self._current_column_widths() != self._resize_drag_widths:
            self.disable_auto_column_widths()
        else:
            snap = dict(self._resize_drag_widths)
            self.frame.after_idle(lambda: self._check_deferred(snap))

    def _check_deferred(self, before: dict[str, int]) -> None:
        try:
            if self.train_tree.winfo_exists() and self._current_column_widths() != before:
                self.disable_auto_column_widths()
        except tk.TclError:
            pass

    def disable_auto_column_widths(self) -> None:
        if self.auto_size_columns:
            self.auto_size_columns = False
            self._last_auto_widths.clear()
            self.reset_cols_btn.configure(state=tk.NORMAL)

    def reset_column_widths(self) -> None:
        self.auto_size_columns = True
        self._last_auto_widths.clear()
        self.reset_cols_btn.configure(state=tk.DISABLED)
        self.auto_fit_columns()

    def auto_fit_columns(self, rows_values: Sequence[tuple[str, ...]] | None = None) -> None:
        if not self.auto_size_columns:
            return
        cols = tuple(self.tree_headings)
        vals_list = rows_values if rows_values is not None else [tuple(str(v) for v in self.train_tree.item(i, "values")) for i in self.train_tree.get_children()]
        widths = [max(icfg.SIDEBAR_COL_MIN_WIDTH_PX, int(self._heading_font.measure(str(self.train_tree.heading(c, "text")))) + icfg.SIDEBAR_COL_HEADER_PAD_PX) for c in cols]
        mcell, cpad = self._cell_font.measure, icfg.SIDEBAR_COL_CELL_PAD_PX
        for vals in vals_list:
            for i, txt in enumerate(vals):
                if i < len(widths) and txt:
                    widths[i] = max(widths[i], int(mcell(txt)) + cpad)
        changed = False
        for c, w in zip(cols, widths):
            if self._last_auto_widths.get(c) != w:
                self.train_tree.column(c, width=w)
                self._last_auto_widths[c] = w
                changed = True
        if changed and self._on_columns_resized is not None:
            self._on_columns_resized()

    def sort_by_column(self, col: str) -> None:
        self.sort_reverse = not self.sort_reverse if self.sort_column == col else False
        self.sort_column = col
        self.update_sort_headings()
        self._on_sort_changed()

    def update_sort_headings(self) -> None:
        arr = " \u25BC" if self.sort_reverse else " \u25B2"
        for col, (lbl, _) in self.tree_headings.items():
            self.train_tree.heading(col, text=f"{lbl}{arr}" if col == self.sort_column else lbl)

    def filtered_trains(self, trains: Sequence[TrainPosition], vis: set[str], last_moved_fn: Callable[[str], datetime | None], now: datetime) -> list[TrainPosition]:
        q = self.search_var.get().strip().lower()
        items = [tr for tr in trains if tr.route_code in vis and (not q or q in f"{tr.run_number} {tr.line_name} {tr.direction_label} {tr.nearest_station_name} {tr.next_station_name}".lower())]
        items.sort(key=lambda t: train_sort_key(t, self.sort_column, now, last_moved_fn(train_key(t))), reverse=self.sort_reverse)
        return items

    def refresh(self, trains: Sequence[TrainPosition], visible_route_set: set[str], last_moved_fn: Callable[[str], datetime | None], now: datetime) -> None:
        """Diff (values, tag) via _row_cache to skip redundant Tcl updates; no-op when collapsed."""
        if not self.visible:
            return
        cur_order = list(self.train_tree.get_children())
        existing, seen, rendered, row_i = set(cur_order), set(), [], 0
        for tr in self.filtered_trains(trains, visible_route_set, last_moved_fn, now):
            k = train_key(tr)
            if k in seen:
                continue
            seen.add(k)
            age_txt, age_sec = format_age_timer(last_moved_fn(k), now)
            vals = (tr.run_number, CTA_LINES[tr.route_code].short_name, tr.direction_label, tr.nearest_station_name,
                    tr.next_station_name, format_arrival_countdown(tr.arrival_time, now, tr.is_approaching, tr.is_delayed), age_txt)
            rendered.append(vals)
            tag = classify_train_tag(tr, now, age_sec)
            state = (vals, tag)
            if k in existing:
                if self._row_cache.get(k) != state:
                    self.train_tree.item(k, values=vals, tags=(tag,))
                    self._row_cache[k] = state
                if row_i >= len(cur_order) or cur_order[row_i] != k:
                    self.train_tree.move(k, "", row_i)
                    if k in cur_order:
                        cur_order.remove(k)
                    cur_order.insert(row_i, k)
            else:
                self.train_tree.insert("", row_i, iid=k, values=vals, tags=(tag,))
                self._row_cache[k] = state
                existing.add(k)
                cur_order.insert(row_i, k)
            row_i += 1
        self.train_count_lbl.configure(text=f"Active Trains ({len(seen)})")
        for old in existing - seen:
            self.train_tree.delete(old)
            self._row_cache.pop(old, None)
        if self.auto_size_columns:
            self.auto_fit_columns(rendered)

    def update_detail_card(
        self, selected_key: str | None, match: TrainPosition | None, last_response_ts: datetime | None,
        moved_txt: str, smooth_mode: bool, smooth_result: SmoothMotionResult | None, now: datetime,
    ) -> None:
        if not self.visible:
            return
        if not selected_key:
            txt = "Click any train circle on the map or row above to inspect."
        elif match is None:
            txt = "Selected train is no longer active."
        else:
            arr = format_arrival_countdown(match.arrival_time, now, match.is_approaching, match.is_delayed)
            age, _ = format_age_timer(match.prediction_time, now)
            prdt = match.prediction_time.strftime("%H:%M:%S") if match.prediction_time else "N/A"
            api_ts = last_response_ts.strftime("%H:%M:%S") if last_response_ts else "N/A"
            flags = " · ".join(f for f, on in (("APPROACHING", match.is_approaching), ("DELAYED", match.is_delayed)) if on) or "In service"
            sm = ""
            if smooth_mode and smooth_result is not None:
                off = format_smooth_offset(smooth_result.offset_from_true_miles)
                sm = (f"\nSmooth Mode: Holding at {smooth_result.holding_station_name} (awaiting live check)  |  Δ vs true: {off}"
                      if smooth_result.holding_station_name
                      else f"\nSmooth Mode: {smooth_result.speed_mph:.1f} mph ({smooth_result.phase})  |  Δ vs true: {off}")
            txt = (f"Run #{match.run_number}  |  {match.line_name} ({match.line_color})\n"
                   f"Direction: {match.direction_label}  (heading {int(round(match.heading))}°)\n"
                   f"Nearest Station: {match.nearest_station_name} ({match.nearest_station_miles:.2f} mi)\n"
                   f"Next Station: {match.next_station_name}\nProjected Arrival: {arr}\n"
                   f"Prediction Time (prdt): {prdt}  (Age: {age})\nLast Moved (lat/lon): {moved_txt}\n"
                   f"API Feed (tmst): {api_ts}\nStatus: {flags}{sm}")
        if txt != self._last_detail_text:
            self.detail_text.configure(text=txt)
            self._last_detail_text = txt

    def sync_selection(self, key: str) -> None:
        if self.train_tree.exists(key):
            self.train_tree.selection_set(key)
            self.train_tree.see(key)


class BunchingLogWindow:
    """Popup showing edge & forward/rear train-pair bunching counters with vertical scrollbars."""
    def __init__(
        self, master: tk.Misc, tracker: BunchingTracker,
        on_edge_click: Callable[[DirectedEdge], None], on_pair_click: Callable[[tuple[str, str]], None],
        on_reset_counts: Callable[[], None],
    ) -> None:
        self._master, self._tracker = master, tracker
        self._on_edge_click, self._on_pair_click, self._on_reset_counts = on_edge_click, on_pair_click, on_reset_counts
        self.win: tk.Toplevel | None = None
        self.edge_tree: ttk.Treeview | None = None
        self.train_tree: ttk.Treeview | None = None

    def open(self) -> None:
        if self.win is not None and self.win.winfo_exists():
            self.win.lift()
            self.refresh()
            return
        win = tk.Toplevel(self._master)
        win.title("Bunching Event Counters (Real Location Data)")
        win.geometry(icfg.BUNCHING_LOG_GEOMETRY)
        win.configure(bg=cfg.COLOR_UI_BG)
        self.win = win
        def _close() -> None:
            self.win = self.edge_tree = self.train_tree = None
            win.destroy()
        win.protocol("WM_DELETE_WINDOW", _close)

        top = tk.Frame(win, bg=cfg.COLOR_UI_BG, padx=10, pady=8)
        top.pack(fill=tk.X)
        tk.Label(top, text="Novel Bunching Events — Click Any Row to Jump to Map Location",
                 bg=cfg.COLOR_UI_BG, fg=cfg.COLOR_TEXT_PRIMARY, font=(cfg.UI_FONT_FAMILY, 9, "bold")).pack(side=tk.LEFT)
        tk.Button(top, text="Reset Counts", command=self._on_reset_counts, bg=cfg.COLOR_MAP_BG,
                  fg=cfg.COLOR_TEXT_PRIMARY, relief=tk.GROOVE, padx=8, pady=2, font=(cfg.UI_FONT_FAMILY, 8), cursor="hand2").pack(side=tk.RIGHT)

        panes = tk.PanedWindow(win, orient=tk.VERTICAL, bg=cfg.COLOR_SASH, sashwidth=4)
        panes.pack(fill=tk.BOTH, expand=True, padx=10, pady=(0, 10))

        def _make_tree(title: str, cols: tuple[tuple[str, str, int, str], ...]) -> ttk.Treeview:
            fr = tk.LabelFrame(panes, text=title, bg=cfg.COLOR_MAP_BG, fg=cfg.COLOR_TEXT_PRIMARY,
                               font=(cfg.UI_FONT_FAMILY, 9, "bold"), padx=6, pady=6)
            fr.grid_rowconfigure(0, weight=1)
            fr.grid_columnconfigure(0, weight=1)
            tree = ttk.Treeview(fr, columns=tuple(c[0] for c in cols), show="headings")
            for cid, hdr, w, anc in cols:
                tree.heading(cid, text=hdr)
                tree.column(cid, width=w, anchor=anc)
            vsb = ttk.Scrollbar(fr, orient=tk.VERTICAL, command=tree.yview)
            tree.configure(yscrollcommand=vsb.set)
            tree.grid(row=0, column=0, sticky=tk.NSEW)
            vsb.grid(row=0, column=1, sticky=tk.NS)
            panes.add(fr, minsize=140, stretch="always")
            return tree

        self.edge_tree = _make_tree(" Edge Novel Bunching Events ", (
            ("edge", "Directed Edge (Line: From → To)", 380, tk.W), ("status", "Flag", 80, tk.CENTER), ("events", "Events", 70, tk.CENTER),
        ))
        self.train_tree = _make_tree(" Bunched Train Pairs (Forward / Rear) ", (
            ("pair", "Forward / Rear Train Pair", 440, tk.W), ("events", "Triggers", 90, tk.CENTER),
        ))
        def _click(tree: ttk.Treeview, n: int, cb) -> Callable[[tk.Event], None]:
            def _h(ev: tk.Event) -> None:
                parts = tree.identify_row(ev.y).split("|")
                if len(parts) == n:
                    cb(tuple(parts))
            return _h
        self.edge_tree.bind("<ButtonRelease-1>", _click(self.edge_tree, 3, self._on_edge_click))
        self.train_tree.bind("<ButtonRelease-1>", _click(self.train_tree, 2, self._on_pair_click))
        self.refresh()

    def refresh(self) -> None:
        if self.win is None or not self.win.winfo_exists():
            return
        if self.edge_tree is not None:
            self.edge_tree.delete(*self.edge_tree.get_children())
            for de, cnt in sorted(self._tracker.edge_counts.items(), key=lambda kv: (0 if kv[0] in self._tracker.active_edges else 1, -kv[1], kv[0])):
                self.edge_tree.insert("", tk.END, iid="|".join(de), values=(format_edge_label(de), "ACTIVE" if de in self._tracker.active_edges else "Cleared", cnt))
        if self.train_tree is not None:
            self.train_tree.delete(*self.train_tree.get_children())
            for pair, cnt in sorted(self._tracker.train_pair_counts.items(), key=lambda kv: (-kv[1], kv[0])):
                self.train_tree.insert("", tk.END, iid="|".join(pair), values=(format_train_pair_label(pair), cnt))

    def destroy(self) -> None:
        if self.win is not None:
            try:
                self.win.destroy()
            except tk.TclError:
                pass
            self.win = self.edge_tree = self.train_tree = None
