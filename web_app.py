"""Root launcher for the zero-dependency Web UI (Hybrid Option 3+5) of the CTA Active Train Map.

Usage:
    python web_app.py --simulate   # Simulation mode (no API key needed)
    python web_app.py              # Live CTA API mode (uses gitignored credentials.py)
"""
from __future__ import annotations

from web.server import main

if __name__ == "__main__":
    main()
