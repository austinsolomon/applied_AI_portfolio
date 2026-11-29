# Graph 1: Lead sourcing

Every lead request goes through this graph. The GTM agent has one handoff tool, `leadgen`
(`gtm_agent/gtm_tools.py`): it fills in the request, starts the graph, and is done. The graph
decides which steps run and posts the results in the Slack thread itself.

```
Slack: "@gtm-agent check google maps
        for dentists in Boulder, CO"
     │
     ▼
agent ── leadgen(keyword, location,
     │           sources?, count?)
     │   → "Started a leadgen run…"
     ▼
graph.py (background)
 route ─┬─▶ apify_configure
        │        │
        │        ▼
        │   apify_run  (stops it if it overruns)
        │        │
        └────────┴─▶ deliver
                       │
                       ▼
        leads, tagged by source, in the thread
```

| File | Step |
|---|---|
| `graph.py` | The graph: state, nodes, routing |
| `schema.py` | `Lead`, the one shape every source maps into |
| `apify_config.py` | Step 1: Apify Google Maps settings and caps |
| `apify_run.py` | Steps 2-3: run, poll, abort if needed, read places |
| `deliver.py` | The Slack text: numbered leads tagged by source, cost, problems |

Next: Exa as a second source (`exa_config.py`, `exa_run.py`, new nodes and a merge), then
approval, dedupe and Salesforce, rebuilt from the shipped
[leadgen pipeline](../../past_builds/leadgen_pipeline_agents/).
