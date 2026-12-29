<div align="center">

# ARC V2 Core

### The operating core of ARC V2.

**System foundation · Service-oriented · Linux-native**

[![Status](https://img.shields.io/badge/status-active%20development-orange)](#current-status)
[![Version](https://img.shields.io/badge/version-0.9.1-blue)](#)
[![Python](https://img.shields.io/badge/python-3.11%2B-blue)](#installation)
[![Platform](https://img.shields.io/badge/platform-Linux-lightgrey)](#)
[![uv](https://img.shields.io/badge/tooling-uv-de5fe9)](#installation)
[![License](https://img.shields.io/badge/license-AGPL--3.0-blue)](./LICENSE)

</div>

---

## Overview

**ARC V2 Core** is the foundational system layer of ARC V2.

It provides the boot process, service architecture, lifecycle management, supervision, dependency handling, and service management required to operate ARC as a persistent Linux environment.

Core deliberately separates **installation**, **supervision**, and **service execution** into independent components.

```mermaid
flowchart LR
    Boot["Boot"] --> Pulse["Pulse"]
    Forge["Forge"] --> Services["Installed Services"]
    Pulse --> Runner["Service Runner"]
    Runner --> Services
    Pulse --> Lifecycle["Lifecycle"]
    Pulse --> Health["Health"]
    Pulse --> Dependencies["Dependencies"]
    Services --> Kernel["Kernel"]
    Services --> Runtime["Runtime"]
    Services --> Other["Other Services"]
```

### The Core Components

| Component | Responsibility |
| --- | --- |
| **Boot** | Initializes ARC and starts the core system. |
| **Pulse** | Supervises service lifecycle, readiness, health, and dependencies. |
| **Forge** | Manages installation and state of ARC components and services. |
| **Service Runner** | Provides the execution environment and service protocol for individual services. |
| **Services** | Independent components that provide ARC capabilities. |

### The Separation

> **Forge manages what is installed.**  
> **Pulse manages what is running.**  
> **Service Runner provides how a service runs.**

Forge and Pulse therefore have deliberately different responsibilities.

Forge can install a service without ever starting it. Pulse does not use Forge to supervise running services. Instead, Pulse communicates with the Service Runner, which loads and executes the installed service.

---

## Architecture

### Boot

Boot is the entry point for ARC Core. It initializes the core system and starts Pulse, which then takes responsibility for service supervision.

### Pulse

Pulse is the **service supervisor**. It is responsible for:

- determining service startup order
- managing service lifecycle
- handling service dependencies
- checking readiness and health
- restarting services according to their configuration
- stopping services during shutdown

Pulse controls the lifecycle of services without needing to know their internal implementation.

### Forge

Forge is the **component and package manager for ARC**. It manages the installed state of ARC services and components, including:

- resolving component sources
- reading ARC service metadata
- managing the ARC service runtime environment
- installing Python packages
- registering installed services
- maintaining lock information
- managing service configuration known to Pulse

Forge answers:

> **What is installed in ARC, from where, and at which version?**

Forge does **not** provide the runtime supervision mechanism for services.

### Service Runner

The **Service Runner** is a separate runtime component used by Pulse to execute individual ARC services.

It is installed into ARC's dedicated service runtime environment when required. This environment is separate from the environment from which the `arc` command is invoked.

The Runner provides the common execution and communication mechanism for an ARC service. It is responsible for loading the service implementation, constructing its context, starting it, receiving control commands, and reporting status and results back to Pulse.

Conceptually:

```text
Core
 │
 │ start service
 ▼
Service Runner
 │
 │ load
 ▼
ARC Service
```

Pulse retains the control connection and remains responsible for supervision.

### Service

A service contains the actual application or system capability.

Core does not need to know how a service internally works. It only needs the service contract and the mechanisms provided by the Service Runner to control and supervise it.

---

## Installation

### Development

Clone the repository and synchronize the project with `uv`:

```bash
git clone https://github.com/ARC-V2-AI/core.git
cd core

uv sync --extra tray
```

Use `uv sync` without `--extra tray` for a minimal/headless development environment.

Run ARC:

```bash
uv run arc
```

Or run the boot module directly:

```bash
uv run python -m arc.boot.boot
```

### CLI Installation

Install ARC directly from GitHub:

```bash
uv tool install --extra tray git+https://github.com/ARC-V2-AI/core.git
```

The standard install includes the ARC system tray. For a minimal installation without the tray or other optional extras, omit `--extra tray`:

```bash
uv tool install git+https://github.com/ARC-V2-AI/core.git
```

The official installer includes the tray by default; use `bash install.sh --minimal` to omit optional Core extras.

Then run:

```bash
arc
```

Upgrade the installed CLI:

```bash
uv tool upgrade arc
```

---

## CLI

The `arc` command provides both system startup and service management.

### Start ARC

Start ARC normally:

```bash
arc
```

Enable automatic fixes during startup:

```bash
arc --autofix
```

### System Tray

ARC includes a native desktop tray icon by default in standard ARCI installations. The companion starts after Pulse becomes available in a graphical Linux session and exits when Core stops. Headless systems simply skip the tray process.

For a development checkout or direct `uv` installation, include the tray extra:

```bash
uv sync --extra tray
uv tool install --extra tray git+https://github.com/ARC-V2-AI/core.git
```

Use `bash install.sh --minimal` with the official installer, or omit `--extra tray` in direct `uv` commands, to leave out the tray and other optional extras.

The tray menu provides:

- **Inspect ARC Core** — opens a live view of Core and managed services, including readiness, health, uptime, restart counts, dependencies, and reported errors.
- **Start / Stop / Restart Service** — manage the selected service. Starting a service brings up its stopped dependencies first; stopping or restarting a service is rejected while its dependants are running.
- **View Logs** — open a live, refreshable log view for the selected service, with copy support.
- **Copy Diagnostics** — copy the current Core and service status as JSON.
- **Open ARC data directory** — open the directory containing Core state and logs.
- **Stop ARC Core** — request an orderly Pulse shutdown, allowing managed services to stop gracefully.
- **Quit tray** — close the tray UI without stopping Core.

No tray process is started in headless sessions. Minimal installations omit the Qt tray dependency.

### Install a Service

Install a service from a source:

```bash
arc install <source>
```

### Remove a Service

```bash
arc remove <service-id>
```

### List Installed Services

```bash
arc list
```

### Inspect a Service

```bash
arc info <service-id>
```

The `info` command displays the service ID, name, version, package, module, description, restart configuration, health configuration, and dependencies.

### Machine-readable output

Read-only CLI commands support `--json` for scripts and automation:

```bash
arc status --json
arc list --json
arc list --native --json
arc info memory --json
arc logs --json
arc logs --follow --json
```

`status`, `list`, and `info` emit one JSON object. `logs --json` emits a JSON envelope containing recent records; `logs --follow --json` emits newline-delimited JSON events so output can be processed while the stream is running. Errors are returned as JSON on stdout and retain a non-zero exit status.

### Coding Agent

Launch the terminal-first coding agent in the current project or a selected workspace:

```bash
arc code
arc code ~/Projects/my-project
```

The V1 terminal frontend is built with **prompt_toolkit + Rich**. It delegates agent orchestration, streaming, context budgeting and compaction, sessions, tool schemas, Memory, Notes, file processing and the Bubblewrap sandbox to the **ARC Inference Client SDK**. The terminal layer owns only input, rendering and interactive user decisions.

**Input and interaction**
- Enter sends a prompt; Ctrl+J inserts a new line.
- Dragging/pasting file paths into the terminal attaches the referenced files. `/attach PATH` is also available.
- Ctrl+R toggles microphone recording by default. `/settings voice_mode press` enables press-and-hold on terminals supporting Kitty Keyboard Protocol key-release events; unsupported terminals fall back to toggle mode. The Runtime's local Moonshine provider transcribes the recording; the transcript is inserted for review and is not sent automatically.
- Tool calls and model reasoning are collapsible; click their headers when mouse support is enabled.
- Questions, dependency approvals and permission requests pause the agent until the user responds.

**Commands**
- `/help` — list commands
- `/settings` — interactive settings; `/settings memory off`, `/settings notes off`, `/settings voice_key c-r`, and `/settings voice_mode toggle` are also supported
- `/mode plan|build|auto` — change execution mode
- `/thinking auto|none|low|medium|high` — change reasoning effort
- `/tools` — inspect the available SDK tool surface
- `/status` — show mode, session and permission state
- `/compact` — request SDK context compaction
- `/attach PATH`, `/voice`, `/clear`, `/exit`

Memory and Notes are **enabled by default** and can be switched independently in `/settings`. Their persistence and tool behavior are owned by the Inference Client SDK.

Shell and network permissions are off by default. Each is requested explicitly and applies only to the current ARC Code session. Dependency installation has its own allow/deny/Auto Review prompt; Auto Review can assess a package choice but cannot grant shell or network access.

Execution modes:
- **Plan** is read-only.
- **Build** can edit workspace files and asks for shell/network permission when needed.
- **Auto** works autonomously within the selected workspace, but never bypasses explicit permission requests.

ARC Code requires the `inference-runtime` and `memory` services. On first launch it offers to install missing services through ARC Forge.

**Project customization and recovery**

- Project instructions: `AGENTS.md`, `CLAUDE.md` and `.claude/CLAUDE.md`.
- Custom skills: discover `SKILL.md` files in `.claude/skills/`, `.agents/skills/` or `skills/`; matching skills are loaded progressively.
- Custom slash commands: Markdown prompt templates under `.claude/commands/`; invoke them as `/command arguments`.
- Long requests show an animated status line, elapsed time and task phase. Runtime metrics are shown only when emitted by the Runtime. After 18 seconds without an agent event, an optional arithmetic mini-game opens in a separate desktop window. It pauses and displays a clear banner when agent activity resumes; if the desktop GUI is unavailable, ARC falls back to the terminal game. Disable the automatic offer with `/settings waiting_game off`.
- ARC-managed `write_file` and `edit_file` operations are checkpointed. Use `/checkpoints` to inspect and `/rewind` to preview a conflict-aware restore. Shell side effects are not rolled back.

See [ARC Code project customization](docs/CODE_CUSTOMIZATION.md) for the file formats and behavior.

### Legacy Textual frontend

The former Textual-based interface in `src/arc/code/app.py` is **deprecated and abandoned**. It is not launched by `arc code` and receives no new features. It remains temporarily in the repository as a reference and for legacy regression tests while the prompt_toolkit frontend is stabilized.

---

## Service Runtime

Installed ARC services run inside ARC's dedicated service runtime environment.

The runtime environment contains the packages required by installed services, including the Service Runner used by Pulse.

The environment used to invoke the `arc` CLI is therefore not necessarily the environment in which services execute.

The resulting separation is:

```text
User / CLI
    │
    ▼
  Forge
    │
    │ installation
    ▼
ARC Service Runtime
    │
    ├── Service Runner
    └── Installed Services
             ▲
             │
             │ control / status
             │
           Pulse
```

This allows service installation and service execution to remain independent concerns.

---

## Configuration

ARC Core uses environment-based configuration.

Configuration and environment variables are documented in [`docs/CONSTANTS.md`](./docs/CONSTANTS.md).

> [!WARNING]
> Do not commit secrets or private configuration files to the repository.

---

## Documentation

ARC Core uses concept documentation to describe its architecture and implementation conventions.

| Document | Purpose |
| --- | --- |
| [`docs/CONCEPTS.md`](./docs/CONCEPTS.md) | Standard for ARC concept documentation |
| [`docs/SERVICES.md`](./docs/SERVICES.md) | Service architecture and implementation |
| [`docs/CONSTANTS.md`](./docs/CONSTANTS.md) | Environment variables and configuration |

Additional documentation will be added as the Core architecture develops.

---

## Current Status

> [!WARNING]
> ARC V2 Core is in **active development** and its architecture may continue to evolve.

The current Core focus is the foundational service environment:

- boot and system initialization
- Pulse supervision
- service lifecycle management
- dependency handling
- Forge-based service installation and management
- Service Runner integration

A focused set of workspace and ARC Code regression tests exists; broader integration and interactive terminal UI tests remain incomplete.

---

## Contributing

ARC V2 Core is actively developing its architecture.

For significant architectural changes, discuss the direction before making large changes. Documentation and focused improvements are welcome.

---

## License

ARC V2 Core is licensed under the **GNU Affero General Public License v3.0 (AGPL-3.0)**.

See [`LICENSE`](./LICENSE) for the full license text.

---

**ARC V2 Core**  
*The operating core of ARC V2.*
