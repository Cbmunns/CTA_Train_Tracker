"""Status indicator colors and responsive Map Key / Sidebar Key builders."""
from __future__ import annotations

import tkinter as tk
from typing import Sequence

from config import cta_config as cfg

COLOR_FRESH = cfg.COLOR_FRESH
COLOR_AGING = cfg.COLOR_AGING
COLOR_STALE = cfg.COLOR_STALE
COLOR_DELAYED = cfg.COLOR_DELAYED
COLOR_HOLDING = cfg.COLOR_HOLDING
COLOR_BUNCHING = cfg.COLOR_BUNCHING

MAP_KEY_ITEMS: tuple[tuple[str, str], ...] = (
    ("station", "Single-line station"), ("transfer", "Transfer station (multi-line)"),
    ("train", "Train + G/Y/R moved arrow"), ("counter", "Last-moved age (s) in dot (zoomed)"),
    ("delayed", "Purple ring = Delayed"), ("holding", "Amber ring = Holding (Smooth)"),
    ("nearest", "Blue dashed = Nearest station"), ("next", "Green dashed = Next station"),
    ("bunching", "Neon yellow = Bunching (2+)"),
)
# Like-kind semantic pairs kept together whenever width allows:
# (Stations), (Train markers), (Status rings), (Selected station rings), (Bunching).
MAP_KEY_GROUPS: tuple[tuple[int, ...], ...] = ((0, 1), (2, 3), (4, 5), (6, 7), (8,))


def pack_key_groups_into_rows(
    item_widths: Sequence[int], groups: Sequence[tuple[int, ...]], max_width: int,
    item_gap_px: int = 10, group_gap_px: int = 17,
) -> tuple[tuple[tuple[int, ...], ...], ...]:
    """Pack legend groups into balanced rows via First-Fit Decreasing, splitting only on narrow widths."""
    if not groups or not item_widths:
        return ()
    limit = max(1, int(max_width))
    gw_fn = lambda g: sum(max(1, int(item_widths[i])) for i in g) + item_gap_px * max(0, len(g) - 1)
    orig = [tuple(g) for g in groups if g]
    if sum(gw_fn(g) for g in orig) + group_gap_px * max(0, len(orig) - 1) <= limit:
        return (tuple(orig),)
    blocks: list[tuple[int, tuple[int, ...], int]] = []
    for gi, g in enumerate(orig):
        gw = gw_fn(g)
        if gw <= limit or len(g) <= 1:
            blocks.append((gi, g, gw))
        else:
            blocks.extend((gi, (idx,), max(1, int(item_widths[idx]))) for idx in g)
    blocks.sort(key=lambda b: (-b[2], b[0], b[1][0]))
    rows: list[list[tuple[int, tuple[int, ...]]]] = []
    used: list[int] = []
    for gi, g, gw in blocks:
        for ri, u in enumerate(used):
            if u + group_gap_px + gw <= limit:
                rows[ri].append((gi, g))
                used[ri] = u + group_gap_px + gw
                break
        else:
            rows.append([(gi, g)])
            used.append(gw)
    ordered = []
    for r in rows:
        r.sort(key=lambda e: (e[0], e[1][0]))
        ordered.append((r[0][0], tuple(g for _, g in r)))
    ordered.sort(key=lambda r: (r[0], r[1][0][0]))
    return tuple(rg for _, rg in ordered)


def pack_key_items_into_rows(
    item_widths: Sequence[int], max_width: int, gap_px: int = 12,
    groups: Sequence[tuple[int, ...]] | None = None, group_gap_px: int | None = None,
) -> tuple[tuple[int, ...], ...]:
    if not item_widths:
        return ()
    grows = pack_key_groups_into_rows(
        item_widths, groups if groups is not None else tuple((i,) for i in range(len(item_widths))),
        max_width, gap_px, gap_px if group_gap_px is None else group_gap_px,
    )
    return tuple(tuple(idx for g in r for idx in g) for r in grows)


