"""Pytest configuration for the shared logging package tests.

Puts ``backend/_shared`` on ``sys.path`` so ``miniature_logging`` can be
imported without installing it.
"""

import sys
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))
