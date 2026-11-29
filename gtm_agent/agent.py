"""The agent's setup: sandbox, tools, system prompt and Claude Agent SDK options.

slack_events.py imports `options` from here and runs one agent per Slack message. Everything is
built once, when the server starts:

  sandbox.py        the Sandbox interface and lifecycle hooks
  sandbox_local.py  the local backend (a real folder)
  sandbox_memory.py the throwaway backend (a temp copy, deleted on stop)
  tools.py          the coding tools (read, grep, bash, subagents, ...)
  gtm_tools.py      the GTM tools (searchGoogleMaps, ...)
  registry.py       assembles the tool set
  approval.py       which bash commands may run
  system.py         the system prompt builder

Settings come from environment variables (set in the Dockerfile and deploy.sh):
  AGENT_FOLDER  the folder the agent works in (default: the current folder, /app in the container)
  SANDBOX       local (default) or temp-copy (a throwaway copy; Cloud Run uses this)
  MODEL         the agent's model (default claude-sonnet-5-5)
"""

import asyncio
import os
from pathlib import Path

from claude_agent_sdk import ClaudeAgentOptions, create_sdk_mcp_server

from approval import approval_from_env
from sandbox import Sandbox, SandboxLifecycle
from sandbox_local import create_local_sandbox
from sandbox_memory import create_temp_copy_sandbox
from system import PromptContext, build_system_prompt
from registry import create_registry, register_builtins
from skills import discover_skills
from verification import discover_gates

SANDBOX_TYPE = os.environ.get("SANDBOX", "local")

# The project folder the agent works in.
cwd = Path(os.environ.get("AGENT_FOLDER", os.getcwd())).resolve()

# Setup and teardown around the sandbox. Empty for now, so nothing extra
# runs; the hook points are in place for the cloud work in Module 7.
lifecycle = SandboxLifecycle()


async def start_sandbox(directory: Path) -> Sandbox:
    """Create the sandbox picked by SANDBOX, then run the after_start hook.

    The SANDBOX env var chooses the backend:
      local      (default) your real folder and real commands
      temp-copy  a throwaway copy of the project; your folder is never changed
    Every tool goes through the sandbox, so this is the only place that
    knows which backend is in use.
    """
    if SANDBOX_TYPE == "temp-copy":
        sb: Sandbox = await create_temp_copy_sandbox(directory)
    else:
        sb = create_local_sandbox(directory)
    if lifecycle.after_start:
        await lifecycle.after_start(sb)
    return sb


async def stop_sandbox(sb: Sandbox) -> None:
    """Run the before_stop hook, then shut the sandbox down."""
    if lifecycle.before_stop:
        await lifecycle.before_stop(sb)
    await sb.stop()


# Sandbox creation is async, so asyncio.run() is used once here at startup.
# (This happens on import, when app.py starts, before any event loop is running.)
sandbox: Sandbox = asyncio.run(start_sandbox(cwd))

# The parent agent's model: Sonnet, because the parent plans, routes work to
# subagents, follows the prompt's contracts (Verification) and writes the
# final answer. The subagents run on Haiku (tools.py): their work is narrow
# and instruction-driven, so the cheaper model fits. The MODEL env var
# overrides the parent's model, e.g. MODEL=claude-haiku-4-5.
MODEL = os.environ.get("MODEL", "claude-sonnet-5-5")

# The approval mode for this run, and the tools built on the sandbox.
approval = approval_from_env()
# Skills: project skills (./skills) first, then global ones (~/.harness/skills);
# a project skill overrides a global one with the same name. Only names and
# descriptions go in the prompt (see skills.py).
SKILLS = discover_skills([cwd / "skills", Path.home() / ".harness" / "skills"])

# The tool set comes from the registry (registry.py). Add a project tool with
# registry.register(name, tool), or wrap a built-in with wrap_tool, before the
# tool bundle below is built.
registry = create_registry()
register_builtins(registry, sandbox, SKILLS, approval)
TOOLS = registry.tools()


async def gather_project_facts(sb: Sandbox) -> tuple[str | None, str | None, list[str]]:
    """Ask the sandbox for the git branch, the AGENTS.md contents and the check commands.

    Both go through the sandbox rather than the local disk, because with a
    cloud backend the project wouldn't be on this machine at all.
      branch   `git rev-parse --abbrev-ref HEAD`; None if it's not a git repo
      context  the text of AGENTS.md (the project's instructions for agents:
               test commands, layout, style, past mistakes); None if absent
      gates    the project's verification commands (see verification.py)
    """
    branch = await sb.exec("git rev-parse --abbrev-ref HEAD")
    git_branch = branch.stdout.strip() if branch.exit_code == 0 else None
    try:
        project_context = await sb.read_file("AGENTS.md")
    except FileNotFoundError:
        project_context = None
    return git_branch, project_context, await discover_gates(sb)


GIT_BRANCH, PROJECT_CONTEXT, VERIFICATION_COMMANDS = asyncio.run(gather_project_facts(sandbox))

# The system prompt, built from runtime facts (see system.py). sandbox_type
# and tool_names are read off the real objects, so they can't drift.
SYSTEM_PROMPT = build_system_prompt(PromptContext(
    working_directory=sandbox.working_directory,
    sandbox_type=sandbox.type,
    tool_names=registry.list(),
    git_branch=GIT_BRANCH,
    project_context=PROJECT_CONTEXT,
    verification_commands=VERIFICATION_COMMANDS,
    skills=[(s.name, s.description) for s in SKILLS],
))

# Bundle the tools so the agent can use them. The SDK calls a bundle
# of custom tools an "MCP server", but this one runs inside this script, with
# no network involved. The agent sees each tool as mcp__teensy__<name>.
teensy = create_sdk_mcp_server(name="teensy", version="0.1.0", tools=TOOLS)


# The agent's settings:
#   model          which Claude model does the thinking
#   system_prompt  standing instructions sent with every request
#   cwd            the folder the agent works in
#   tools=[]       turn off the SDK's built-in tools (its own Bash, Read,
#                  Write, ...) so the agent can only use ours
#   setting_sources=[], strict_mcp_config=True
#                  isolation: the SDK runs the Claude Code CLI underneath,
#                  which would otherwise load your local settings, plugins,
#                  skills and MCP servers (enough to exceed the context limit)
#   mcp_servers    the tool bundle from above
#   allowed_tools  our tools run without the SDK asking permission.
#                  That's safe because the bash tool enforces the approval
#                  policy itself.
#   max_turns      stop after 15 rounds, in case the agent gets stuck in a loop
#
# Context management (Module 5) in this stack: the Claude Code CLI under the
# SDK owns the conversation history, so the harness cannot rewrite messages
# between steps. Instead the CLI:
#   - caches the repeated prefix automatically (5.4)
#   - compacts (summarizes) the history when it nears the context limit, in
#     place of per-step pruning (5.2)
#   - replaces any single tool result over ~25k tokens with an error and
#     saves the full text to a file, on top of our own caps in tools.py (5.3)
options = ClaudeAgentOptions(
    model=MODEL,
    system_prompt=SYSTEM_PROMPT,
    cwd=sandbox.working_directory,
    tools=[],
    setting_sources=[],
    strict_mcp_config=True,
    mcp_servers={"teensy": teensy},
    allowed_tools=[f"mcp__teensy__{t.name}" for t in TOOLS],
    max_turns=15,
)
