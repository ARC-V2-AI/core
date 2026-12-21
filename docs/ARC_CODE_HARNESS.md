# ARC Code Harness Architecture (0.11)

ARC Code targets small local models. The harness must supply capabilities at the right
time rather than preload a large tool catalogue or long procedural prompt.

## Bootstrap surface

Every task starts with a compact native-tool surface:

- `list_files`, `read_file`, `search_text`
- `write_file`, `edit_file`
- `request_capability`

Global memory and note injection are disabled for the main coding Agent bootstrap.
A single `project_memory` tool is registered locally but hidden until the harness
exposes the `memory` capability. It supports narrow search and durable project
decision storage in the `arc-code` namespace; no memory records are automatically
retrieved or injected at the beginning of each turn.
Task checkpoints, session history, attachments and runtime context remain managed by
the harness/SessionStore outside the model prompt.

The SDK keeps all registered functions locally. Only the selected surface is sent to
the model, and the same surface constrains tool execution and context preflight.

## Capability phases

The model requests a capability only when the current step needs it:

| Capability | Tools | Harness gate |
|---|---|---|
| `execute` | `run_command`, `start_process`, process status/output/stop | Disabled in Plan mode |
| `inspect` | `browser_inspect` (screenshot + diagnostics) | Host Playwright + Chromium preflight |
| `git` | `git_status`, `git_diff` | Workspace repository checks |
| `ask_user` | `ask_user` | Typed question renderer |
| `delegate` | `delegate_to_subagent` | Subagent runtime available |
| `research` | `web_search` | Network sharing enabled |
| `memory` | `project_memory` | On-demand search/remember in the `arc-code` namespace |

Capability activation takes effect on the next model iteration in the same Agent run.
Core resets to the minimal surface at the end of each user task. Programmatic tool
strategy does not yet support in-turn capability activation; it returns a clear
availability error rather than advertising tools which cannot become executable.

## Browser verification

Both browser tools use the same host-side Playwright inspection path. The harness
checks host Playwright and a Chromium executable before exposing the capability.
When available, system Chromium is preferred; otherwise Playwright's managed Chromium
is used. The sandbox is not asked to install Playwright or a browser.

Host browser inspection is not activated while the Network toggle is off, because the
host-side browser cannot reach a dev server inside the isolated sandbox network. Enable
the toggle before starting a sandbox-local preview.

The optional Core dependency extra is:

```bash
uv tool upgrade --with playwright arc-v2-core
~/.local/share/uv/tools/arc-v2-core/bin/python -m playwright install chromium
```

The Network toggle controls whether the browser can access sandbox-hosted local
development servers. Browser inspection returns screenshot path, page title, HTTP
status, visible text, layout dimensions, console errors, page errors and failed
requests. The screenshot tool delegates to this same inspector.

## User interaction

The single `ask_user` tool accepts a bounded declarative schema with at most six
fields and eight options per selection field. Supported field types:

- `single_select`, `segmented`, `multi_select`
- `text`, `textarea`, `number`
- `confirm`

ARC validates IDs, types, option values and required answers before returning
structured values to the Agent. The model cannot provide HTML, JavaScript or arbitrary
widget code.

## Context and session resume

The Context Inspector displays only data returned by Runtime: prompt/context tokens,
output reservation, safety margin, remaining budget and fit. It displays a per-component
breakdown only when the Runtime actually supplies it.

The task HUD is derived from Agent task checkpoints and runtime events. It does not
ask the model to generate periodic progress messages or tool-count summaries.

On session resume, the full transcript remains in SessionStore. Core compacts the
active task checkpoint plus the two most recent turns and creates a fresh Runtime
context. A missing old Runtime context is not treated as loss of the saved session.

## Runtime service startup

The Service Runner retries up to three times during the initial Hello/HelloAck
exchange when the broker socket resets, closes before acknowledgement, or is still
starting. An explicit negative HelloAck is treated as a configuration/protocol error
and is not retried. RPC and event messages are not blindly replayed after an established
connection drops because their processing outcome may be unknown.

Pulse additionally retries up to two times only if a service process exits before
reporting ready. A process which is still alive but slow to initialize is not killed
or restarted by this retry path. The warning records service name, PID, attempt and
startup failure. These bounded startup recoveries do not replace fixing a persistent
protocol or broker problem.

## Small-model guardrails

- Tool definitions are refreshed before each model iteration after a capability change.
- Browser-related failed operations share a capability-family no-progress guard.
- A successful tool call resets that guard.
- Large file edits should be split into bounded focused operations.
- Tool outputs and history are archived/compacted outside the prompt where possible.