def _draw_key_icon(ic: tk.Canvas, kind: str) -> None:
    blue, red, green = cfg.LINE_BRAND_COLORS["blue"][0], cfg.LINE_BRAND_COLORS["red"][0], cfg.LINE_BRAND_COLORS["g"][0]
    if kind == "station":
        ic.create_line(1, 8, 21, 8, fill=blue, width=3)
        ic.create_oval(7, 4, 15, 12, fill=cfg.COLOR_MAP_BG, outline=blue, width=1.6)
    elif kind == "transfer":
        ic.create_line(5, 8, 17, 8, fill=cfg.COLOR_TEXT_PRIMARY, width=9, capstyle=tk.ROUND)
        ic.create_line(5, 8, 17, 8, fill=cfg.COLOR_MAP_BG, width=6, capstyle=tk.ROUND)
    elif kind == "train":
        ic.create_oval(4, 2, 16, 14, fill=red, outline=cfg.COLOR_MAP_BG, width=1.5)
        ic.create_polygon(21, 8, 15, 4, 15, 12, fill=cfg.COLOR_FRESH, outline=cfg.COLOR_MAP_BG, width=0.8)
    elif kind == "counter":
        ic.create_oval(4, 1, 18, 15, fill=green, outline=cfg.COLOR_MAP_BG, width=1.2)
        ic.create_text(11, 8, text="12", fill=cfg.COLOR_MAP_BG, font=(cfg.UI_FONT_FAMILY, 6, "bold"))
    elif kind == "delayed":
        ic.create_oval(3, 1, 17, 15, fill="", outline=cfg.COLOR_DELAYED, width=2)
        ic.create_oval(6, 4, 14, 12, fill=cfg.COLOR_TEXT_MUTED, outline=cfg.COLOR_MAP_BG, width=1)
    elif kind == "holding":
        ic.create_oval(3, 1, 17, 15, fill="", outline=cfg.COLOR_HOLDING, width=2, dash=(3, 2))
        ic.create_oval(6, 4, 14, 12, fill=cfg.COLOR_TEXT_MUTED, outline=cfg.COLOR_MAP_BG, width=1)
    elif kind in ("nearest", "next"):
        ic.create_oval(4, 1, 18, 15, fill="", outline=cfg.COLOR_NEAREST_STATION_RING if kind == "nearest" else cfg.COLOR_NEXT_STATION_RING, width=2, dash=(3, 2))
    elif kind == "bunching":
        for col, w in ((cfg.COLOR_TEXT_PRIMARY, 11), (cfg.COLOR_BUNCHING, 9), (cfg.COLOR_MAP_BG, 5), (red, 2.5)):
            ic.create_line(1, 10, 21, 10, fill=col, width=w, capstyle=tk.ROUND)
        ic.create_line(11, 1, 11, 7, fill=cfg.COLOR_TEXT_PRIMARY, width=2, arrow=tk.LAST, arrowshape=(4, 5, 2.5))


class ResponsiveMapKeyBar(tk.Frame):
    _ITEM_GAP_PX, _GROUP_SEP_PAD_PX, _GROUP_GAP_PX = 10, 8, 17
    _SIDE_HEADER_MIN_WIDTH_PX, _BAR_PAD_X_PX, _BAR_PAD_Y_PX = 620, 8, 5

    def __init__(self, parent: tk.Frame) -> None:
        super().__init__(parent, bg=cfg.COLOR_UI_BG, highlightbackground=cfg.COLOR_BORDER, highlightthickness=1,
                         padx=self._BAR_PAD_X_PX, pady=self._BAR_PAD_Y_PX)
        self._title_lbl = tk.Label(self, text="MAP KEY", bg=cfg.COLOR_UI_BG, fg=cfg.COLOR_TEXT_SECONDARY, font=(cfg.UI_FONT_FAMILY, 8, "bold"))
        self._rows_host = tk.Frame(self, bg=cfg.COLOR_UI_BG)
        self._row_frames: list[tk.Frame] = []
        self._sep_widgets: list[tk.Frame] = []
        self._item_widgets: list[tk.Frame] = []
        self._item_labels: list[tk.Label] = []
        self._item_widths: list[int] = []
        self._title_width = 64
        self._layout_sig = None
        self.current_grouped_rows: tuple[tuple[tuple[int, ...], ...], ...] = ()
        self.current_rows: tuple[tuple[int, ...], ...] = ()
        self.header_on_top = False
        for kind, text in MAP_KEY_ITEMS:
            cell = tk.Frame(self._rows_host, bg=cfg.COLOR_UI_BG)
            ic = tk.Canvas(cell, bg=cfg.COLOR_UI_BG, width=22, height=16, highlightthickness=0)
            ic.pack(side=tk.LEFT, padx=(0, 4))
            _draw_key_icon(ic, kind)
            lbl = tk.Label(cell, text=text, bg=cfg.COLOR_UI_BG, fg=cfg.COLOR_TEXT_SECONDARY, font=(cfg.UI_FONT_FAMILY, 8))
            lbl.pack(side=tk.LEFT)
            self._item_widgets.append(cell)
            self._item_labels.append(lbl)
        self.bind("<Configure>", lambda e: self.reflow_for_width(int(getattr(e, "width", 0))) if int(getattr(e, "width", 0)) >= 120 else None, add="+")
        self.reflow_for_width(720)

    def _measure_widths(self) -> None:
        if not self._item_widths:
            self._title_width = max(56, int(self._title_lbl.winfo_reqwidth()) + 14)
            self._item_widths = [max(48, 28 + int(lbl.winfo_reqwidth())) for lbl in self._item_labels]

    @property
    def item_widths(self) -> tuple[int, ...]:
        self._measure_widths()
        return tuple(self._item_widths)

    def reflow_for_width(self, available_bar_width: int) -> None:
        self._measure_widths()
        inner_w = max(140, int(available_bar_width) - (self._BAR_PAD_X_PX * 2 + 6))
        top = inner_w < self._SIDE_HEADER_MIN_WIDTH_PX
        grows = pack_key_groups_into_rows(
            self._item_widths, MAP_KEY_GROUPS, inner_w if top else max(140, inner_w - self._title_width),
            self._ITEM_GAP_PX, self._GROUP_GAP_PX,
        )
        sig = (top, grows)
        if sig == self._layout_sig:
            return
        self._layout_sig, self.header_on_top, self.current_grouped_rows = sig, top, grows
        self.current_rows = tuple(tuple(i for g in r for i in g) for r in grows)
        self._title_lbl.pack_forget()
        self._rows_host.pack_forget()
        if top:
            self._title_lbl.pack(side=tk.TOP, anchor=tk.W, padx=(2, 0), pady=(0, 2))
            self._rows_host.pack(side=tk.TOP, fill=tk.X, expand=True)
        else:
            self._title_lbl.pack(side=tk.LEFT, anchor=tk.N, padx=(2, 10), pady=(2, 0))
            self._rows_host.pack(side=tk.LEFT, fill=tk.X, expand=True)
        for w in (*self._item_widgets, *self._sep_widgets, *self._row_frames):
            w.pack_forget()
        while len(self._row_frames) < len(grows):
            self._row_frames.append(tk.Frame(self._rows_host, bg=cfg.COLOR_UI_BG))
        sep_i = 0
        for ri, rg in enumerate(grows):
            rf = self._row_frames[ri]
            rf.pack(side=tk.TOP, fill=tk.X, anchor=tk.W, pady=1)
            for gp, g in enumerate(rg):
                if gp > 0:
                    if sep_i >= len(self._sep_widgets):
                        self._sep_widgets.append(tk.Frame(self._rows_host, bg=cfg.COLOR_SASH, width=1, height=13))
                    sep = self._sep_widgets[sep_i]
                    sep_i += 1
                    sep.pack(in_=rf, side=tk.LEFT, padx=(self._GROUP_SEP_PAD_PX, self._GROUP_SEP_PAD_PX), pady=1)
                    sep.lift(rf)
                for ip, idx in enumerate(g):
                    cell = self._item_widgets[idx]
                    cell.pack(in_=rf, side=tk.LEFT, anchor=tk.W, padx=(0, self._ITEM_GAP_PX if ip < len(g) - 1 else 0))
                    cell.lift(rf)


