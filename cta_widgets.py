"""Shared status indicator colors and compact key-bar widget builders."""

from __future__ import annotations

import tkinter as tk

# Consistent status indicator colors across map rings, sidebar rows, and keys.
COLOR_FRESH = "#15803D"    # Green  (< 45s)
COLOR_AGING = "#CA8A04"    # Yellow (45-89s)
COLOR_STALE = "#DC2626"    # Red    (>= 90s)
COLOR_DELAYED = "#7E22CE"      # Purple (isDly=1)
COLOR_HOLDING = "#D97706"      # Amber  (Smooth Mode: awaiting live confirmation)
COLOR_BUNCHING = "#EFFF00"     # Neon yellow (Bunching: 2+ same-dir trains on edge)


def _draw_key_icon(ic: tk.Canvas, kind: str) -> None:
    """Render one compact legend glyph onto a 22x16 canvas."""
    if kind == "station":
        ic.create_line(1, 8, 21, 8, fill="#00A1DE", width=3)
        ic.create_oval(7, 4, 15, 12, fill="#FFFFFF", outline="#00A1DE", width=1.6)
    elif kind == "transfer":
        ic.create_line(5, 8, 17, 8, fill="#0F172A", width=9, capstyle=tk.ROUND)
        ic.create_line(5, 8, 17, 8, fill="#FFFFFF", width=6, capstyle=tk.ROUND)
    elif kind == "train":
        ic.create_oval(4, 2, 16, 14, fill="#C60C30", outline="#FFFFFF", width=1.5)
        ic.create_polygon(21, 8, 15, 4, 15, 12, fill=COLOR_FRESH, outline="#FFFFFF", width=0.8)
    elif kind == "counter":
        ic.create_oval(4, 1, 18, 15, fill="#009B3A", outline="#FFFFFF", width=1.2)
        ic.create_text(11, 8, text="12", fill="#FFFFFF", font=("Segoe UI", 6, "bold"))
    elif kind == "delayed":
        ic.create_oval(3, 1, 17, 15, fill="", outline=COLOR_DELAYED, width=2)
        ic.create_oval(6, 4, 14, 12, fill="#64748B", outline="#FFFFFF", width=1)
    elif kind == "holding":
        ic.create_oval(3, 1, 17, 15, fill="", outline=COLOR_HOLDING, width=2, dash=(3, 2))
        ic.create_oval(6, 4, 14, 12, fill="#64748B", outline="#FFFFFF", width=1)
    elif kind == "nearest":
        ic.create_oval(4, 1, 18, 15, fill="", outline="#0EA5E9", width=2, dash=(3, 2))
    elif kind == "next":
        ic.create_oval(4, 1, 18, 15, fill="", outline="#16A34A", width=2, dash=(3, 2))
    elif kind == "bunching":
        ic.create_line(1, 10, 21, 10, fill="#0F172A", width=11, capstyle=tk.ROUND)
        ic.create_line(1, 10, 21, 10, fill=COLOR_BUNCHING, width=9, capstyle=tk.ROUND)
        ic.create_line(1, 10, 21, 10, fill="#FFFFFF", width=5, capstyle=tk.ROUND)
        ic.create_line(1, 10, 21, 10, fill="#C60C30", width=2.5, capstyle=tk.ROUND)
        ic.create_line(11, 1, 11, 7, fill="#0F172A", width=2, arrow=tk.LAST, arrowshape=(4, 5, 2.5))


def build_map_key_bar(parent: tk.Frame) -> tk.Frame:
    """Create the compact Map Key bar docked below the Chicago map canvas."""
    bar = tk.Frame(
        parent,
        bg="#F8FAFC",
        highlightbackground="#E2E8F0",
        highlightthickness=1,
        padx=8,
        pady=5,
    )
    bar.pack(side=tk.BOTTOM, fill=tk.X)

    tk.Label(
        bar,
        text="MAP KEY",
        bg="#F8FAFC",
        fg="#334155",
        font=("Segoe UI", 8, "bold"),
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
        cell = tk.Frame(bar, bg="#F8FAFC")
        cell.grid(row=row, column=col, sticky=tk.W, padx=(0, 14), pady=1)
        ic = tk.Canvas(cell, bg="#F8FAFC", width=22, height=16, highlightthickness=0)
        ic.pack(side=tk.LEFT, padx=(0, 4))
        _draw_key_icon(ic, kind)
        tk.Label(
            cell,
            text=text,
            bg="#F8FAFC",
            fg="#334155",
            font=("Segoe UI", 8),
        ).pack(side=tk.LEFT)

    return bar


def build_sidebar_key_table(parent: tk.Frame) -> tk.LabelFrame:
    """Create the compact Active Trains Key table inside the right sidebar."""
    key_frame = tk.LabelFrame(
        parent,
        text=" Active Trains Key ",
        bg="#FFFFFF",
        fg="#0F172A",
        font=("Segoe UI", 8, "bold"),
        padx=8,
        pady=5,
    )
    key_frame.pack(fill=tk.X, padx=10, pady=(0, 10))

    entries = (
        (0, 0, COLOR_FRESH, "● Fresh", "Green (moved < 45s)"),
        (0, 1, COLOR_AGING, "● Aging", "Yellow (moved 45–89s)"),
        (1, 0, COLOR_STALE, "● Stale", "Red (moved ≥ 90s)"),
        (1, 1, "#475569", "Due col.", "≤ 30s / approaching"),
        (2, 0, COLOR_DELAYED, "● Delayed", "Purple (isDly=1)"),
        (2, 1, "#475569", "Live only", "Scheduled excluded"),
    )
    for row, col, color, badge, desc in entries:
        cell = tk.Frame(key_frame, bg="#FFFFFF")
        cell.grid(row=row, column=col, sticky=tk.W, padx=(2, 12), pady=1)
        tk.Label(
            cell,
            text=badge,
            bg="#FFFFFF",
            fg=color,
            font=("Segoe UI", 8, "bold"),
        ).pack(side=tk.LEFT, padx=(0, 4))
        tk.Label(
            cell,
            text=f"— {desc}",
            bg="#FFFFFF",
            fg="#475569",
            font=("Segoe UI", 8),
        ).pack(side=tk.LEFT)

    return key_frame
