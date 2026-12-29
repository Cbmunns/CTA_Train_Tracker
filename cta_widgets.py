"""Shared status indicator colors and compact key-bar widget builders."""

from __future__ import annotations

import tkinter as tk

from cta_config import (
    AGE_AGING_SECONDS,
    AGE_STALE_SECONDS,
    COLOR_AGING,
    COLOR_BORDER,
    COLOR_BUNCHING,
    COLOR_DELAYED,
    COLOR_FRESH,
    COLOR_HOLDING,
    COLOR_MAP_BG,
    COLOR_NEAREST_STATION_RING,
    COLOR_NEXT_STATION_RING,
    COLOR_STALE,
    COLOR_TEXT_MUTED,
    COLOR_TEXT_PRIMARY,
    COLOR_TEXT_SECONDARY,
    COLOR_TEXT_SUBTLE,
    COLOR_UI_BG,
    DUE_THRESHOLD_SECONDS,
    LINE_BRAND_COLORS,
    UI_FONT_FAMILY,
)


def _draw_key_icon(ic: tk.Canvas, kind: str) -> None:
    """Render one compact legend glyph onto a 22x16 canvas."""
    blue_col = LINE_BRAND_COLORS["blue"][0]
    red_col = LINE_BRAND_COLORS["red"][0]
    green_col = LINE_BRAND_COLORS["g"][0]
    if kind == "station":
        ic.create_line(1, 8, 21, 8, fill=blue_col, width=3)
        ic.create_oval(7, 4, 15, 12, fill=COLOR_MAP_BG, outline=blue_col, width=1.6)
    elif kind == "transfer":
        ic.create_line(5, 8, 17, 8, fill=COLOR_TEXT_PRIMARY, width=9, capstyle=tk.ROUND)
        ic.create_line(5, 8, 17, 8, fill=COLOR_MAP_BG, width=6, capstyle=tk.ROUND)
    elif kind == "train":
        ic.create_oval(4, 2, 16, 14, fill=red_col, outline=COLOR_MAP_BG, width=1.5)
        ic.create_polygon(21, 8, 15, 4, 15, 12, fill=COLOR_FRESH, outline=COLOR_MAP_BG, width=0.8)
    elif kind == "counter":
        ic.create_oval(4, 1, 18, 15, fill=green_col, outline=COLOR_MAP_BG, width=1.2)
        ic.create_text(11, 8, text="12", fill=COLOR_MAP_BG, font=(UI_FONT_FAMILY, 6, "bold"))
    elif kind == "delayed":
        ic.create_oval(3, 1, 17, 15, fill="", outline=COLOR_DELAYED, width=2)
        ic.create_oval(6, 4, 14, 12, fill=COLOR_TEXT_MUTED, outline=COLOR_MAP_BG, width=1)
    elif kind == "holding":
        ic.create_oval(3, 1, 17, 15, fill="", outline=COLOR_HOLDING, width=2, dash=(3, 2))
        ic.create_oval(6, 4, 14, 12, fill=COLOR_TEXT_MUTED, outline=COLOR_MAP_BG, width=1)
    elif kind == "nearest":
        ic.create_oval(4, 1, 18, 15, fill="", outline=COLOR_NEAREST_STATION_RING, width=2, dash=(3, 2))
    elif kind == "next":
        ic.create_oval(4, 1, 18, 15, fill="", outline=COLOR_NEXT_STATION_RING, width=2, dash=(3, 2))
    elif kind == "bunching":
        ic.create_line(1, 10, 21, 10, fill=COLOR_TEXT_PRIMARY, width=11, capstyle=tk.ROUND)
        ic.create_line(1, 10, 21, 10, fill=COLOR_BUNCHING, width=9, capstyle=tk.ROUND)
        ic.create_line(1, 10, 21, 10, fill=COLOR_MAP_BG, width=5, capstyle=tk.ROUND)
        ic.create_line(1, 10, 21, 10, fill=red_col, width=2.5, capstyle=tk.ROUND)
        ic.create_line(11, 1, 11, 7, fill=COLOR_TEXT_PRIMARY, width=2, arrow=tk.LAST, arrowshape=(4, 5, 2.5))


