"""Root CLI entrypoint for the Chicago CTA 'L' Active Train Map desktop app.

Usage:
    python cta_map_app.py              # Live mode (uses local gitignored credentials.py)
    python cta_map_app.py --simulate   # Simulation mode (no API key needed)
"""

from __future__ import annotations

from frontend.cta_map_app import CTAMapApp, main

__all__ = ["CTAMapApp", "main"]


if __name__ == "__main__":
    main()
