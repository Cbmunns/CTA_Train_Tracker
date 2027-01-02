"""Shared status indicator colors and compact key-bar widget builders."""

from __future__ import annotations

import tkinter as tk
from typing import List, Optional, Sequence, Tuple

from config import cta_config as cfg

# Backwards-compatible status color re-exports sourced from cta_config.py
COLOR_FRESH = cfg.COLOR_FRESH
COLOR_AGING = cfg.COLOR_AGING
COLOR_STALE = cfg.COLOR_STALE
COLOR_DELAYED = cfg.COLOR_DELAYED
COLOR_HOLDING = cfg.COLOR_HOLDING
COLOR_BUNCHING = cfg.COLOR_BUNCHING

MAP_KEY_ITEMS: Tuple[Tuple[str, str], ...] = (
    ("station", "Single-line station"),
    ("transfer", "Transfer station (multi-line)"),
    ("train", "Train + G/Y/R moved arrow"),
    ("counter", "Last-moved age (s) in dot (zoomed)"),
    ("delayed", "Purple ring = Delayed"),
    ("holding", "Amber ring = Holding (Smooth)"),
    ("nearest", "Blue dashed = Nearest station"),
    ("next", "Green dashed = Next station"),
    ("bunching", "Neon yellow = Bunching (2+)"),
)

# Like-kind semantic pairs/groups kept together on the same row whenever width allows:
# (Stations), (Train markers), (Train status rings), (Selected station rings), (Track alert).
MAP_KEY_GROUPS: Tuple[Tuple[int, ...], ...] = (
    (0, 1),
    (2, 3),
    (4, 5),
    (6, 7),
    (8,),
)


def pack_key_groups_into_rows(
    item_widths: Sequence[int],
    groups: Sequence[Tuple[int, ...]],
    max_width: int,
    item_gap_px: int = 10,
    group_gap_px: int = 17,
) -> Tuple[Tuple[Tuple[int, ...], ...], ...]:
    """Pack like-kind legend groups into balanced rows for ``max_width``.

    Keeps each semantic pair together contiguously on the same row whenever that
    pair fits within ``max_width`` (only splitting a pair on ultra-narrow widths).
    Uses First-Fit Decreasing over groups to minimize row count while dynamically
    reordering groups across widths, then orders rows cleanly by earliest item index.
    """
    if not groups or not item_widths:
        return ()
    limit = max(1, int(max_width))

    def _group_width(grp: Tuple[int, ...]) -> int:
        return sum(max(1, int(item_widths[i])) for i in grp) + item_gap_px * max(0, len(grp) - 1)

    orig_groups = [tuple(g) for g in groups if g]
    total_single = sum(_group_width(g) for g in orig_groups) + group_gap_px * max(0, len(orig_groups) - 1)
    if total_single <= limit:
        return (tuple(orig_groups),)

    # Only split a pair if the viewport is narrower than that individual pair.
    blocks: List[Tuple[int, Tuple[int, ...], int]] = []
    for g_ord, grp in enumerate(orig_groups):
        gw = _group_width(grp)
        if gw <= limit or len(grp) <= 1:
            blocks.append((g_ord, grp, gw))
        else:
            for item_idx in grp:
                blocks.append((g_ord, (item_idx,), max(1, int(item_widths[item_idx]))))

    blocks_sorted = sorted(blocks, key=lambda b: (-b[2], b[0], b[1][0]))
    rows: List[List[Tuple[int, Tuple[int, ...]]]] = []
    row_used: List[int] = []

    for g_ord, grp, gw in blocks_sorted:
        placed = False
        for r_i, used in enumerate(row_used):
            needed = used + group_gap_px + gw
            if needed <= limit:
                rows[r_i].append((g_ord, grp))
                row_used[r_i] = needed
                placed = True
                break
        if not placed:
            rows.append([(g_ord, grp)])
            row_used.append(gw)

    # Keep groups within each row and rows themselves in consistent logical order.
    ordered_rows: List[Tuple[int, Tuple[Tuple[int, ...], ...]]] = []
    for row in rows:
        row.sort(key=lambda entry: (entry[0], entry[1][0]))
        ordered_rows.append((row[0][0], tuple(grp for _ord, grp in row)))
    ordered_rows.sort(key=lambda r: (r[0], r[1][0][0]))
    return tuple(row_grps for _ord, row_grps in ordered_rows)


