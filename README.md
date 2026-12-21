# CopilotX Trace

Local, metadata-only tracing for Claude Code. Runs independently of
[CopilotX](https://github.com/Polly2014/CopilotX). No server, model proxy or
network connection is required by the collector.

## Quick start (PowerShell, Python 3.10+)

Use a virtual environment. Install from this repository, not from PyPI.

```powershell
git clone https://github.com/Polly2014/CopilotX-Trace.git
Set-Location CopilotX-Trace
python -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install .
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
Trace. This version does not sync to the gateway, estimate tokens, name sessions
with AI or archive prompts.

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

`trace.db` and `claude-hooks.json` live under `~/.copilotx-trace` by default.
Use a private directory: SQLite is not encrypted. Events persist until you
delete the database with the hooks stopped. Invalid inputs and payloads over
4 MiB produce a non-blocking hook error without echoing input. Hook support
depends on Claude Code's [command hooks](https://code.claude.com/docs/en/hooks)
with `args` and the client's policy.

## Development

```powershell
python -m pip install -e ".[test]"
python -m pytest -q
```
