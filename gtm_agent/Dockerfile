# The GTM agent as a Cloud Run service: app.py, a FastAPI server whose only entry point is Slack.
#
# deploy.sh builds this from a temporary folder holding gtm_agent/'s files plus
# gtm_agent_graphs/ (the graphs the agent calls), so both end up in /app.
#
# The Claude Agent SDK's Python wheel includes the `claude` program it runs as a subprocess, so
# nothing else needs installing. git is added because the harness asks the sandbox for the
# current branch when it builds its prompt.
FROM python:3.12-slim

RUN apt-get update \
    && apt-get install -y --no-install-recommends git ca-certificates \
    && rm -rf /var/lib/apt/lists/*

# Run as a normal user, not root. The `claude` program writes its settings under $HOME.
RUN useradd --create-home --uid 10001 agent
WORKDIR /app

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY --chown=agent:agent . .
USER agent

# HOST: listen on all interfaces so Cloud Run can reach the server.
# SANDBOX=temp-copy: the agent works on a throwaway copy of /app and never changes the image.
# PORT is set by Cloud Run (8080 by default).
# MCP_TOOL_TIMEOUT: allow a tool call up to 10 minutes; an Apify run takes a minute or more.
ENV HOST=0.0.0.0 \
    PORT=8080 \
    SANDBOX=temp-copy \
    PYTHONUNBUFFERED=1 \
    MCP_TOOL_TIMEOUT=600000

# AGENT_FOLDER: the folder the agent works on (its own code), copied by SANDBOX=temp-copy.
ENV AGENT_FOLDER=/app

CMD ["python", "app.py"]