def pack_key_items_into_rows(
    item_widths: Sequence[int],
    max_width: int,
    gap_px: int = 12,
    groups: Optional[Sequence[Tuple[int, ...]]] = None,
    group_gap_px: Optional[int] = None,
) -> Tuple[Tuple[int, ...], ...]:
    """Dynamically pack legend item indices into balanced rows for ``max_width``."""
    n = len(item_widths)
    if n == 0:
        return ()
    eff_groups = groups if groups is not None else tuple((i,) for i in range(n))
    eff_group_gap = gap_px if group_gap_px is None else group_gap_px
    grouped_rows = pack_key_groups_into_rows(
        item_widths=item_widths,
        groups=eff_groups,
        max_width=max_width,
        item_gap_px=gap_px,
        group_gap_px=eff_group_gap,
    )
    return tuple(
        tuple(idx for grp in row for idx in grp)
        for row in grouped_rows
    )


def _draw_key_icon(ic: tk.Canvas, kind: str) -> None:
    """Render one compact legend glyph onto a 22x16 canvas."""
    blue_col = cfg.LINE_BRAND_COLORS["blue"][0]
    red_col = cfg.LINE_BRAND_COLORS["red"][0]
    green_col = cfg.LINE_BRAND_COLORS["g"][0]
    if kind == "station":
        ic.create_line(1, 8, 21, 8, fill=blue_col, width=3)
        ic.create_oval(7, 4, 15, 12, fill=cfg.COLOR_MAP_BG, outline=blue_col, width=1.6)
    elif kind == "transfer":
        ic.create_line(5, 8, 17, 8, fill=cfg.COLOR_TEXT_PRIMARY, width=9, capstyle=tk.ROUND)
        ic.create_line(5, 8, 17, 8, fill=cfg.COLOR_MAP_BG, width=6, capstyle=tk.ROUND)
    elif kind == "train":
        ic.create_oval(4, 2, 16, 14, fill=red_col, outline=cfg.COLOR_MAP_BG, width=1.5)
        ic.create_polygon(21, 8, 15, 4, 15, 12, fill=cfg.COLOR_FRESH, outline=cfg.COLOR_MAP_BG, width=0.8)
    elif kind == "counter":
        ic.create_oval(4, 1, 18, 15, fill=green_col, outline=cfg.COLOR_MAP_BG, width=1.2)
        ic.create_text(11, 8, text="12", fill=cfg.COLOR_MAP_BG, font=(cfg.UI_FONT_FAMILY, 6, "bold"))
    elif kind == "delayed":
        ic.create_oval(3, 1, 17, 15, fill="", outline=cfg.COLOR_DELAYED, width=2)
        ic.create_oval(6, 4, 14, 12, fill=cfg.COLOR_TEXT_MUTED, outline=cfg.COLOR_MAP_BG, width=1)
    elif kind == "holding":
        ic.create_oval(3, 1, 17, 15, fill="", outline=cfg.COLOR_HOLDING, width=2, dash=(3, 2))
        ic.create_oval(6, 4, 14, 12, fill=cfg.COLOR_TEXT_MUTED, outline=cfg.COLOR_MAP_BG, width=1)
    elif kind == "nearest":
        ic.create_oval(4, 1, 18, 15, fill="", outline=cfg.COLOR_NEAREST_STATION_RING, width=2, dash=(3, 2))
    elif kind == "next":
        ic.create_oval(4, 1, 18, 15, fill="", outline=cfg.COLOR_NEXT_STATION_RING, width=2, dash=(3, 2))
    elif kind == "bunching":
        ic.create_line(1, 10, 21, 10, fill=cfg.COLOR_TEXT_PRIMARY, width=11, capstyle=tk.ROUND)
        ic.create_line(1, 10, 21, 10, fill=cfg.COLOR_BUNCHING, width=9, capstyle=tk.ROUND)
        ic.create_line(1, 10, 21, 10, fill=cfg.COLOR_MAP_BG, width=5, capstyle=tk.ROUND)
        ic.create_line(1, 10, 21, 10, fill=red_col, width=2.5, capstyle=tk.ROUND)
        ic.create_line(11, 1, 11, 7, fill=cfg.COLOR_TEXT_PRIMARY, width=2, arrow=tk.LAST, arrowshape=(4, 5, 2.5))


