---
title: Downloads
description: Download the Igris desktop app, browser app, CLI, or Python SDK
---

# Downloads

Igris runs entirely on your hardware. Choose the interface that fits your workflow.

---

## Desktop App

The desktop app is a native window for the Igris chat UI. All inference and backend
processing happens on your local machine — the app connects to the backend you start locally.

!!! info "Backend required"
    Start the backend before opening the desktop app. The quickstart script handles everything:
    ```bash
    git clone --branch Test --origin igris https://github.com/myself-dominator/Igris-as-Jarvis.git Igris && cd Igris
    ./scripts/quickstart.sh
    ```

### Igris installers

Check [Igris Releases](https://github.com/myself-dominator/Igris-as-Jarvis/releases) for a verified package for your platform. If one is unavailable, build from the Igris source below. For the Windows browser app, see the [Windows source setup](getting-started/windows-native.md).

### What's included

The desktop app provides:

- **Full chat UI** — same interface as the browser app, in a native window
- **Energy monitoring** — real-time power consumption tracking
- **Telemetry dashboard** — token throughput, latency, and cost comparison vs. cloud models
- **System tray** — quick access without keeping a terminal open

The backend (Ollama, Python API server, inference) runs separately on your machine.

### Build from source

```bash
git clone --branch Test --origin igris https://github.com/myself-dominator/Igris-as-Jarvis.git Igris
cd Igris/frontend
npm ci
npm run tauri build
```

The built installer will be in `frontend/src-tauri/target/release/bundle/`.

---

## Browser App

Run the full chat UI in your browser. Everything stays local — the backend runs on
your machine and the frontend connects via `localhost`.

### One-command setup

```bash
git clone --branch Test --origin igris https://github.com/myself-dominator/Igris-as-Jarvis.git Igris
cd Igris
./scripts/quickstart.sh
```

The script handles everything:

1. Checks for Python 3.10–3.13 and Node.js 18+
2. Installs Ollama if not present and pulls a starter model
3. Installs Python and frontend dependencies
4. Starts the backend API server and frontend dev server
5. Opens `http://localhost:5173` in your browser

### Manual setup

If you prefer to run each step yourself:

=== "Step 1: Clone and install"

    ```bash
    git clone --branch Test --origin igris https://github.com/myself-dominator/Igris-as-Jarvis.git Igris
    cd Igris
    uv sync --extra desktop
    cd frontend && npm install && cd ..
    ```

=== "Step 2: Start Ollama"

    ```bash
    # Install from https://ollama.com if not already installed
    ollama serve &
    ollama pull qwen3:0.6b
    ```

=== "Step 3: Start backend"

    ```bash
    uv run igris serve --port 8000
    ```

=== "Step 4: Start frontend"

    ```bash
    cd frontend
    npm run dev
    ```

Then open [http://localhost:5173](http://localhost:5173).

### What you get

- **Chat interface** — markdown rendering, streaming responses, conversation history
- **Tool use** — calculator, web search, code interpreter, file I/O
- **System panel** — live telemetry, energy monitoring, cost comparison vs. cloud models
- **Dashboard** — energy graphs, trace debugging, cost breakdown
- **Settings** — model selection, agent configuration, theme toggle

---

## CLI

The command-line interface is the fastest way to interact with Igris
programmatically. Every feature is accessible from the terminal.

### Install

```bash
git clone --branch Test --origin igris https://github.com/myself-dominator/Igris-as-Jarvis.git Igris
cd Igris
uv sync
```

### Verify

```bash
igris --version
# igris, version <version>
```

### First commands

```bash
# Ask a question
igris ask "What is the capital of France?"

# Use an agent with tools
igris ask --agent orchestrator --tools calculator "What is 137 * 42?"

# Start the API server
igris serve --port 8000

# Run diagnostics
igris doctor

# List available models
igris model list

# Interactive chat
igris chat
```

!!! info "Inference backend required"
    The CLI requires a running inference backend (e.g., Ollama). See the
    [Installation guide](getting-started/installation.md#setting-up-an-inference-backend)
    for setup instructions.

---

## Python SDK

For programmatic access, the `Jarvis` class provides a high-level sync API.

### Install

```bash
git clone --branch Test --origin igris https://github.com/myself-dominator/Igris-as-Jarvis.git Igris
cd Igris
uv sync
```

### Quick example

```python
from igris import Jarvis

j = Jarvis()
print(j.ask("Explain quicksort in two sentences."))
j.close()
```

### With agents and tools

```python
result = j.ask_full(
    "What is the square root of 144?",
    agent="orchestrator",
    tools=["calculator", "think"],
)
print(result["content"])       # "12"
print(result["tool_results"])  # tool invocations
print(result["turns"])         # number of agent turns
```

### Composition layer

For full control, use the `SystemBuilder`:

```python
from igris import SystemBuilder

system = (
    SystemBuilder()
    .engine("ollama")
    .model("qwen3:8b")
    .agent("orchestrator")
    .tools(["calculator", "web_search", "file_read"])
    .enable_telemetry()
    .enable_traces()
    .build()
)

result = system.ask("Summarize the latest AI news.")
system.close()
```

See the [Python SDK guide](user-guide/python-sdk.md) for the full API reference.
