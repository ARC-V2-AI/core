# ARC Code Terminal V1 — Architecture

This document defines the ownership boundary for the prompt_toolkit terminal
frontend. It is intentionally small: the Inference Client SDK remains the
agent platform; ARC Core supplies workspace-specific tools and the terminal
adapter.

## Runtime layers

```text
User input / terminal events
          |
          v
arc.code.terminal.app
  prompt_toolkit + Rich
  - input, voice capture, path attachment
  - clickable transcript cards
  - slash commands and settings
  - ask-user / permission UI
          |
          v
arc.code.terminal.bridge
  thin ARC-specific adapter
  - workspace file tools
  - Git read-only inspection
  - explicit permission hand-offs
  - dependency and browser preflight
  - host/SDK sandbox selection
          |
          v
ARC Inference Client SDK
  - Agent loop and model streaming
  - tool schema and tool execution protocol
  - SessionStore, resume, save and reset
  - Context inspection, budgeting and compaction
  - Memory identity, retrieval and memory tools
  - AgentNotes persistence and notes tools
  - file processing and audio transcription
  - Bubblewrap sandbox and process lifecycle
          |
          v
ARC Inference Runtime / ARC Memory services
```

## Ownership rules

| Concern | Owner |
| --- | --- |
| Agent loop, model requests and streamed SDK events | Inference Client SDK |
| Tool schemas, call lifecycle, retries and result records | Inference Client SDK |
| Context counting, context inspection and compaction | Inference Client SDK |
| Session persistence, resume and task ledger | Inference Client SDK |
| Memory and Notes storage, retrieval and native tools | Inference Client SDK |
| Audio transcription and general file extraction | Inference Client SDK |
| Bubblewrap isolation, processes and resource limits | Inference Client SDK |
| prompt_toolkit Application and Rich rendering | `terminal.app` |
| Keyboard bindings, slash commands, transcript and attachments UX | `terminal.app` |
| Microphone capture lifecycle and transcript insertion | `terminal.app` |
| Human decision presentation and terminal event loop | `terminal.app` |
| Workspace-bound tools and capability adapters | `terminal.bridge` |

Do not reimplement an SDK-owned concern inside ARC Core. Add an adapter only
when the concern is specific to the ARC workspace or to terminal interaction.

## Tool-side human interaction protocol

The SDK executes tools on its worker thread. A tool that needs user input
creates an `Interaction` request and calls the terminal interaction callback.
The callback posts the request to the prompt_toolkit event loop and blocks the
tool worker. The UI resolves the request with a typed decision. Only then does
the tool return to the SDK Agent loop.

This keeps model execution and tool retry semantics in the SDK while all
terminal rendering remains in prompt_toolkit.

Permission requests are session-scoped. Shell and network both default to
denied. Auto Review may assess a dependency or another explicitly reviewable
operation, but it can never grant shell or network permission.

## Feature defaults

- Memory: enabled.
- Notes: enabled.
- Mouse interaction: enabled when supported by the terminal.
- Voice: Ctrl+R toggle recording by default; optional press-to-record uses Kitty Keyboard Protocol key-release events and visibly falls back to toggle on unsupported terminals.
- Shell: disabled until explicitly granted for the session.
- Network: disabled until explicitly granted for the session.
- Reasoning and tool details: collapsed by default.

## V1 terminal commands

`/help`, `/settings`, `/mode plan|build|auto`,
`/thinking auto|none|low|medium|high`, `/tools`, `/status`,
`/compact`, `/attach PATH`, `/voice`, `/clear`, `/exit`.

## Legacy boundary

`arc.code.app` is the retired Textual frontend. It is retained temporarily
only for legacy regression tests and must not be used by the `arc code`
launcher. New features belong in `arc.code.terminal`.
