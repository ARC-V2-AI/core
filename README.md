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
git clone https://github.com/ARC-V2-AI/ARC-V2-Core.git
cd ARC-V2-Core

uv sync
```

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
uv tool install git+https://github.com/ARC-V2-AI/ARC-V2-Core.git
```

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

### Coding Agent

Launch the chat-first terminal coding agent in the current project or a selected workspace:

```bash
arc code
arc code ~/Projects/my-project
```

ARC Code uses the Inference Client SDK directly. The default **Auto · sandbox** mode edits only the selected workspace and runs shell/process tools in the SDK Bubblewrap sandbox. Routine file operations and ordinary commands do not trigger a model-based approval round-trip. Workspace path checks and sensitive-file protections remain active.

The compact interface keeps the conversation and collapsible tool calls together. It asks whether to resume the previous saved session or start a new one. Assistant responses are rendered as Markdown, including readable code blocks.

Use **Attach file** to open the attachment picker. You can paste a path, drop a file onto the path field, or use the native Linux file chooser when `zenity` or `kdialog` is installed. Absolute paths outside the workspace are allowed for reading attachments; shell and file-write tools remain confined to the selected workspace.

Use **Record voice** to start microphone capture and **Stop** to transcribe with the Runtime's local Moonshine STT provider. The transcript is inserted into the normal prompt field and is not sent automatically, so you can edit it, add context, or delete it before sending. This is separate from attaching an audio file for general multimodal analysis.

Tool strategy can be switched between:
- **Native tools** — the model calls registered tools directly.
- **Programmatic tools** — the model generates a Python tool program; the SDK validates it through Runtime and executes only registered tools.

The coding tools include file read/write/edit, Git inspection, Bubblewrap shell and process management, plus localhost browser screenshots. Browser support is optional:

```bash
uv sync --extra browser
uv run playwright install chromium
```

Network access inside the sandbox is off by default. The **Network** switch explicitly shares the host network for package downloads or local preview servers. Keep it off unless the task needs it.

Execution modes:
- **Auto · sandbox** edits the workspace without routine prompts and uses the SDK OS sandbox for shell/process execution.
- **Ask before actions** asks before file writes and unsandboxed shell commands.
- **Plan** is read-only.

ARC Code requires the `inference-runtime` and `memory` services. On first launch it offers to install missing services through ARC Forge. Install them manually with `arc install inference-runtime` and `arc install memory`.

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