def build_map_key_bar(parent: tk.Frame) -> tk.Frame:
    """Create the compact Map Key bar docked below the Chicago map canvas."""
    bar = tk.Frame(
        parent,
        bg=COLOR_UI_BG,
        highlightbackground=COLOR_BORDER,
        highlightthickness=1,
        padx=8,
        pady=5,
    )
    bar.pack(side=tk.BOTTOM, fill=tk.X)

    tk.Label(
        bar,
        text="MAP KEY",
        bg=COLOR_UI_BG,
        fg=COLOR_TEXT_SECONDARY,
        font=(UI_FONT_FAMILY, 8, "bold"),
    ).grid(row=0, column=0, rowspan=2, sticky=tk.NS, padx=(2, 10))

    items = (
        (0, 1, "station", "Single-line station"),
        (0, 2, "transfer", "Transfer station (multi-line)"),
        (0, 3, "train", "Train + G/Y/R moved arrow"),
        (0, 4, "counter", "Last-moved age (s) in dot (zoomed)"),
        (1, 1, "delayed", "Purple ring = Delayed"),
        (1, 2, "holding", "Amber ring = Holding (Smooth)"),
        (1, 3, "nearest", "Blue dashed = Nearest station"),
        (1, 4, "next", "Green dashed = Next station"),
        (0, 5, "bunching", "Neon yellow = Bunching (2+)"),
    )
    for row, col, kind, text in items:
        cell = tk.Frame(bar, bg=COLOR_UI_BG)
        cell.grid(row=row, column=col, sticky=tk.W, padx=(0, 14), pady=1)
        ic = tk.Canvas(cell, bg=COLOR_UI_BG, width=22, height=16, highlightthickness=0)
        ic.pack(side=tk.LEFT, padx=(0, 4))
        _draw_key_icon(ic, kind)
        tk.Label(
            cell,
            text=text,
            bg=COLOR_UI_BG,
            fg=COLOR_TEXT_SECONDARY,
            font=(UI_FONT_FAMILY, 8),
        ).pack(side=tk.LEFT)

    return bar


def build_sidebar_key_table(parent: tk.Frame) -> tk.LabelFrame:
    """Create the compact Active Trains Key table inside the right sidebar."""
    key_frame = tk.LabelFrame(
        parent,
        text=" Active Trains Key ",
        bg=COLOR_MAP_BG,
        fg=COLOR_TEXT_PRIMARY,
        font=(UI_FONT_FAMILY, 8, "bold"),
        padx=8,
        pady=5,
    )
    key_frame.pack(fill=tk.X, padx=10, pady=(0, 10))

    due_sec = int(round(DUE_THRESHOLD_SECONDS))
    entries = (
        (0, 0, COLOR_FRESH, "● Fresh", f"Green (moved < {AGE_AGING_SECONDS}s)"),
        (0, 1, COLOR_AGING, "● Aging", f"Yellow (moved {AGE_AGING_SECONDS}–{AGE_STALE_SECONDS - 1}s)"),
        (1, 0, COLOR_STALE, "● Stale", f"Red (moved ≥ {AGE_STALE_SECONDS}s)"),
        (1, 1, COLOR_TEXT_SUBTLE, "Due col.", f"≤ {due_sec}s / approaching"),
        (2, 0, COLOR_DELAYED, "● Delayed", "Purple (isDly=1)"),
        (2, 1, COLOR_TEXT_SUBTLE, "Live only", "Scheduled excluded"),
    )
    for row, col, color, badge, desc in entries:
        cell = tk.Frame(key_frame, bg=COLOR_MAP_BG)
        cell.grid(row=row, column=col, sticky=tk.W, padx=(2, 12), pady=1)
        tk.Label(
            cell,
            text=badge,
            bg=COLOR_MAP_BG,
            fg=color,
            font=(UI_FONT_FAMILY, 8, "bold"),
        ).pack(side=tk.LEFT, padx=(0, 4))
        tk.Label(
            cell,
            text=f"— {desc}",
            bg=COLOR_MAP_BG,
            fg=COLOR_TEXT_SUBTLE,
            font=(UI_FONT_FAMILY, 8),
        ).pack(side=tk.LEFT)

    return key_frame
