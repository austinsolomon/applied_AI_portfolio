# Graph 1: Lead sourcing

Every lead request goes through this graph. The GTM agent has one handoff tool, `leadgen`
(`gtm_agent/gtm_tools.py`): it fills in the request, starts the graph, and is done. The graph
decides which steps run and posts the results in the Slack thread itself.

```
Slack: "@gtm-agent find dentists
        in Las Vegas, NV"
     │
     ▼
agent ── leadgen(keyword, location,
     │           sources?, count?)
     │   → "Started a leadgen run…"
     ▼
graph.py (background)
 route ─┬─▶ apify_configure
        │        ▼
        │   apify_run (Google Maps)
        │        │
        ├─▶ exa_configure
        │        ▼
        │   exa_run (web search)
        │        │
        └────────┴─▶ dedupe
                       ▼
                    deliver
                       ▼
     one Slack table, tagged by source
```

Both sources run side by side by default (10 each). `dedupe` merges leads with the same
email or the same phone into one row tagged `apify+exa`.

| File | Step |
|---|---|
| `graph.py` | The graph: state, nodes, routing |
| `schema.py` | `Lead`, the one shape every source maps into |
| `apify_config.py` | Google Maps step 1: Apify settings and caps |
| `apify_run.py` | Google Maps steps 2-3: run, poll, abort if needed, read places |
| `exa_source.py` | Exa: query and settings, one search, email and phone from page text |
| `dedupe.py` | One row per business: same email or same phone |
| `deliver.py` | The Slack message: summary line plus a table tagged by source |

Next: approval, qualification and Salesforce, rebuilt from the shipped
[leadgen pipeline](../../past_builds/leadgen_pipeline_agents/).
