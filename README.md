# Terminal Genius

**Give your AI a terminal. Keep the keys yourself.**

[![MIT License](https://img.shields.io/badge/license-MIT-blue)](LICENSE) [![Python 3.11+](https://img.shields.io/badge/python-3.11%2B-blue)](pyproject.toml) [![Tests](https://github.com/vincentpamenter-ai/terminal-genius/actions/workflows/ci.yml/badge.svg)](https://github.com/vincentpamenter-ai/terminal-genius/actions) [![Version](https://img.shields.io/badge/version-0.1.1-informational)](CHANGELOG.md)

An approval-first, local **Model Context Protocol (MCP) terminal server** for AI agents, coding assistants and developer tools. Designed for explicit human-in-the-loop command execution, with zero runtime dependencies.

[Quick start](#quick-start) · [Connect an AI client](#connect-a-local-ai-client) · [Security model](#security-and-privacy) · [Contribute](CONTRIBUTING.md)

Terminal Genius is an experimental, free, open-source local terminal bridge for AI clients that support MCP over stdio. An agent proposes an exact command; a separate browser tab asks you to approve or deny it; the agent can then retrieve the result. No copying commands back and forth. No account, API key, paid service, public listener or Python package dependencies required by Terminal Genius itself.

> Early prototype (v0.1.1). Intended for your own machine and trusted MCP clients. It is not a sandbox or a security boundary against an agent that already has arbitrary local code execution. Do not expose it to the internet.

## Why Terminal Genius?

If you already use a coding agent with a built-in terminal and approval controls, you may not need another bridge. Terminal Genius is intended for local MCP clients that need an explicit, separate browser approval flow, not for replacing a fully featured coding agent or sandbox.

```mermaid
flowchart LR
    AI[Local AI / MCP client] -->|Command request| TG[Terminal Genius]
    TG -->|Local approval page| U{Human reviews}
    U -->|Approve once| OS[Local process]
    U -->|Deny| D[Nothing runs]
    OS -->|Bounded result| TG
    TG -->|Status and output| AI
```

## Quick start

Requires Python 3.11 or later. [Download the source ZIP](https://github.com/vincentpamenter-ai/terminal-genius/archive/refs/heads/main.zip) or clone this repository, then open a terminal in the repository directory. Choose an existing project directory as the workspace, not your entire home folder.

```sh
python3 terminal_genius.py --workspace /absolute/path/to/project --demo
```

On Windows use `py -3 terminal_genius.py --workspace "C:\path\to\project" --demo`. A local approval tab should appear. Click **Approve once**. The demo prints `Terminal Genius is connected!`. This is the only command executed by the demo.

### Optional CLI installation

From a cloned or downloaded source directory, install in a virtual environment:

```sh
python3 -m venv .venv
source .venv/bin/activate
python -m pip install .
terminal-genius --version
terminal-genius --workspace /absolute/path/to/project --demo
```

On Windows, use the virtual environment's `Scripts\python.exe` to install, then `Scripts\terminal-genius.exe` to run. The Python package can be built from source; it has not been published to PyPI. The standalone script remains available without installing anything.

## Connect a local AI client

### Codex (CLI, or a desktop client that shares its MCP configuration)

On macOS, double-click `Connect to Codex.command` from Finder, choose a project folder, and restart Codex. It requires Python 3.11+ and the Codex CLI on your PATH; macOS may ask you to approve the script. If Finder cannot launch the script, use the manual setup below.

Alternatively, from the repository folder, with Codex CLI installed:

```sh
codex mcp add terminal-genius -- python3 "$PWD/terminal_genius.py" --workspace /absolute/path/to/project
codex mcp list
```

On Windows, use the full path to `python.exe` and to `terminal_genius.py`. Restart the client or open a new session if needed. The agent should discover `request_command`, `command_status`, and `workspace_info`. If your client does not share the CLI settings, use its MCP configuration interface instead.

### Other local MCP clients

Add this entry to your client's local MCP configuration (replace the paths, and use your absolute Python executable path if necessary):

```json
{
  "mcpServers": {
    "terminal-genius": {
      "command": "/absolute/path/to/python3",
      "args": ["/absolute/path/to/terminal-genius/terminal_genius.py", "--workspace", "/absolute/path/to/project"]
    }
  }
}
```

This is a local stdio transport, not a remote HTTP MCP endpoint. The approval page is a temporary localhost web page, not an MCP server. ChatGPT in a regular web browser cannot connect to it directly. A desktop client with local stdio MCP support is required. Client-specific compatibility is not yet certified; see [OpenAI's MCP documentation](https://developers.openai.com/api/docs/guides/agents-api/tools/mcp) and your client's own setup instructions. Native ChatGPT plugin packaging, secure remote pairing, and multi-device routing are future work.

### Your first AI request

> Use Terminal Genius to run `git status --short` in the configured workspace. Request my approval once. After I approve, retrieve the result. Do not change any files.

## How it works

1. `workspace_info` reports the configured working directory and policy.
2. `request_command` receives an executable and explicit argument array, an optional workspace-relative working directory, a timeout (1–120 seconds), and a human-readable reason. It validates and resolves the executable, then opens an approval page on `127.0.0.1` using a random port and unguessable per-request URL.
3. The user reviews the exact executable, arguments, working directory and reason. Approval is one-time, expires after two minutes, and cannot be replayed. Denial executes nothing. No shell is invoked implicitly.
4. `command_status` retrieves the result, including exit code and at most 32 KiB of stdout and 32 KiB of stderr. Only one command may be pending or running at once. The approval page can also cancel a running request. Stop the bridge by ending the MCP client session.

## Security and privacy

- Local-only by design. The HTTP approval endpoint binds only to `127.0.0.1`, checks the Host and POST Origin, uses capability URLs, and prevents framing. Tool results never include approval URLs or tokens. Do not share the URLs.
- Every command needs human approval. No automatic or unattended approval setting is included. An agent's reason or output is untrusted; inspect the executable and all arguments yourself.
- The working directory is validated inside the configured workspace, but **this is not filesystem isolation**. An approved program can read, write or delete other files, access networks and credentials accessible to your OS account, and launch further processes. Do not approve unfamiliar commands, scripts or shell invocations. Do not run this bridge as root or administrator. Do not place secrets in command arguments.
- Environment inheritance is restricted to a small allowlist; this does not prevent an approved program from finding credentials on disk or through other facilities. Output goes to the connected AI client and may be sent to its provider according to its policies.
- Commands have time and output limits; cancellation and POSIX process-group cleanup are best effort. Windows child-process cleanup and detached processes are not guaranteed. This is not an OS sandbox or robust process supervisor. No rollback is performed.
- Approval URLs may remain in local browser history. Request state and results are kept only in process memory (last 32 requests); no telemetry or remote account service is included. Client-side logs may be retained separately.
- If a browser cannot be opened, the request fails without running the command. If the UI is blocked by a sandbox or the client runs on a different host, do not disable security controls just to make it work.

## Development

```sh
python3 -m unittest discover -s tests -v
```

No external Python dependencies. The implementation supports a small MCP stdio subset: initialization, ping, tool discovery and tool calls. Automated tests exercise the approval HTTP flow and MCP handshake. Version 0.1.1 passed 14 automated tests locally on Linux; the wheel was built and installed in a clean virtual environment. GitHub Actions is configured to test macOS, Windows and Linux. The original hosted run failed before any recorded steps were available; see the [live workflow results](https://github.com/vincentpamenter-ai/terminal-genius/actions). Real desktop client pairing still needs manual verification.

## Roadmap

- Native desktop menu-bar/tray on/off switch and signed installers.
- Verified integration with major local AI clients.
- Optional OS-level sandboxing and stronger process-tree management.
- A separately threat-modelled, authenticated remote pairing mechanism, never a public unauthenticated shell endpoint.
- Optional multi-machine dashboard and opt-in, redacted audit history.

Contributions, issues and forks are welcome. Try the demo, tell us which operating system and MCP client you tested, and report reproducible issues using the [issue tracker](https://github.com/vincentpamenter-ai/terminal-genius/issues). See [CONTRIBUTING.md](CONTRIBUTING.md) for first contributions and [CHANGELOG.md](CHANGELOG.md) for changes. See [SECURITY.md](SECURITY.md) before reporting vulnerabilities. Licensed under the [MIT License](LICENSE).
