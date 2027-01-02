"""Sidebar (Active Trains table + detail card) and Bunching Log popup UI panels."""

from __future__ import annotations

from datetime import datetime
import tkinter as tk
from tkinter import font as tkfont
from tkinter import ttk
from typing import Callable, Dict, List, Optional, Sequence, Set, Tuple

from config import cta_config as cfg
from config import cta_internals_config as icfg
from backend.cta_api import TrainPosition, format_age_timer, format_arrival_countdown, train_key
from engine.cta_bunching import (
    BunchingTracker,
    DirectedEdge,
    classify_train_tag,
    format_edge_label,
    format_train_pair_label,
    train_sort_key,
)
from engine.cta_data import CTA_LINES
from engine.cta_motion import SmoothMotionResult, format_smooth_offset
from frontend.cta_widgets import build_sidebar_key_table


class ActiveTrainsSidebar:
    """Collapsible right-side panel with 7-column auto-sizing sortable Active Trains table and detail card."""

    def __init__(
        self,
        parent: tk.Widget,
        search_var: tk.StringVar,
        on_search_changed: Callable[[], None],
        on_sort_changed: Callable[[], None],
        on_select_train: Callable[[str], None],
        on_columns_resized: Optional[Callable[[], None]] = None,
    ) -> None:
        self.frame = tk.Frame(parent, bg=cfg.COLOR_UI_BG, width=cfg.SIDEBAR_DEFAULT_WIDTH)
        self.search_var = search_var
        self._on_sort_changed = on_sort_changed
        self._on_select_train = on_select_train
        self._on_columns_resized = on_columns_resized
        self.visible: bool = True
        self.sort_column: str = "line"
        self.sort_reverse: bool = False
        self.auto_size_columns: bool = True
        self._dragging_separator: bool = False
        self._resize_drag_widths: Dict[str, int] = {}
        self._last_auto_widths: Dict[str, int] = {}
        self._heading_widths: Dict[str, int] = {}
        self._cell_measure_cache: Dict[str, int] = {}
        self._row_cache: Dict[str, Tuple[Tuple[str, ...], str]] = {}
        self._last_count_text: Optional[str] = None
        self._last_detail_text: Optional[str] = None
        self._suppress_select_key: Optional[str] = None
        self._suppress_after_id: Optional[str] = None

        sb_header = tk.Frame(self.frame, bg=cfg.COLOR_UI_BG, padx=10, pady=8)
        sb_header.pack(fill=tk.X)
        self.train_count_lbl = tk.Label(
            sb_header,
            text="Active Trains (0)",
            bg=cfg.COLOR_UI_BG,
            fg=cfg.COLOR_TEXT_PRIMARY,
            font=(cfg.UI_FONT_FAMILY, 10, "bold"),
        )
        self.train_count_lbl.pack(side=tk.LEFT)

        self.reset_cols_btn = tk.Button(
            sb_header,
            text="Reset Cols",
            command=self.reset_column_widths,
            bg=cfg.COLOR_BTN_BG,
            fg=cfg.COLOR_TEXT_PRIMARY,
            relief=tk.GROOVE,
            padx=6,
            pady=1,
            font=(cfg.UI_FONT_FAMILY, 8),
            state=tk.DISABLED,
            cursor="hand2",
        )
        self.reset_cols_btn.pack(side=tk.RIGHT, padx=(6, 0))

        ttk.Entry(sb_header, textvariable=self.search_var, width=14).pack(side=tk.RIGHT)
        self.search_var.trace_add("write", lambda *_: on_search_changed())
        tk.Label(
            sb_header,
            text="Filter:",
            bg=cfg.COLOR_UI_BG,
            fg=cfg.COLOR_TEXT_MUTED,
            font=(cfg.UI_FONT_FAMILY, 9),
        ).pack(side=tk.RIGHT, padx=(0, 4))

        table_frame = tk.Frame(
            self.frame,
            bg=cfg.COLOR_MAP_BG,
            highlightbackground=cfg.COLOR_BORDER,
            highlightthickness=1,
        )
        table_frame.pack(fill=tk.BOTH, expand=True, padx=10, pady=(0, 8))
        table_frame.grid_rowconfigure(0, weight=1)
        table_frame.grid_columnconfigure(0, weight=1)

        columns = tuple(cfg.SIDEBAR_TREE_COLUMNS.keys())
        self.train_tree = ttk.Treeview(table_frame, columns=columns, show="headings", selectmode="browse")
        self.tree_headings: Dict[str, Tuple[str, int]] = dict(cfg.SIDEBAR_TREE_COLUMNS)
        self._cell_font, self._heading_font = self._resolve_tree_fonts()
        for col, (label, width) in self.tree_headings.items():
            self.train_tree.heading(col, text=label, command=lambda c=col: self.sort_by_column(c))
            self.train_tree.column(
                col,
                width=width,
                minwidth=icfg.SIDEBAR_COL_MIN_WIDTH_PX,
                anchor=tk.W,
                stretch=False,
            )
        self.update_sort_headings()

        self.train_tree.tag_configure("fresh", foreground=cfg.COLOR_FRESH)
        self.train_tree.tag_configure("aging", foreground=cfg.COLOR_AGING)
        self.train_tree.tag_configure("stale", foreground=cfg.COLOR_STALE)
        self.train_tree.tag_configure("delayed", foreground=cfg.COLOR_DELAYED)

        vsb = ttk.Scrollbar(table_frame, orient=tk.VERTICAL, command=self.train_tree.yview)
        hsb = ttk.Scrollbar(table_frame, orient=tk.HORIZONTAL, command=self.train_tree.xview)
        self.train_tree.configure(yscrollcommand=vsb.set, xscrollcommand=hsb.set)
        self.train_tree.grid(row=0, column=0, sticky=tk.NSEW)
        vsb.grid(row=0, column=1, sticky=tk.NS)
        hsb.grid(row=1, column=0, sticky=tk.EW)
        self.train_tree.bind("<<TreeviewSelect>>", self._handle_tree_select)
        self.train_tree.bind("<Destroy>", self._on_tree_destroy, add="+")
        self.train_tree.bind("<ButtonPress-1>", self._on_tree_button_press, add="+")
        self.train_tree.bind("<B1-Motion>", self._on_tree_drag_motion, add="+")
        self.train_tree.bind("<ButtonRelease-1>", self._on_tree_button_release, add="+")
        self.auto_fit_columns()

        self.detail_card = tk.LabelFrame(
            self.frame,
            text=" Selected Train Details ",
            bg=cfg.COLOR_MAP_BG,
            fg=cfg.COLOR_TEXT_PRIMARY,
            font=(cfg.UI_FONT_FAMILY, 9, "bold"),
            padx=10,
            pady=8,
        )
        self.detail_card.pack(fill=tk.X, padx=10, pady=(0, 6))
        self.detail_text = tk.Label(
            self.detail_card,
            text="Click any train circle on the map or row above to inspect.",
            bg=cfg.COLOR_MAP_BG,
            fg=cfg.COLOR_TEXT_SECONDARY,
            font=(cfg.UI_FONT_FAMILY, 9),
            justify=tk.LEFT,
            anchor=tk.W,
            wraplength=390,
        )
        self.detail_text.pack(fill=tk.X)
        self.frame.bind("<Configure>", self._on_frame_configure, add="+")
        build_sidebar_key_table(self.frame)

    def _on_frame_configure(self, event: tk.Event) -> None:
        wrap = max(260, int(event.width) - 42)
        if int(self.detail_text.cget("wraplength")) != wrap:
            self.detail_text.configure(wraplength=wrap)

    def required_width(self) -> int:
        """Return total sidebar pixel width needed to display all columns without clipping."""
        return sum(self._current_column_widths().values()) + icfg.SIDEBAR_CHROME_PAD_PX

    def _resolve_tree_fonts(self) -> Tuple[tkfont.Font, tkfont.Font]:
        style = ttk.Style(self.frame)

        def _get_font(style_name: str, fallback_name: str) -> tkfont.Font:
            spec = style.lookup(style_name, "font")
            if spec:
                try:
                    return tkfont.nametofont(spec)
                except tk.TclError:
                    try:
                        return tkfont.Font(root=self.frame, font=spec)
                    except tk.TclError:
                        pass
            return tkfont.nametofont(fallback_name)

        return (
            _get_font("Treeview", "TkDefaultFont"),
            _get_font("Treeview.Heading", "TkHeadingFont"),
        )

    def _current_column_widths(self) -> Dict[str, int]:
        return {col: int(self.train_tree.column(col, "width")) for col in self.tree_headings}

    def _on_tree_button_press(self, event: tk.Event) -> None:
        if self.train_tree.identify_region(event.x, event.y) == "separator":
            self._dragging_separator = True
            self._resize_drag_widths = self._current_column_widths()
        else:
            self._dragging_separator = False

    def _on_tree_drag_motion(self, _event: tk.Event) -> None:
        if not self._dragging_separator:
            return
        if self._current_column_widths() != self._resize_drag_widths:
            self.disable_auto_column_widths()

    def _on_tree_button_release(self, _event: tk.Event) -> None:
        if not self._dragging_separator:
            return
        self._dragging_separator = False
        if self._current_column_widths() != self._resize_drag_widths:
            self.disable_auto_column_widths()
        else:
            # Check once more after Tk's class binding completes the release.
            snapshot = dict(self._resize_drag_widths)
            self.frame.after_idle(lambda: self._check_deferred_resize(snapshot))

    def _check_deferred_resize(self, before: Dict[str, int]) -> None:
        try:
            if self.train_tree.winfo_exists() and self._current_column_widths() != before:
                self.disable_auto_column_widths()
        except tk.TclError:
            pass

    def disable_auto_column_widths(self) -> None:
        """Turn off automatic column sizing after manual user adjustment."""
        if not self.auto_size_columns:
            return
        self.auto_size_columns = False
        self._last_auto_widths.clear()
        self.reset_cols_btn.configure(state=tk.NORMAL)

    def reset_column_widths(self) -> None:
        """Re-enable automatic text-based column sizing and immediately fit columns."""
        self.auto_size_columns = True
        self._last_auto_widths.clear()
        self.reset_cols_btn.configure(state=tk.DISABLED)
        self.auto_fit_columns()

    def auto_fit_columns(self, rows_values: Optional[Sequence[Tuple[str, ...]]] = None) -> None:
        """Auto-size every Treeview column to fit its header and visible cell text."""
        if not self.auto_size_columns:
            return
        cols = tuple(self.tree_headings.keys())
        if rows_values is None:
            rows_values = [
                tuple(str(v) for v in self.train_tree.item(iid, "values"))
                for iid in self.train_tree.get_children()
            ]

        max_widths: List[int] = [
            self._heading_widths.get(
                col,
                max(
                    icfg.SIDEBAR_COL_MIN_WIDTH_PX,
                    int(self._heading_font.measure(str(self.train_tree.heading(col, "text"))))
                    + icfg.SIDEBAR_COL_HEADER_PAD_PX,
                ),
            )
            for col in cols
        ]
        measure_cell = self._cell_font.measure
        cell_cache = self._cell_measure_cache
        if len(cell_cache) > 2048:
            cell_cache.clear()
        cell_pad = icfg.SIDEBAR_COL_CELL_PAD_PX
        for vals in rows_values:
            for i, text in enumerate(vals):
                if i < len(max_widths) and text:
                    tw = cell_cache.get(text)
                    if tw is None:
                        tw = int(measure_cell(text))
                        cell_cache[text] = tw
                    w = tw + cell_pad
                    if w > max_widths[i]:
                        max_widths[i] = w

        changed = False
        for col, width in zip(cols, max_widths):
            if self._last_auto_widths.get(col) != width:
                self.train_tree.column(col, width=width)
                self._last_auto_widths[col] = width
                changed = True
        if changed and self._on_columns_resized is not None:
            self._on_columns_resized()

    def _handle_tree_select(self, _event: tk.Event) -> None:
        sel = self.train_tree.selection()
        if not sel:
            return
        if self._suppress_select_key is not None and sel[0] == self._suppress_select_key:
            self._suppress_select_key = None
            return
        self._suppress_select_key = None
        self._on_select_train(sel[0])

    def sort_by_column(self, col: str) -> None:
        if self.sort_column == col:
            self.sort_reverse = not self.sort_reverse
        else:
            self.sort_column = col
            self.sort_reverse = False
        self.update_sort_headings()
        self._on_sort_changed()

    def update_sort_headings(self) -> None:
        arrow = " \u25BC" if self.sort_reverse else " \u25B2"
        for col, (label, _width) in self.tree_headings.items():
            hdr = f"{label}{arrow}" if col == self.sort_column else label
            self.train_tree.heading(col, text=hdr)
            self._heading_widths[col] = max(
                icfg.SIDEBAR_COL_MIN_WIDTH_PX,
                int(self._heading_font.measure(hdr)) + icfg.SIDEBAR_COL_HEADER_PAD_PX,
            )

    def filtered_trains(
        self,
        trains: Sequence[TrainPosition],
        visible_route_set: Set[str],
        last_moved_fn: Callable[[str], Optional[datetime]],
        now: datetime,
    ) -> List[TrainPosition]:
        q = self.search_var.get().strip().lower()
        items: List[TrainPosition] = []
        for tr in trains:
            if tr.route_code not in visible_route_set:
                continue
            if q:
                blob = (
                    f"{tr.run_number} {tr.line_name} {tr.direction_label} "
                    f"{tr.nearest_station_name} {tr.next_station_name}"
                ).lower()
                if q not in blob:
                    continue
            items.append(tr)
        items.sort(
            key=lambda t: train_sort_key(t, self.sort_column, now, last_moved_fn(train_key(t))),
            reverse=self.sort_reverse,
        )
        return items

    def refresh(
        self,
        trains: Sequence[TrainPosition],
        visible_route_set: Set[str],
        last_moved_fn: Callable[[str], Optional[datetime]],
        now: datetime,
    ) -> None:
        if not self.visible:
            return
        visible = self.filtered_trains(trains, visible_route_set, last_moved_fn, now)

        # Deduplicate desired keys and delete stale rows BEFORE reordering to avoid O(N^2) shifts.
        dedup_visible: List[Tuple[str, TrainPosition]] = []
        desired_keys: Set[str] = set()
        for tr in visible:
            key = train_key(tr)
            if key not in desired_keys:
                desired_keys.add(key)
                dedup_visible.append((key, tr))

        raw_children = list(self.train_tree.get_children())
        existing = set(raw_children)
        stale_keys = existing - desired_keys
        if stale_keys:
            for old_key in stale_keys:
                self.train_tree.delete(old_key)
                self._row_cache.pop(old_key, None)
            existing -= stale_keys
            current_order = [k for k in raw_children if k not in stale_keys]
        else:
            current_order = raw_children

        rendered_rows: List[Tuple[str, ...]] = []
        for row_idx, (key, tr) in enumerate(dedup_visible):
            arr_txt = format_arrival_countdown(tr.arrival_time, now, tr.is_approaching, tr.is_delayed)
            age_txt, age_sec = format_age_timer(last_moved_fn(key), now)
            values = (
                tr.run_number,
                CTA_LINES[tr.route_code].short_name,
                tr.direction_label,
                tr.nearest_station_name,
                tr.next_station_name,
                arr_txt,
                age_txt,
            )
            rendered_rows.append(values)
            tag = classify_train_tag(tr, now, age_sec)
            row_state = (values, tag)
            if key in existing:
                if self._row_cache.get(key) != row_state:
                    self.train_tree.item(key, values=values, tags=(tag,))
                    self._row_cache[key] = row_state
                if row_idx >= len(current_order) or current_order[row_idx] != key:
                    self.train_tree.move(key, "", row_idx)
                    if key in current_order:
                        current_order.remove(key)
                    current_order.insert(row_idx, key)
            else:
                self.train_tree.insert("", row_idx, iid=key, values=values, tags=(tag,))
                self._row_cache[key] = row_state
                existing.add(key)
                current_order.insert(row_idx, key)

        count_txt = f"Active Trains ({len(desired_keys)})"
        if count_txt != self._last_count_text:
            self.train_count_lbl.configure(text=count_txt)
            self._last_count_text = count_txt
        if self.auto_size_columns:
            self.auto_fit_columns(rendered_rows)

    def update_detail_card(
        self,
        selected_key: Optional[str],
        match: Optional[TrainPosition],
        last_response_ts: Optional[datetime],
        moved_txt: str,
        smooth_mode: bool,
        smooth_result: Optional[SmoothMotionResult],
        now: datetime,
    ) -> None:
        if not self.visible:
            return
        if not selected_key:
            new_text = "Click any train circle on the map or row above to inspect."
        elif match is None:
            new_text = "Selected train is no longer active."
        else:
            arr_txt = format_arrival_countdown(match.arrival_time, now, match.is_approaching, match.is_delayed)
            age_txt, _ = format_age_timer(match.prediction_time, now)
            prdt_txt = match.prediction_time.strftime("%H:%M:%S") if match.prediction_time else "N/A"
            api_ts_txt = last_response_ts.strftime("%H:%M:%S") if last_response_ts else "N/A"
            flags_txt = [f for f, cond in (("APPROACHING", match.is_approaching), ("DELAYED", match.is_delayed)) if cond]
            status_line = " · ".join(flags_txt) if flags_txt else "In service"
            smooth_extra = ""
            if smooth_mode and smooth_result is not None:
                off_txt = format_smooth_offset(smooth_result.offset_from_true_miles)
                if smooth_result.holding_station_name:
                    smooth_extra = (
                        f"\nSmooth Mode: Holding at {smooth_result.holding_station_name} "
                        f"(awaiting live check)  |  Δ vs true: {off_txt}"
                    )
                else:
                    smooth_extra = (
                        f"\nSmooth Mode: {smooth_result.speed_mph:.1f} mph ({smooth_result.phase})  |  "
                        f"Δ vs true: {off_txt}"
                    )

            new_text = (
                f"Run #{match.run_number}  |  {match.line_name} ({match.line_color})\n"
                f"Direction: {match.direction_label}  (heading {int(round(match.heading))}°)\n"
                f"Nearest Station: {match.nearest_station_name} ({match.nearest_station_miles:.2f} mi)\n"
                f"Next Station: {match.next_station_name}\n"
                f"Projected Arrival: {arr_txt}\n"
                f"Prediction Time (prdt): {prdt_txt}  (Age: {age_txt})\n"
                f"Last Moved (lat/lon): {moved_txt}\n"
                f"API Feed (tmst): {api_ts_txt}\n"
                f"Status: {status_line}{smooth_extra}"
            )

        if new_text != self._last_detail_text:
            self.detail_text.configure(text=new_text)
            self._last_detail_text = new_text

    def sync_selection(self, key: str) -> None:
        if self.train_tree.exists(key):
            if self.train_tree.selection() != (key,):
                self._suppress_select_key = key
                self.train_tree.selection_set(key)
                if self._suppress_after_id is not None:
                    try:
                        self.train_tree.after_cancel(self._suppress_after_id)
                    except tk.TclError:
                        pass
                self._suppress_after_id = self.train_tree.after_idle(self._clear_suppressed_select)
            self.train_tree.see(key)

    def _clear_suppressed_select(self) -> None:
        self._suppress_after_id = None
        self._suppress_select_key = None

    def _on_tree_destroy(self, _event: tk.Event) -> None:
        if self._suppress_after_id is not None:
            try:
                self.train_tree.after_cancel(self._suppress_after_id)
            except tk.TclError:
                pass
            self._suppress_after_id = None