class ResponsiveMapKeyBar(tk.Frame):
    """Map Key bar that keeps like-kind pairs together while adapting row shape to width."""

    _ITEM_GAP_PX: int = 10
    _GROUP_SEP_PAD_PX: int = 8
    _GROUP_GAP_PX: int = 17  # 8px left + 1px divider + 8px right
    _SIDE_HEADER_MIN_WIDTH_PX: int = 620
    _BAR_PAD_X_PX: int = 8
    _BAR_PAD_Y_PX: int = 5

    def __init__(self, parent: tk.Frame) -> None:
        super().__init__(
            parent,
            bg=cfg.COLOR_UI_BG,
            highlightbackground=cfg.COLOR_BORDER,
            highlightthickness=1,
            padx=self._BAR_PAD_X_PX,
            pady=self._BAR_PAD_Y_PX,
        )
        self._title_lbl = tk.Label(
            self,
            text="MAP KEY",
            bg=cfg.COLOR_UI_BG,
            fg=cfg.COLOR_TEXT_SECONDARY,
            font=(cfg.UI_FONT_FAMILY, 8, "bold"),
        )
        self._rows_host = tk.Frame(self, bg=cfg.COLOR_UI_BG)
        self._row_frames: List[tk.Frame] = []
        self._sep_widgets: List[tk.Frame] = []
        self._item_widgets: List[tk.Frame] = []
        self._item_labels: List[tk.Label] = []
        self._item_widths: List[int] = []
        self._title_width: int = 64
        self._layout_sig: Optional[Tuple[bool, Tuple[Tuple[Tuple[int, ...], ...], ...]]] = None
        self.current_grouped_rows: Tuple[Tuple[Tuple[int, ...], ...], ...] = ()
        self.current_rows: Tuple[Tuple[int, ...], ...] = ()
        self.header_on_top: bool = False

        for kind, text in MAP_KEY_ITEMS:
            cell = tk.Frame(self._rows_host, bg=cfg.COLOR_UI_BG)
            ic = tk.Canvas(cell, bg=cfg.COLOR_UI_BG, width=22, height=16, highlightthickness=0)
            ic.pack(side=tk.LEFT, padx=(0, 4))
            _draw_key_icon(ic, kind)
            lbl = tk.Label(
                cell,
                text=text,
                bg=cfg.COLOR_UI_BG,
                fg=cfg.COLOR_TEXT_SECONDARY,
                font=(cfg.UI_FONT_FAMILY, 8),
            )
            lbl.pack(side=tk.LEFT)
            self._item_widgets.append(cell)
            self._item_labels.append(lbl)

        self.bind("<Configure>", self._on_configure, add="+")
        self.reflow_for_width(720)

    def _measure_widths(self) -> None:
        if self._item_widths:
            return
        self._title_width = max(56, int(self._title_lbl.winfo_reqwidth()) + 14)
        self._item_widths = [
            max(48, 22 + 4 + int(lbl.winfo_reqwidth()) + 2)
            for lbl in self._item_labels
        ]

    @property
    def item_widths(self) -> Tuple[int, ...]:
        self._measure_widths()
        return tuple(self._item_widths)

    def _on_configure(self, event: tk.Event) -> None:
        w = int(getattr(event, "width", 0))
        if w >= 120:
            self.reflow_for_width(w)

    def reflow_for_width(self, available_bar_width: int) -> None:
        """Reflow grouped like-kind key items across balanced rows for the given width."""
        self._measure_widths()
        inner_w = max(140, int(available_bar_width) - (self._BAR_PAD_X_PX * 2 + 6))
        header_on_top = inner_w < self._SIDE_HEADER_MIN_WIDTH_PX
        rows_budget = inner_w if header_on_top else max(140, inner_w - self._title_width)
        grouped_rows = pack_key_groups_into_rows(
            self._item_widths,
            groups=MAP_KEY_GROUPS,
            max_width=rows_budget,
            item_gap_px=self._ITEM_GAP_PX,
            group_gap_px=self._GROUP_GAP_PX,
        )
        sig = (header_on_top, grouped_rows)
        if sig == self._layout_sig:
            return
        self._layout_sig = sig
        self.header_on_top = header_on_top
        self.current_grouped_rows = grouped_rows
        self.current_rows = tuple(
            tuple(idx for grp in row for idx in grp)
            for row in grouped_rows
        )

        self._title_lbl.pack_forget()
        self._rows_host.pack_forget()
        if header_on_top:
            self._title_lbl.pack(side=tk.TOP, anchor=tk.W, padx=(2, 0), pady=(0, 2))
            self._rows_host.pack(side=tk.TOP, fill=tk.X, expand=True)
        else:
            self._title_lbl.pack(side=tk.LEFT, anchor=tk.N, padx=(2, 10), pady=(2, 0))
            self._rows_host.pack(side=tk.LEFT, fill=tk.X, expand=True)

        for cell in self._item_widgets:
            cell.pack_forget()
        for sep in self._sep_widgets:
            sep.pack_forget()
        for rf in self._row_frames:
            rf.pack_forget()

        while len(self._row_frames) < len(grouped_rows):
            self._row_frames.append(tk.Frame(self._rows_host, bg=cfg.COLOR_UI_BG))

        sep_used = 0
        for r_idx, row_groups in enumerate(grouped_rows):
            rf = self._row_frames[r_idx]
            rf.pack(side=tk.TOP, fill=tk.X, anchor=tk.W, pady=1)
            for g_pos, grp in enumerate(row_groups):
                if g_pos > 0:
                    if sep_used >= len(self._sep_widgets):
                        self._sep_widgets.append(
                            tk.Frame(self._rows_host, bg=cfg.COLOR_SASH, width=1, height=13)
                        )
                    sep = self._sep_widgets[sep_used]
                    sep_used += 1
                    sep.pack(
                        in_=rf,
                        side=tk.LEFT,
                        padx=(self._GROUP_SEP_PAD_PX, self._GROUP_SEP_PAD_PX),
                        pady=1,
                    )
                    sep.lift(rf)
                for i_pos, item_idx in enumerate(grp):
                    cell = self._item_widgets[item_idx]
                    right_pad = self._ITEM_GAP_PX if i_pos < len(grp) - 1 else 0
                    cell.pack(in_=rf, side=tk.LEFT, anchor=tk.W, padx=(0, right_pad))
                    cell.lift(rf)


