"""Puts gtm_agent_graphs/ on the import path, so tests import the graph as the `leadgen` package."""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