class BunchingLogWindow:
    """Popup window listing novel edge & forward/rear pair bunching counters with click-to-jump."""

    def __init__(
        self,
        master: tk.Misc,
        tracker: BunchingTracker,
        on_edge_click: Callable[[DirectedEdge], None],
        on_pair_click: Callable[[Tuple[str, str]], None],
        on_reset_counts: Callable[[], None],
    ) -> None:
        self._master = master
        self._tracker = tracker
        self._on_edge_click = on_edge_click
        self._on_pair_click = on_pair_click
        self._on_reset_counts = on_reset_counts
        self.win: Optional[tk.Toplevel] = None
        self.edge_tree: Optional[ttk.Treeview] = None
        self.train_tree: Optional[ttk.Treeview] = None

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

        def _on_close() -> None:
            self.win = None
            self.edge_tree = None
            self.train_tree = None
            win.destroy()

        win.protocol("WM_DELETE_WINDOW", _on_close)

        top = tk.Frame(win, bg=cfg.COLOR_UI_BG, padx=10, pady=8)
        top.pack(fill=tk.X)
        tk.Label(
            top,
            text="Novel Bunching Events — Click Any Row to Jump to Map Location",
            bg=cfg.COLOR_UI_BG,
            fg=cfg.COLOR_TEXT_PRIMARY,
            font=(cfg.UI_FONT_FAMILY, 9, "bold"),
        ).pack(side=tk.LEFT)
        tk.Button(
            top,
            text="Reset Counts",
            command=self._on_reset_counts,
            bg=cfg.COLOR_MAP_BG,
            fg=cfg.COLOR_TEXT_PRIMARY,
            relief=tk.GROOVE,
            padx=8,
            pady=2,
            font=(cfg.UI_FONT_FAMILY, 8),
            cursor="hand2",
        ).pack(side=tk.RIGHT)

        panes = tk.PanedWindow(win, orient=tk.VERTICAL, bg=cfg.COLOR_SASH, sashwidth=4)
        panes.pack(fill=tk.BOTH, expand=True, padx=10, pady=(0, 10))

        edge_frame = tk.LabelFrame(
            panes,
            text=" Edge Novel Bunching Events ",
            bg=cfg.COLOR_MAP_BG,
            fg=cfg.COLOR_TEXT_PRIMARY,
            font=(cfg.UI_FONT_FAMILY, 9, "bold"),
            padx=6,
            pady=6,
        )
        edge_frame.grid_rowconfigure(0, weight=1)
        edge_frame.grid_columnconfigure(0, weight=1)
        edge_tree = ttk.Treeview(edge_frame, columns=("edge", "status", "events"), show="headings")
        edge_tree.heading("edge", text="Directed Edge (Line: From → To)")
        edge_tree.heading("status", text="Flag")
        edge_tree.heading("events", text="Events")
        edge_tree.column("edge", width=380, anchor=tk.W)
        edge_tree.column("status", width=80, anchor=tk.CENTER)
        edge_tree.column("events", width=70, anchor=tk.CENTER)
        edge_vsb = ttk.Scrollbar(edge_frame, orient=tk.VERTICAL, command=edge_tree.yview)
        edge_tree.configure(yscrollcommand=edge_vsb.set)
        edge_tree.grid(row=0, column=0, sticky=tk.NSEW)
        edge_vsb.grid(row=0, column=1, sticky=tk.NS)
        panes.add(edge_frame, minsize=140, stretch="always")

        train_frame = tk.LabelFrame(
            panes,
            text=" Bunched Train Pairs (Forward / Rear) ",
            bg=cfg.COLOR_MAP_BG,
            fg=cfg.COLOR_TEXT_PRIMARY,
            font=(cfg.UI_FONT_FAMILY, 9, "bold"),
            padx=6,
            pady=6,
        )
        train_frame.grid_rowconfigure(0, weight=1)
        train_frame.grid_columnconfigure(0, weight=1)
        train_tree = ttk.Treeview(train_frame, columns=("pair", "events"), show="headings")
        train_tree.heading("pair", text="Forward / Rear Train Pair")
        train_tree.heading("events", text="Triggers")
        train_tree.column("pair", width=440, anchor=tk.W)
        train_tree.column("events", width=90, anchor=tk.CENTER)
        train_vsb = ttk.Scrollbar(train_frame, orient=tk.VERTICAL, command=train_tree.yview)
        train_tree.configure(yscrollcommand=train_vsb.set)
        train_tree.grid(row=0, column=0, sticky=tk.NSEW)
        train_vsb.grid(row=0, column=1, sticky=tk.NS)
        panes.add(train_frame, minsize=140, stretch="always")

        def _handle_edge_click(event: tk.Event) -> None:
            iid = edge_tree.identify_row(event.y)
            if not iid:
                return
            parts = iid.split("|")
            if len(parts) == 3:
                self._on_edge_click((parts[0], parts[1], parts[2]))

        def _handle_pair_click(event: tk.Event) -> None:
            iid = train_tree.identify_row(event.y)
            if not iid:
                return
            parts = iid.split("|")
            if len(parts) == 2:
                self._on_pair_click((parts[0], parts[1]))

        edge_tree.bind("<ButtonRelease-1>", _handle_edge_click)
        train_tree.bind("<ButtonRelease-1>", _handle_pair_click)

        self.edge_tree = edge_tree
        self.train_tree = train_tree
        self.refresh()

    def refresh(self) -> None:
        if self.win is None or not self.win.winfo_exists():
            return
        if self.edge_tree is not None:
            for item in self.edge_tree.get_children():
                self.edge_tree.delete(item)
            sorted_edges = sorted(
                self._tracker.edge_counts.items(),
                key=lambda kv: (0 if kv[0] in self._tracker.active_edges else 1, -kv[1], kv[0]),
            )
            for dir_edge, count in sorted_edges:
                active_txt = "ACTIVE" if dir_edge in self._tracker.active_edges else "Cleared"
                iid = f"{dir_edge[0]}|{dir_edge[1]}|{dir_edge[2]}"
                self.edge_tree.insert(
                    "", tk.END, iid=iid, values=(format_edge_label(dir_edge), active_txt, count),
                )
        if self.train_tree is not None:
            for item in self.train_tree.get_children():
                self.train_tree.delete(item)
            sorted_pairs = sorted(
                self._tracker.train_pair_counts.items(),
                key=lambda kv: (-kv[1], kv[0]),
            )
            for pair, count in sorted_pairs:
                iid = f"{pair[0]}|{pair[1]}"
                self.train_tree.insert(
                    "", tk.END, iid=iid, values=(format_train_pair_label(pair), count),
                )

    def destroy(self) -> None:
        if self.win is not None:
            try:
                self.win.destroy()
            except tk.TclError:
                pass
            self.win = None
            self.edge_tree = None
            self.train_tree = None
