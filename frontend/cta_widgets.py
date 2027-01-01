"""Shared status indicator colors and compact key-bar widget builders."""

from __future__ import annotations

import tkinter as tk

from config import cta_config as cfg

# Backwards-compatible status color re-exports sourced from cta_config.py
COLOR_FRESH = cfg.COLOR_FRESH
COLOR_AGING = cfg.COLOR_AGING
COLOR_STALE = cfg.COLOR_STALE
COLOR_DELAYED = cfg.COLOR_DELAYED
COLOR_HOLDING = cfg.COLOR_HOLDING
COLOR_BUNCHING = cfg.COLOR_BUNCHING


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


def build_map_key_bar(parent: tk.Frame) -> tk.Frame:
    """Create the compact Map Key bar docked below the Chicago map canvas."""
    bar = tk.Frame(
        parent,
        bg=cfg.COLOR_UI_BG,
        highlightbackground=cfg.COLOR_BORDER,
        highlightthickness=1,
        padx=8,
        pady=5,
    )
    bar.pack(side=tk.BOTTOM, fill=tk.X)

    tk.Label(
        bar,
        text="MAP KEY",
        bg=cfg.COLOR_UI_BG,
        fg=cfg.COLOR_TEXT_SECONDARY,
        font=(cfg.UI_FONT_FAMILY, 8, "bold"),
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
        cell = tk.Frame(bar, bg=cfg.COLOR_UI_BG)
        cell.grid(row=row, column=col, sticky=tk.W, padx=(0, 14), pady=1)
        ic = tk.Canvas(cell, bg=cfg.COLOR_UI_BG, width=22, height=16, highlightthickness=0)
        ic.pack(side=tk.LEFT, padx=(0, 4))
        _draw_key_icon(ic, kind)
        tk.Label(
            cell,
            text=text,
            bg=cfg.COLOR_UI_BG,
            fg=cfg.COLOR_TEXT_SECONDARY,
            font=(cfg.UI_FONT_FAMILY, 8),
        ).pack(side=tk.LEFT)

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
        (1, 1, cfg.COLOR_TEXT_SUBTLE, "Due col.", f"≤ {due_sec}s / approaching"),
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