def build_map_key_bar(parent: tk.Frame) -> ResponsiveMapKeyBar:
    """Create the dynamically reflowing Map Key bar docked below the Chicago map canvas."""
    bar = ResponsiveMapKeyBar(parent)
    bar.pack(side=tk.BOTTOM, fill=tk.X)
    return bar


def build_sidebar_key_table(parent: tk.Frame) -> tk.LabelFrame:
    """Create the compact Active Trains Key table inside the right sidebar."""
    key_frame = tk.LabelFrame(
        parent,
        text=" Active Trains Key ",
        bg=cfg.COLOR_MAP_BG,
        fg=cfg.COLOR_TEXT_PRIMARY,
        font=(cfg.UI_FONT_FAMILY, 8, "bold"),
        padx=8,
        pady=5,
    )
    key_frame.pack(fill=tk.X, padx=10, pady=(0, 10))

    due_sec = int(round(cfg.DUE_THRESHOLD_SECONDS))
    entries = (
        (0, 0, cfg.COLOR_FRESH, "● Fresh", f"Green (moved < {cfg.AGE_AGING_SECONDS}s)"),
        (0, 1, cfg.COLOR_AGING, "● Aging", f"Yellow (moved {cfg.AGE_AGING_SECONDS}–{cfg.AGE_STALE_SECONDS - 1}s)"),
        (1, 0, cfg.COLOR_STALE, "● Stale", f"Red (moved ≥ {cfg.AGE_STALE_SECONDS}s)"),
        (1, 1, cfg.COLOR_TEXT_SUBTLE, "ETA Due", f"≤ {due_sec}s / approaching"),
        (2, 0, cfg.COLOR_DELAYED, "● Delayed", "Purple (isDly=1)"),
        (2, 1, cfg.COLOR_TEXT_SUBTLE, "Live only", "Scheduled excluded"),
    )
    for row, col, color, badge, desc in entries:
        cell = tk.Frame(key_frame, bg=cfg.COLOR_MAP_BG)
        cell.grid(row=row, column=col, sticky=tk.W, padx=(2, 12), pady=1)
        tk.Label(
            cell,
            text=badge,
            bg=cfg.COLOR_MAP_BG,
            fg=color,
            font=(cfg.UI_FONT_FAMILY, 8, "bold"),
        ).pack(side=tk.LEFT, padx=(0, 4))
        tk.Label(
            cell,
            text=f"— {desc}",
            bg=cfg.COLOR_MAP_BG,
            fg=cfg.COLOR_TEXT_SUBTLE,
            font=(cfg.UI_FONT_FAMILY, 8),
        ).pack(side=tk.LEFT)

    return key_frame
