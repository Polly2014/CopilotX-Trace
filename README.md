# CopilotX Trace

Local, metadata-only tracing for Claude Code. Runs independently of
[CopilotX](https://github.com/Polly2014/CopilotX). No server, model proxy or
network connection is required by default. Optional HTTPS sync sends a
restricted event summary to a self-hosted CopilotX instance.

## Quick start (PowerShell, Python 3.10+)

Use a virtual environment. The hook uses its isolated Python interpreter,
so a user-site-only installation is not sufficient.

```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install --upgrade copilotx-trace
```

### Project mode (0.3.1)

Run from the **project root** in a trusted workspace, not your home directory.
Keep the virtual environment available after setup. An interpreter installed
outside the project also works.

```powershell
copilotx-trace init --project
copilotx-trace doctor
claude
```

`init --project` registers five command hooks and sets
`CLAUDE_CODE_GATEWAY_HINT_HEADERS=1` in `.claude/settings.local.json` in
the current directory only. This also lets supported Claude Code versions send
correlation headers with normal model calls. No Trace uploads by default.
Check that this machine-specific file is ignored by Git. Do not load the
standalone settings file at the same time. Restart Claude Code after changes.

```powershell
copilotx-trace status --project
copilotx-trace sessions --project
$latest = copilotx-trace sessions --project --json | ConvertFrom-Json
copilotx-trace events --project $latest[0].session
copilotx-trace disable --project
copilotx-trace init --project
copilotx-trace uninstall --project
```

Project mode uses a separate directory per resolved working directory under
`COPILOTX_TRACE_HOME/projects` (default `~/.copilotx-trace/projects`).
Keep this location private and outside the repository: backups of existing
settings are byte-for-byte copies and may contain secrets. Keep the same home
and project path for management commands. `disable` removes managed hooks
and restores the previous hint value unless subsequently edited. `uninstall`
also removes installation state; both keep events, backups and unrelated edits.
Manually edited Trace hooks and conflicting settings are not overwritten.
`doctor` checks the installation locally, not whether Claude trusts the
project, runs the hooks, or can reach a remote server.

Optional sync requires explicit `--sync-origin` and `--user` on `init --project`.
Disable first to change modes. Re-running `init --project` without sync
options after disabling starts in local mode.

### Standalone mode

```powershell
$settings = copilotx-trace init
copilotx-trace status
claude --settings "$settings"
```

`init` prints the full path of a standalone Claude Code settings file.
Only pass it to sessions you want to observe. Launch Claude normally to stop
using it. No user profile or existing Claude configuration is edited. The
generated file references the current interpreter; regenerate it if you move
the environment. `init` refuses to overwrite different settings. Use a new
`COPILOTX_TRACE_HOME` to create a separate collection.

```powershell
copilotx-trace sessions
$recent = copilotx-trace sessions --json | ConvertFrom-Json
copilotx-trace events $recent[0].session --limit 50
```

With the current CopilotX gateway sources installed in **the same environment**,
`copilotx trace` exposes the same commands. The gateway does not depend on
Trace. This version does not estimate tokens, name sessions with AI or archive prompts.

## Local role attribution (0.4 development preview, not on PyPI)

Install the development checkout in a separate environment. In a **test**
project, configure literal permitted roles. Disable a previous managed
configuration first. Do not combine this mode with HTTPS sync.

```powershell
copilotx-trace init --project --name Demo --roles reader,reviewer --local-owner admin
copilotx-trace doctor
claude
copilotx-trace agents --project
copilotx-trace agents --project --json
```

Quote the comma-separated role list if needed by your shell. An extra
`PostToolUse` hook matches only `Agent`. When the input name is exactly
`<allowed-role>-<digits>` it joins the returned `agentId` to start and stop
events, independently of arrival order. Only the role and a keyed, project-local
task digest are stored, not the name or number. The random key lives in the
private SQLite database; treat that file as sensitive. Task aliases are stable
within that database, not across devices. Missing or conflicting IDs are not
inferred from event order. No duration is assigned to incomplete pairs.
A missing stop may also mean an agent is still active.

`--local-owner` is optional. It computes additional user-scoped digests for
matching a **co-located** development gateway. It is not an authentication
credential and does not send events. Without it, CLI diagnostics still work.
Project aliases and allowed roles are visible in local configuration.

## Optional gateway sync

Install `python -m pip install "copilotx-trace[server]"` in the gateway's Python environment,
enable normal CopilotX authentication, set `COPILOTX_TRACE_ENABLED=1` and restart
the updated gateway. Leave the flag unset for gateway-only operation.

On the client, use a new private directory and substitute your **existing**
gateway origin and exact dashboard user ID:

```powershell
$env:COPILOTX_TRACE_HOME = Join-Path $HOME ".copilotx-trace\gateway"
$settings = copilotx-trace init --sync-origin https://gateway.example.org --user example
claude --settings "$settings"
```

The hook requires `ANTHROPIC_AUTH_TOKEN` and an `ANTHROPIC_BASE_URL` on the
same HTTPS origin. The gateway token is only sent as an authorization header,
never written into the generated file. Redirects are not followed. Existing
local-only settings stay local. The value of `--user` selects a digest namespace;
only the authenticated server identity determines access.

Sync is best effort after the local write, with no background replay. A failed
upload reports a non-blocking hook error. The receiver stores event kind,
timestamp, user-scoped ID digests and allowlisted agent types (`custom` for
unrecognized names) in a separate `trace.db` under the gateway data directory.
No prompt content, custom labels, paths, transcripts or titles are sent by
Trace. Normal inference requests are independent. Only sessions with a
matching gateway request appear on the dashboard. Clearing all metrics in
the integrated dashboard clears server lifecycle events too, not local copies.

### What's in 0.3.0

With a compatible CopilotX console, the session owner can set or clear a
manual title (up to 80 characters). Treat titles as visible to dashboard
administrators. Titles are entered in the console and stored in the collector
database; the client does not extract them from prompts, paths or transcripts.
Without a title the console uses model and agent metadata. No AI naming call
is made. The integrated console also compares agent usage and overlays
recorded lifecycle intervals on model request bars. These visualizations need
the gateway; the standalone package provides hooks and local CLI queries.

## Data boundary

Claude Code command hooks receive JSON on stdin. `SessionStart`,
`UserPromptSubmit`, `SubagentStart`, `SubagentStop` and `SessionEnd` are
normalized into local lifecycle events. The database stores receipt time
(UTC), framework, event kind, deterministic truncated SHA-256 IDs and the
reported agent type when it is a simple label. Agent types can include custom
names. Session digests are local identifiers, not gateway session IDs.
No prompt text, response text, filesystem paths, tool arguments, credentials
or transcripts are saved as event data. The collector does not read transcript
files. `submissions` counts `UserPromptSubmit` events, not necessarily human
messages: Claude Code can submit follow-up notifications. Counts represent
received events, not guaranteed task completion.

Local `trace.db` and `claude-hooks.json` live under `~/.copilotx-trace` by default.
Use a private directory: SQLite is not encrypted. Events persist until you
delete the database with the hooks stopped. Invalid inputs and payloads over
4 MiB produce a non-blocking hook error without echoing input. Hook support
depends on Claude Code's [command hooks](https://code.claude.com/docs/en/hooks)
with `args` and the client's policy.

## Development

```powershell
git clone https://github.com/Polly2014/CopilotX-Trace.git
Set-Location CopilotX-Trace
python -m pip install -e ".[test]"
python -m pytest -q
```