def build_map_key_bar(parent: tk.Frame) -> ResponsiveMapKeyBar:
    bar = ResponsiveMapKeyBar(parent)
    bar.pack(side=tk.BOTTOM, fill=tk.X)
    return bar


def build_sidebar_key_table(parent: tk.Frame) -> tk.LabelFrame:
    kf = tk.LabelFrame(parent, text=" Active Trains Key ", bg=cfg.COLOR_MAP_BG, fg=cfg.COLOR_TEXT_PRIMARY,
                       font=(cfg.UI_FONT_FAMILY, 8, "bold"), padx=8, pady=5)
    kf.pack(fill=tk.X, padx=10, pady=(0, 10))
    entries = (
        (0, 0, cfg.COLOR_FRESH, "● Fresh", f"Green (moved < {cfg.AGE_AGING_SECONDS}s)"),
        (0, 1, cfg.COLOR_AGING, "● Aging", f"Yellow (moved {cfg.AGE_AGING_SECONDS}–{cfg.AGE_STALE_SECONDS - 1}s)"),
        (1, 0, cfg.COLOR_STALE, "● Stale", f"Red (moved ≥ {cfg.AGE_STALE_SECONDS}s)"),
        (1, 1, cfg.COLOR_TEXT_SUBTLE, "ETA Due", f"≤ {int(round(cfg.DUE_THRESHOLD_SECONDS))}s / approaching"),
        (2, 0, cfg.COLOR_DELAYED, "● Delayed", "Purple (isDly=1)"),
        (2, 1, cfg.COLOR_TEXT_SUBTLE, "Live only", "Scheduled excluded"),
    )
    for r, c, col, badge, desc in entries:
        cell = tk.Frame(kf, bg=cfg.COLOR_MAP_BG)
        cell.grid(row=r, column=c, sticky=tk.W, padx=(2, 12), pady=1)
        tk.Label(cell, text=badge, bg=cfg.COLOR_MAP_BG, fg=col, font=(cfg.UI_FONT_FAMILY, 8, "bold")).pack(side=tk.LEFT, padx=(0, 4))
        tk.Label(cell, text=f"— {desc}", bg=cfg.COLOR_MAP_BG, fg=cfg.COLOR_TEXT_SUBTLE, font=(cfg.UI_FONT_FAMILY, 8)).pack(side=tk.LEFT)
    return kf
