# ARC Code Harness Architecture (0.11.3)

ARC Code targets small local models. The harness must supply capabilities at the right
time without forcing the model to remember hidden tool names or preloading every full
tool schema into the prompt.

## Capability discovery and task preflight

Every task starts with a compact native-tool surface plus a model-visible **Capability
Map**. The map describes all capability families, their exact tool names, what they do,
when to select them, and any current prerequisites. Full JSON tool schemas are still
staged on demand to keep context usage bounded.

Before the first model request, Core applies deterministic task-intent matching and
preloads likely capability groups. Examples:

- Website, frontend, HTML/CSS and UI work: `execute` and `inspect`.
- Tests, builds, implementation and debugging: `execute`.
- Current facts, comparisons, specifications and source verification: `research`.
- Repository, branch, diff and commit work: `git`.
- Planning and architecture proposals: `plan_ui` in Plan mode only.

The model can request further groups during the same Agent run. Both deterministic
preflight and `request_capability` use the same gate checks, so the model sees
unavailable prerequisites instead of repeatedly attempting blocked capabilities.

| Capability | Tools | Harness gate |
|---|---|---|
| `execute` | `run_command`, `start_process`, process status/output/stop, `wait_for_process` | Shell enabled; process management is Work-only; disabled in Plan mode |
| `inspect` | `browser_inspect` | Network sharing + host Playwright/Chromium preflight |
| `git` | `git_status`, `git_diff` | Read-only workspace repository inspection |
| `ask_user` | `ask_user` | Bounded typed question renderer |
| `delegate` | `delegate_to_subagent` | Read-only subagent runtime |
| `research` | `web_search` | Network sharing enabled |
| `memory` | `project_memory` | ARC Memory health check |
| `plan_ui` | `show_plan_ui` | Plan mode only |

Global memory and note injection remain disabled for the main coding Agent bootstrap.
A single `project_memory` tool is available only when selected; no memory records are
automatically retrieved or injected. Task checkpoints, session history, attachments
and runtime context remain managed by the harness/SessionStore outside the model prompt.

Programmatic tool strategy does not yet support in-turn capability activation. The map
states this clearly and does not pretend those schemas can become executable.

## Process lifecycle and local preview

Use `run_command` for short, completed commands and `start_process` for long-running
servers. ARC records managed process IDs and deduplicates starts by explicit listener
port or normalized command/working directory. If a port is already accepting
connections on the shared host network, Core reports the conflict instead of starting
another server or blindly changing ports.

After a start, use `wait_for_process` with the preview port. It confirms the process
has remained alive and, when host networking is shared, that the port accepts TCP
connections. A process that exits immediately returns its captured output/error. The
agent should inspect the existing service or process logs before trying another start.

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
uv tool install --with playwright arc-v2-core
# For an existing installation, use uv pip against its exact tool interpreter:
uv pip install --python ~/.local/share/uv/tools/arc-v2-core/bin/python playwright
~/.local/share/uv/tools/arc-v2-core/bin/python -m playwright install chromium
```

The Network toggle controls whether the browser can access sandbox-hosted local
development servers. Browser inspection returns screenshot path, page title, HTTP
status, visible text, layout dimensions, console errors, page errors and failed
requests. The screenshot tool delegates to this same inspector.

## User interaction and Context UI

The single `ask_user` tool accepts a bounded declarative schema with at most six
fields and eight options per selection field. Supported field types:

- `single_select`, `segmented`, `multi_select`
- `text`, `textarea`, `number`
- `confirm`

The common `select` alias is normalized to `single_select`; a field's `name` can
be used as its identifier when `id` is absent. ARC validates IDs, types, option
values and required answers before returning structured values to the Agent.

Plan mode additionally supports `show_plan_ui`, a constrained Context UI protocol for
read-only notes, tables, bar charts, checklists and diagrams. It accepts bounded
declarative data only: no HTML, JavaScript, arbitrary code, or user-interactive
executable components. It is not available in Auto/Autonomous or Build/Ask modes.

Auto/Autonomous mode remains focused on completing the task without presentation
interruptions. Build/Ask may use `ask_user` only when a real user decision blocks
progress. Plan mode can use the richer visual elements to compare options and explain
architecture.

The visible Context Inspector is removed from the normal workspace. Runtime context
metrics remain available to the harness and its diagnostics; the compact context
indicator and summarize action remain in the status area.

## Attachments

The picker uses desktop-native `kdialog`, `zenity` or `yad` when available, then the
XDG Desktop Portal FileChooser through `gdbus`. It does not import PySide, PyQt or
Tkinter, so missing optional Python GUI modules do not break attachment selection.
Pasted absolute paths and local `file://` URIs are accepted.

Desktop drag-and-drop is terminal-dependent: Textual can receive file paths through
bracketed paste when the terminal implements it, but a terminal TUI cannot promise
universal window-level drag-and-drop. ARC states that limitation rather than showing a
drop target that cannot receive native drops. Attached files show name, kind, MIME type,
size, processing state and an extracted text preview. A Files view supports inspection
and removal before sending.

## Streaming activity and status

Tool-call events own the active task label. Text token deltas must not overwrite a real
operation with a generic `Writing response` state. Long-running commands and processes
display their actual tool label and elapsed time; completion/error states come from
actual tool results. The HUD is not driven by random or fabricated progress messages.

## Context and session resume

The task HUD is derived from Agent task checkpoints and runtime events. It does not ask
the model to generate periodic progress messages or tool-count summaries.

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
reporting ready. A process which is still alive but slow to initialize is not killed or
restarted by this retry path. The warning records service name, PID, attempt and startup
failure. These bounded startup recoveries do not replace fixing a persistent protocol
or broker problem.

## Small-model guardrails

- Tool definitions are refreshed before each model iteration after a capability change.
- Browser-related failed operations share a capability-family no-progress guard.
- A successful tool call resets that guard.
- Large file edits should be split into bounded focused operations.
- Tool outputs and history are archived/compacted outside the prompt where possible.
