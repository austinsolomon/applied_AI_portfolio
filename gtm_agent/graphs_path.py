"""Put gtm_agent_graphs/ on the import path, so `import leadgen` and `import outreach` find the graphs.

The graphs live next to gtm_agent/ in the repo and inside the container at /app/gtm_agent_graphs
(deploy.sh copies them in). Import this module before importing a graph.
"""

import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
for graphs_dir in (HERE / "gtm_agent_graphs", HERE.parent / "gtm_agent_graphs"):
    if graphs_dir.is_dir():
        if str(graphs_dir) not in sys.path:
            sys.path.insert(0, str(graphs_dir))
        break
