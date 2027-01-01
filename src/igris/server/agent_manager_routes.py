"""FastAPI routes for the Agent Manager."""

from __future__ import annotations

import asyncio
import contextvars
import json
import logging
import re as _re
import threading
from typing import Any, Callable, Dict, List, Optional, Tuple

from igris.agents.manager import AgentManager
from igris.agents.tool_resolver import (
    BROWSER_SUB_TOOLS as _BROWSER_SUB_TOOLS,
)
from igris.agents.tool_resolver import (
    build_deep_research_tools,
    instantiate_registered_tool,
    resolve_agent_tools,
    resolve_tool_specs,
)
from igris.agents.tool_resolver import (
    ensure_registries_populated as _ensure_registries_populated,
)
from igris.server.model_capabilities import is_embed_only_model

try:
    from fastapi import APIRouter, HTTPException, Request
    from fastapi.responses import StreamingResponse
    from pydantic import BaseModel
except ImportError:
    raise ImportError("fastapi and pydantic are required for server routes")

logger = logging.getLogger("igris.server.agent_manager")
_MEMORY_BACKEND_LOCK_SETUP = threading.Lock()
_MCP_LOCK_SETUP = threading.Lock()


def _get_runtime_event_bus(runtime: Any = None) -> Any:
    """Return the server-owned event bus, falling back outside app runtimes."""

    from igris.core.events import get_event_bus

    bus = getattr(runtime, "bus", None)
    return bus if bus is not None else get_event_bus()


def _start_managed_worker(app_state: Any, target: Any, *, name: str) -> Any:
    """Start a tracked worker with an isolated copy of the caller's context."""

    lock = getattr(app_state, "_managed_worker_lock", None)
    if lock is None:
        lock = threading.Lock()
        app_state._managed_worker_lock = lock
    workers = getattr(app_state, "_managed_workers", None)
    if workers is None:
        workers = set()
        app_state._managed_workers = workers

    thread: threading.Thread
    context = contextvars.copy_context()

    def _run() -> None:
        try:
            context.run(target)
        finally:
            with lock:
                workers.discard(thread)

    with lock:
        if getattr(app_state, "_managed_runtime_stopping", False):
            raise RuntimeError("managed-agent runtime is shutting down")
        thread = threading.Thread(target=_run, daemon=True, name=name)
        workers.add(thread)
        try:
            # Shutdown must never snapshot an added-but-not-started thread,
            # because joining such a thread raises instead of draining it.
            thread.start()
        except Exception:
            workers.discard(thread)
            raise
    return thread


class CreateAgentRequest(BaseModel):
    name: str
    agent_type: str = "monitor_operative"
    config: Optional[Dict[str, Any]] = None
    template_id: Optional[str] = None


class UpdateAgentRequest(BaseModel):
    name: Optional[str] = None
    agent_type: Optional[str] = None
    config: Optional[Dict[str, Any]] = None


class CreateTaskRequest(BaseModel):
    description: str


class UpdateTaskRequest(BaseModel):
    description: Optional[str] = None
    status: Optional[str] = None
    progress: Optional[Dict[str, Any]] = None
    findings: Optional[List[Any]] = None


class BindChannelRequest(BaseModel):
    channel_type: str
    config: Optional[Dict[str, Any]] = None
    routing_mode: str = "dedicated"


class SendMessageRequest(BaseModel):
    content: str
    mode: str = "queued"
    stream: bool = False  # SSE streaming mode
    model: Optional[str] = None


class FeedbackRequest(BaseModel):
    score: float
    reason: Optional[str] = None


def _resolve_memory_backend(config: Any) -> Any:
    """Instantiate the configured memory backend, or None if unavailable.

    Memory storage is a tool dependency, independent of whether retrieved
    context is injected into prompts.  ``context_from_memory`` controls only
    that prompt enrichment; explicitly configured ``memory_*`` tools still
    need a backend when it is false.
    """
    if config is None:
        return None
    try:
        import igris.tools.storage  # noqa: F401
        from igris.core.registry import MemoryRegistry

        key = config.memory.default_backend
        if MemoryRegistry.contains(key):
            return MemoryRegistry.create(key, db_path=config.memory.db_path)
    except Exception:
        logger.debug("Lightweight system: memory backend init failed", exc_info=True)
    return None


def _memory_backend_lock(app_state: Any) -> threading.Lock:
    """Return the per-runtime lock, creating it safely for lightweight tests."""

    lock = getattr(app_state, "_memory_backend_lock", None)
    if lock is not None:
        return lock
    with _MEMORY_BACKEND_LOCK_SETUP:
        lock = getattr(app_state, "_memory_backend_lock", None)
        if lock is None:
            lock = threading.Lock()
            app_state._memory_backend_lock = lock
    return lock


def _get_or_create_memory_backend(app_state: Any, config: Any = None) -> Any:
    """Return one runtime-owned memory backend, even under concurrent ticks."""

    if app_state is None:
        return None
    backend = getattr(app_state, "memory_backend", None)
    if backend is not None:
        return backend

    lock = _memory_backend_lock(app_state)
    with lock:
        backend = getattr(app_state, "memory_backend", None)
        if backend is not None:
            return backend
        if getattr(app_state, "_managed_runtime_stopping", False):
            return None
        backend = _resolve_memory_backend(
            config if config is not None else getattr(app_state, "config", None)
        )
        if backend is not None:
            app_state.memory_backend = backend
            app_state._owns_memory_backend = True
        return backend


def _mcp_state_lock(app_state: Any, attr: str) -> threading.Lock:
    """Return a named per-runtime MCP lock, creating it atomically."""

    lock = getattr(app_state, attr, None)
    if lock is not None:
        return lock
    with _MCP_LOCK_SETUP:
        lock = getattr(app_state, attr, None)
        if lock is None:
            lock = threading.Lock()
            setattr(app_state, attr, lock)
    return lock


def _register_mcp_client(app_state: Any, client: Any) -> bool:
    """Publish a client before blocking I/O so shutdown can interrupt it."""

    lock = _mcp_state_lock(app_state, "_mcp_clients_lock")
    with lock:
        if getattr(app_state, "_managed_runtime_stopping", False):
            return False
        clients = getattr(app_state, "_mcp_clients", None)
        if not isinstance(clients, list):
            clients = list(clients or [])
            app_state._mcp_clients = clients
        clients.append(client)
        return True


def _unregister_mcp_client(app_state: Any, client: Any) -> None:
    """Remove a client that failed discovery or exposed no usable tools."""

    lock = _mcp_state_lock(app_state, "_mcp_clients_lock")
    with lock:
        clients = getattr(app_state, "_mcp_clients", None)
        if isinstance(clients, list):
            try:
                clients.remove(client)
            except ValueError:
                pass


class _LightweightSystem:
    """Minimal system facade for the executor — avoids rebuilding the
    full IgrisSystem (which picks a random model from Ollama)."""

    def __init__(
        self,
        engine: Any,
        model: str,
        config: Any = None,
        runtime: Any = None,
    ):
        self.engine = engine
        self.model = model
        self.config = config
        self._runtime = runtime
        self.capability_policy = getattr(runtime, "capability_policy", None)
        self.rate_limiter = getattr(runtime, "rate_limiter", None)
        # Wire the configured memory backend so an agent's memory_store /
        # memory_retrieve tools work when the tick runs through the server.
        # The executor injects system.memory_backend into those tools; this
        # facade previously left it None, so they reported "No memory backend
        # configured" even though the backend was configured and active.
        self.memory_backend = _get_or_create_memory_backend(runtime, config)
        self.channel_backend = None
        self.mcp_tools: list[Any] = []
        self._mcp_clients: list[Any] = []
        self.knowledge_db_path = None
        if runtime is not None:
            self.channel_backend = getattr(runtime, "channel_backend", None) or getattr(
                runtime, "channel_bridge", None
            )
            self.knowledge_db_path = getattr(runtime, "knowledge_db_path", None)

    def get_managed_agent_mcp_tools(self) -> tuple[list[Any], list[Any]]:
        """Lazily discover MCP tools only after the agent allows them."""

        if self.mcp_tools:
            return self.mcp_tools, self._mcp_clients
        if self._runtime is None:
            return [], []

        runtime_tools = list(getattr(self._runtime, "mcp_tools", []) or [])
        if runtime_tools:
            self.mcp_tools = runtime_tools
        else:
            _, adapters = _get_mcp_tools(self._runtime)
            self.mcp_tools = list(adapters.values())
        self._mcp_clients = list(getattr(self._runtime, "_mcp_clients", []) or [])
        return self.mcp_tools, self._mcp_clients


def _make_lightweight_system(
    engine: Any,
    model: str,
    config: Any = None,
    runtime: Any = None,
) -> _LightweightSystem:
    """Build a minimal system with a fresh inference engine.

    The server's ``app.state.engine`` is heavily wrapped
    (MultiEngine -> InstrumentedEngine -> GuardrailsEngine) and can
    return empty content from background threads. Create a fresh
    engine directly (no health checks or model discovery that
    could interfere with in-flight requests).
    """
    try:
        from igris.engine._discovery import get_engine

        cfg = config
        if cfg is None:
            from igris.core.config import load_config

            cfg = load_config()

        pref = cfg.intelligence.preferred_engine
        key = pref or cfg.engine.default
        resolved = get_engine(cfg, key)

        if resolved is not None:
            plain_engine = resolved[1]
        else:
            from igris.engine.ollama import OllamaEngine

            host = cfg.engine.ollama.host if cfg else ""
            plain_engine = OllamaEngine(host=host) if host else OllamaEngine()

        # Wrap with InstrumentedEngine so agent ticks are recorded
        # in telemetry (FLOPs, energy, cost savings).
        try:
            from igris.telemetry.instrumented_engine import (
                InstrumentedEngine,
            )

            plain_engine = InstrumentedEngine(
                plain_engine,
                _get_runtime_event_bus(runtime),
            )
        except Exception:
            pass  # telemetry is optional
        return _LightweightSystem(plain_engine, model, cfg, runtime)
    except Exception:
        pass
    return _LightweightSystem(engine, model, config, runtime)


def _parse_param_count(model_name: str) -> float:
    """Extract parameter count in billions from model name.

    Examples: 'qwen3.5:9b' -> 9.0, 'qwen3.5:0.8b' -> 0.8
    """
    m = _re.search(r":(\d+(?:\.\d+)?)b", model_name.lower())
    return float(m.group(1)) if m else 0.0


_CLOUD_PREFIXES = ("gpt-", "claude-", "gemini-", "o1-", "o3-", "o4-")


def _pick_recommended_model(
    model_ids: list[str],
    configured: str = "",
) -> dict[str, str]:
    """Pick the model a fresh UI session should start with.

    The server's configured model (``igris serve --model`` / ``[intelligence]
    default_model``) wins whenever the engine actually lists it: it is what
    the user chose, and ``/v1/models`` already lists it first (#1315).
    Otherwise pick the second-largest local *chat* model.

    Embedding-only models (nomic-embed-text, etc.) are excluded — they return
    HTTP 400 "does not support chat" when used as the generation model.
    """
    if configured and configured in model_ids and not is_embed_only_model(configured):
        return {"model": configured, "reason": "Configured default model"}
    local = [
        m
        for m in model_ids
        if not any(m.startswith(p) for p in _CLOUD_PREFIXES)
        and not is_embed_only_model(m)
    ]
    if not local:
        # Fall back to any non-cloud model, still skipping embedders.
        local = [m for m in model_ids if not is_embed_only_model(m)]
    if not local:
        # Never recommend an embed-only model — chat would 400.
        return {
            "model": "",
            "reason": "No local chat model available",
        }
    sized = sorted(local, key=_parse_param_count, reverse=True)
    if len(sized) == 1:
        return {"model": sized[0], "reason": "Only local chat model available"}
    pick = sized[1]  # second-largest
    params = _parse_param_count(pick)
    return {
        "model": pick,
        "reason": f"Second-largest local model ({params}B parameters)",
    }


def build_tools_list() -> List[Dict[str, Any]]:
    """Build unified tools list from ToolRegistry + ChannelRegistry."""
    import os

    from igris.core.credentials import TOOL_CREDENTIALS
    from igris.core.registry import ChannelRegistry, ToolRegistry

    _ensure_registries_populated()

    items: List[Dict[str, Any]] = []

    for name, tool_cls in ToolRegistry.items():
        if name in _BROWSER_SUB_TOOLS:
            continue
        # `spec` is an instance @property on BaseTool subclasses, so
        # we have to instantiate the tool to read it. The earlier
        # implementation used getattr(tool_cls, 'spec') which returns
        # the property descriptor and crashed on spec.description,
        # silently dropping every real tool from the picker.
        try:
            tool_instance = tool_cls()
            spec = tool_instance.spec
        except Exception as exc:
            logger.debug("Could not instantiate tool %s: %s", name, exc)
            spec = None
        cred_keys = TOOL_CREDENTIALS.get(name, [])
        has_fallback = bool(spec and spec.metadata.get("fallback"))
        credentials_configured = (
            spec.metadata.get("credentials_configured") if spec else None
        )
        items.append(
            {
                "name": name,
                "description": spec.description if spec else "",
                "category": spec.category if spec else "",
                "source": "tool",
                "requires_credentials": len(cred_keys) > 0 and not has_fallback,
                "credential_keys": cred_keys,
                "configured": (
                    has_fallback
                    or (
                        bool(credentials_configured)
                        if credentials_configured is not None
                        else all(bool(os.environ.get(k)) for k in cred_keys)
                    )
                    if cred_keys
                    else True
                ),
            }
        )

    try:
        if any(ToolRegistry.contains(n) for n in _BROWSER_SUB_TOOLS):
            items.append(
                {
                    "name": "browser",
                    "description": (
                        "Web browser automation"
                        " (navigate, click, type, screenshot, extract)"
                    ),
                    "category": "browser",
                    "source": "tool",
                    "requires_credentials": False,
                    "credential_keys": [],
                    "configured": True,
                }
            )
    except Exception:
        pass

    try:
        for name, _cls in ChannelRegistry.items():
            cred_keys = TOOL_CREDENTIALS.get(name, [])
            items.append(
                {
                    "name": name,
                    "description": (
                        f"{name.replace('_', ' ').title()} messaging channel"
                    ),
                    "category": "communication",
                    "source": "channel",
                    "requires_credentials": len(cred_keys) > 0,
                    "credential_keys": cred_keys,
                    "configured": (
                        all(bool(os.environ.get(k)) for k in cred_keys)
                        if cred_keys
                        else True
                    ),
                }
            )
    except Exception:
        pass

    return items


def _resolve_tool_specs(tool_config: Any) -> List[Dict[str, Any]]:
    """Compatibility wrapper for callers of the former route-local helper."""

    return resolve_tool_specs(tool_config)


# Per-agent sampler params forwarded to the engine when present in config.
# The OpenAI-compat engine passes **kwargs straight through to the upstream
# payload, so these reach local servers (vLLM / mlx_lm / etc.) that support
# them. Only forwarded when explicitly set, so default agents send nothing
# extra and engines that don't support a key never receive it. (#386)
_SAMPLER_PARAM_KEYS = (
    "top_p",
    "top_k",
    "min_p",
    "repetition_penalty",
    "frequency_penalty",
    "presence_penalty",
)


def _build_managed_system_prompt(system_prompt: str, app_config: Any) -> str:
    """Build the streaming managed-agent system prompt via SystemPromptBuilder.

    Routes the agent's own ``system_prompt`` through the same builder the
    CLI/ask path uses, so SOUL.md / MEMORY.md / USER.md persona files are
    injected for streaming chat too (#431). Returns the assembled prompt
    (caller decides whether to append a SYSTEM message); an agent with
    neither persona nor template yields an empty string, preserving the
    prior no-SYSTEM-message behavior.
    """
    from igris.prompt.builder import SystemPromptBuilder

    builder = SystemPromptBuilder(
        agent_template=system_prompt or "",
        memory_files_config=getattr(app_config, "memory_files", None),
        system_prompt_config=getattr(app_config, "system_prompt", None),
    )
    return builder.build()


def _sampler_kwargs(config: Dict[str, Any]) -> Dict[str, Any]:
    """Extract per-agent sampler params from a managed agent's config (#386)."""
    out: Dict[str, Any] = {}
    for key in _SAMPLER_PARAM_KEYS:
        val = config.get(key)
        if val is not None:
            out[key] = val
    return out


def _replay_history_messages(
    history: List[Dict[str, Any]],
    exclude_id: str,
    *,
    max_tool_result_chars: int = 1200,
) -> List[Any]:
    """Rebuild prior-turn LLM messages from stored managed-agent history.

    When a stored assistant turn recorded ``tool_calls``, replay them as an
    assistant tool-use message followed by the corresponding tool-result
    messages — so the model sees its own prior tool pattern instead of
    regressing to fabricated tool output on later turns. Without this, only
    the assistant's text is replayed and the tool-use signal is lost (#382).
    Historical tool payloads are capped to keep multi-turn local contexts fast.
    """
    from igris.core.types import Message, Role, ToolCall

    messages: List[Any] = []
    for m in reversed(history):
        if m.get("id") == exclude_id:
            continue
        direction = m.get("direction")
        if direction == "user_to_agent":
            messages.append(Message(role=Role.USER, content=m.get("content") or ""))
        elif direction == "agent_to_user":
            stored = m.get("tool_calls")
            if stored:
                calls = []
                results = []
                for i, tc in enumerate(stored):
                    call_id = f"hist-{m.get('id', '')}-{i}"
                    calls.append(
                        ToolCall(
                            id=call_id,
                            name=tc.get("tool", ""),
                            arguments=tc.get("arguments") or "",
                        )
                    )
                    raw_res = str(tc.get("result", ""))
                    if len(raw_res) > max_tool_result_chars:
                        raw_res = (
                            raw_res[:max_tool_result_chars]
                            + "\n... [earlier tool output truncated]"
                        )
                    results.append(
                        Message(
                            role=Role.TOOL,
                            content=raw_res,
                            tool_call_id=call_id,
                            name=tc.get("tool", ""),
                        )
                    )
                messages.append(
                    Message(
                        role=Role.ASSISTANT,
                        content=m.get("content") or None,
                        tool_calls=calls,
                    )
                )
                messages.extend(results)
            else:
                messages.append(
                    Message(role=Role.ASSISTANT, content=m.get("content") or "")
                )
    return messages


def _instantiate_managed_tool(
    tool_cls: Any,
    name: str,
    *,
    engine: Any,
    model: str,
    app_state: Any,
) -> Any:
    """Compatibility adapter for tests and non-managed route callers."""

    memory_backend = _get_or_create_memory_backend(
        app_state,
        getattr(app_state, "config", None) if app_state is not None else None,
    )
    channel_backend = None
    if app_state is not None:
        channel_backend = getattr(app_state, "channel_backend", None) or getattr(
            app_state, "channel_bridge", None
        )
    return instantiate_registered_tool(
        tool_cls,
        name,
        engine=engine,
        model=model,
        memory_backend=memory_backend,
        channel_backend=channel_backend,
        app_config=getattr(app_state, "config", None),
    )


def _build_deep_research_tools(
    engine: Any,
    model: str,
    knowledge_db_path: str = "",
) -> list[Any]:
    """Compatibility wrapper for existing channel and server integrations."""

    return build_deep_research_tools(engine, model, knowledge_db_path)


def _merge_tool_call_fragments(
    accumulated: Dict[int, Dict[str, Any]],
    fragments: List[Dict[str, Any]],
) -> None:
    """Merge incremental tool_call delta fragments into accumulated state.

    OpenAI-compatible APIs send tool_calls as incremental fragments keyed
    by ``index``. Each fragment may contain partial ``function.name`` and/or
    ``function.arguments`` strings that must be concatenated.
    """
    for frag in fragments:
        idx = frag.get("index", 0)
        if idx not in accumulated:
            accumulated[idx] = {
                "id": frag.get("id", ""),
                "type": "function",
                "function": {"name": "", "arguments": ""},
            }
        entry = accumulated[idx]
        if frag.get("id"):
            entry["id"] = frag["id"]
        fn = frag.get("function", {})
        if fn.get("name"):
            entry["function"]["name"] += fn["name"]
        if fn.get("arguments"):
            entry["function"]["arguments"] += fn["arguments"]


def _get_mcp_tools(app_state: Any) -> Tuple[List[Dict[str, Any]], Dict[str, Any]]:
    """Return (openai_tools_list, mcp_adapters_by_name).

    Lazily discovers MCP tools from config and caches them on ``app_state``
    so that subsequent requests reuse the same connections.
    """
    lock = _mcp_state_lock(app_state, "_mcp_discovery_lock")
    with lock:
        return _get_mcp_tools_locked(app_state)


def _get_mcp_tools_locked(
    app_state: Any,
) -> Tuple[List[Dict[str, Any]], Dict[str, Any]]:
    """Discover MCP tools while the runtime's discovery lock is held."""

    if getattr(app_state, "_managed_runtime_stopping", False):
        return [], {}

    cached = getattr(app_state, "_mcp_tools_cache", None)
    if cached is not None:
        return cached

    preloaded = list(getattr(app_state, "mcp_tools", []) or [])
    if preloaded:
        adapters_by_name: Dict[str, Any] = {}
        for tool in preloaded:
            spec = getattr(tool, "spec", None)
            if spec is not None and spec.name not in adapters_by_name:
                adapters_by_name[spec.name] = tool
        openai_tools = [
            {
                "type": "function",
                "function": {
                    "name": tool.spec.name,
                    "description": tool.spec.description,
                    "parameters": tool.spec.parameters,
                },
            }
            for tool in adapters_by_name.values()
        ]
        app_state._mcp_tools_cache = (openai_tools, adapters_by_name)
        return app_state._mcp_tools_cache

    from igris.core.config import load_config, resolve_mcp_servers

    openai_tools: List[Dict[str, Any]] = []
    adapters_by_name: Dict[str, Any] = {}

    try:
        app_config = load_config()
    except Exception as exc:
        logger.warning("Failed to load config for MCP discovery: %s", exc)
        return openai_tools, adapters_by_name

    if not app_config.tools.mcp.enabled or not app_config.tools.mcp.servers:
        return openai_tools, adapters_by_name

    from igris.mcp.client import MCPClient
    from igris.mcp.transport import StdioTransport, StreamableHTTPTransport
    from igris.tools.mcp_adapter import MCPToolProvider

    try:
        server_list = resolve_mcp_servers(
            app_config.tools.mcp.servers,
            app_config._config_dir,
        )
    except (OSError, UnicodeError, ValueError, TypeError) as exc:
        logger.warning("Failed to parse MCP server config: %s", exc)
        return openai_tools, adapters_by_name

    for server_cfg in server_list:
        cfg = server_cfg
        name = cfg.get("name", "<unnamed>")
        url = cfg.get("url")
        # Bearer token from config — mirrors the builder.py fix for #461.
        token = cfg.get("token")
        command = cfg.get("command", "")
        args = cfg.get("args", [])

        client = None
        try:
            if url:
                transport = StreamableHTTPTransport(url=url, token=token)
            elif command:
                transport = StdioTransport(command=[command] + args)
            else:
                logger.warning(
                    "MCP server '%s' has neither 'url' nor 'command' — skipping",
                    name,
                )
                continue

            client = MCPClient(transport)
            if not _register_mcp_client(app_state, client):
                client.close()
                client = None
                break
            client.initialize()

            provider = MCPToolProvider(client)
            discovered = provider.discover()

            # Per-server tool filtering
            include_tools = set(cfg.get("include_tools", []))
            exclude_tools = set(cfg.get("exclude_tools", []))
            if include_tools:
                discovered = [t for t in discovered if t.spec.name in include_tools]
            if exclude_tools:
                discovered = [t for t in discovered if t.spec.name not in exclude_tools]

            staged: list[tuple[Any, Any]] = []
            staged_names = set(adapters_by_name)
            for adapter in discovered:
                spec = adapter.spec
                if spec.name in staged_names:
                    continue
                staged.append((adapter, spec))
                staged_names.add(spec.name)

            for adapter, spec in staged:
                openai_tools.append(
                    {
                        "type": "function",
                        "function": {
                            "name": spec.name,
                            "description": spec.description,
                            "parameters": spec.parameters,
                        },
                    }
                )
                adapters_by_name[spec.name] = adapter

            if not staged:
                client.close()
                _unregister_mcp_client(app_state, client)
            client = None

            logger.info(
                "Discovered %d MCP tools from server '%s'",
                len(staged),
                name,
            )
        except Exception as exc:
            if client is not None:
                try:
                    client.close()
                except Exception:
                    logger.debug("Failed to close unusable MCP client", exc_info=True)
                else:
                    _unregister_mcp_client(app_state, client)
            logger.warning(
                "Failed to discover MCP tools from '%s': %s",
                name,
                exc,
            )

    if openai_tools:
        clients_lock = _mcp_state_lock(app_state, "_mcp_clients_lock")
        with clients_lock:
            if not getattr(app_state, "_managed_runtime_stopping", False):
                app_state._mcp_tools_cache = (openai_tools, adapters_by_name)
                return openai_tools, adapters_by_name
    return [], {}


def _sse_chunk(chunk_id: str, model: str, content: str) -> str:
    """Build a single SSE content chunk."""
    import json as _json

    data = {
        "id": chunk_id,
        "object": "chat.completion.chunk",
        "model": model,
        "choices": [
            {
                "index": 0,
                "delta": {"content": content},
                "finish_reason": None,
            }
        ],
    }
    return f"data: {_json.dumps(data)}\n\n"


def _tool_progress_label(tool_name: str, args: str) -> str:
    """Human-readable label for a tool call in progress."""
    labels = {
        "knowledge_search": "Searching your knowledge base",
        "knowledge_sql": "Querying data with SQL",
        "scan_chunks": "Scanning documents for semantic matches",
        "think": "Planning next step",
    }
    label = labels.get(tool_name, f"Using {tool_name}")
    if args and tool_name != "think":
        # Try to extract the query/question from args JSON
        try:
            import json as _json

            parsed = _json.loads(args)
            q = parsed.get("query") or parsed.get("question") or ""
            if q:
                label += f' — "{q[:50]}"'
        except Exception:
            pass
    return label


_KNOWN_WEB_URLS: Dict[str, str] = {
    "youtube": "https://www.youtube.com",
    "gmail": "https://mail.google.com",
    "github": "https://github.com",
    "google": "https://www.google.com",
    "reddit": "https://www.reddit.com",
    "wikipedia": "https://www.wikipedia.org",
    "amazon": "https://www.amazon.com",
    "netflix": "https://www.netflix.com",
    "linkedin": "https://www.linkedin.com",
    "notion": "https://www.notion.so",
    "linear": "https://linear.app",
    "figma": "https://www.figma.com",
    "google docs": "https://docs.google.com",
    "google sheets": "https://sheets.google.com",
    "google drive": "https://drive.google.com",
    "google calendar": "https://calendar.google.com",
}


def _resolve_direct_open_url(prompt: str) -> str:
    """Return a target URL if *prompt* is a direct site/URL open request."""
    import re as _re

    cleaned = _re.sub(
        r"^(?:(?:hey|hi|hello)\s+)?(?:jarvis|igris)[,:\s]*(?:please\s+)?",
        "",
        (prompt or "").strip(),
        flags=_re.IGNORECASE,
    ).strip()
    cleaned = _re.sub(r"^(?:browser|windows)\s*:\s*", "", cleaned, flags=_re.IGNORECASE)
    cleaned = _re.sub(
        r"^(?:(?:can|could|would)\s+you\s+)?(?:please\s+)?",
        "",
        cleaned,
        flags=_re.IGNORECASE,
    )
    if not cleaned:
        return ""
    # Skip multi-step or complex instructions so the full LLM loop executes all steps.
    if len(cleaned.split()) > 6 or _re.search(
        r"[,;]|\b(?:and|then|after\s+that|plus|search\s+for)\b",
        cleaned,
        _re.IGNORECASE,
    ):
        return ""
    m_url = _re.match(
        r"^(?:(?:browser\s*:\s*)?(?:open|launch|visit|go\s+to|navigate\s+to|show|watch|play)\s+)?(https?://\S+|localhost:\d+\S*|(?:www\.)?[a-z0-9-]+(?:\.[a-z0-9-]+)*\.(?:com|org|net|io|dev|ai|edu|gov|co|in)(?:[/?#]\S*)?)\s*[.!?]*$",
        cleaned,
        _re.IGNORECASE,
    )
    if m_url:
        raw = m_url.group(1)
        if raw.lower().startswith(("http://", "https://")):
            return raw
        return f"https://{raw}"
    m_app = _re.match(
        "^(?:browser\\s*:\\s*)?(?:open|launch|visit|go\\s+to|navigate\\s+to|show)"
        "\\s+(?:the\\s+)?([a-z0-9 "
        "]+?)(?:\\s+(?:website|site|web\\s*app|app|in\\s+(?:the\\s+)?browser))"
        "?\\s*[.!?]*$",
        cleaned,
        _re.IGNORECASE,
    )
    if m_app:
        return _KNOWN_WEB_URLS.get(m_app.group(1).strip().lower(), "")
    return ""


def _requests_local_app(prompt: str) -> bool:
    """Recognize explicit Windows app surfaces without treating web apps as native."""
    return bool(
        _re.search(
            "\\b(?:taskbar|start menu|desktop icon|installed app|desktop app|windows "
            "app|native app)\\b"
            r"|\b(?:open|launch|start)\s+[\w -]+?\s+app\b",
            prompt,
            _re.IGNORECASE,
        )
    ) and not bool(
        _re.search(
            r"^\s*browser\s*:|\b(?:website|web app|in (?:(?:the|my) )?browser)\b",
            prompt,
            _re.IGNORECASE,
        )
    )


def _requested_windows_app(prompt: str) -> tuple[str, bool]:
    """Resolve named launch commands from high-level goals, retaining any follow-up."""
    if _re.search(
        r"^\s*browser\s*:|\b(?:website|web app|in (?:(?:the|my) )?browser)\b",
        prompt,
        _re.I,
    ):
        return "", False
    if _youtube_search_url(prompt) or _calendar_action_url(prompt):
        return "", False
    from igris.tools.windows_desktop import _WEB_APP_URLS

    cleaned = _re.sub(
        r"^(?:windows:\s*)?(?:(?:hey|hi|hello)\s+)?(?:jarvis|igris)[,:\s]*",
        "",
        (prompt or "").strip(),
        flags=_re.IGNORECASE,
    ).strip()
    cleaned = _re.sub(
        r"^(?:(?:can|could|would)\s+you\s+)?(?:please\s+)?",
        "",
        cleaned,
        flags=_re.IGNORECASE,
    ).strip()
    if not cleaned:
        return "", False

    names = "|".join(
        _re.escape(name) for name in sorted(_WEB_APP_URLS, key=len, reverse=True)
    )
    match = _re.match(
        rf"^(?:open|launch|start)\s+(?:the\s+)?({names})(?=\s|[.!?,]*$)(.*)$",
        cleaned,
        _re.I | _re.S,
    )
    if match:
        remaining = _re.sub(r"^\s+(?:app|desktop app)\b", "", match[2], flags=_re.I)
        return match[1].lower(), bool(remaining.strip(" .!?,"))

    match = _re.match(
        r"^(?:open|launch|start)\s+(?:the\s+)?([\w .-]+?)"
        r"(?:\s+(?:desktop|windows))?\s+app\b(.*)$",
        cleaned,
        _re.I | _re.S,
    )
    if match:
        return match[1].strip(), bool(match[2].strip(" .!?,"))

    # Goal-driven installed app launch without requiring "app" or "taskbar" hints.
    # Skip URLs/domains and local file-creation/folder tasks so they run via URL or
    # file_write first.
    if _re.search(
        r"https?://|\bwww\.|\S+\.(?:com|org|net|io|dev|ai|edu|gov|txt|md|py|json|csv|pdf|html)\b|"
        r"\b(?:file|files|folder|folders|directory)\b",
        cleaned,
        _re.I,
    ):
        return "", False

    m_gen = _re.match(
        r"^(?:open|launch|start)\s+(?:the\s+)?([A-Za-z0-9][A-Za-z0-9 .+-]{0,40}?)"
        r"(?:\s*(?:,|;|\b(?:and|then|after\s+that|to|with|for)\b)\s*(.*))?[.!?]*$",
        cleaned,
        _re.I | _re.S,
    )
    if m_gen:
        candidate = m_gen.group(1).strip()
        rest = (m_gen.group(2) or "").strip()
        words = candidate.split()
        if 1 <= len(words) <= 4 and candidate.lower() not in {
            "it",
            "that",
            "this",
            "a",
            "the",
            "my",
            "website",
            "site",
            "url",
            "link",
            "tab",
        }:
            return candidate, bool(rest.strip(" .!?,"))
    return "", False


def _extract_goal_steps(prompt: str) -> List[str]:
    """Split a multi-step desktop goal into concise ordered steps for tracking."""
    raw = (prompt or "").strip()
    if not raw:
        return []
    parts = [
        p.strip(" ,;.")
        for p in _re.split(
            r"\s*(?:,|;|\band\s+then\b|\bthen\b|\bafter\s+that\b|\band\b)\s*",
            raw,
            flags=_re.I,
        )
        if p and p.strip(" ,;.")
    ]
    return parts[:8] if len(parts) > 1 else []


def _is_consequential_desktop_action(
    tool_name: str,
    args: Any,
    active_window: str = "",
) -> Optional[str]:
    """Return a confirmation reason if a tool call performs a consequential action."""
    if tool_name == "send_message" and isinstance(args, dict):
        if str(args.get("action") or "").lower() == "send":
            recipient = str(args.get("recipient") or "recipient")
            return f"Confirm sending message/email to {recipient}"
    if tool_name != "windows_desktop" or not isinstance(args, dict):
        return None
    act = str(args.get("action") or "").lower()
    window = str(args.get("window") or active_window)
    messaging_window = bool(
        _re.search(
            r"\b(?:mail|gmail|outlook|whatsapp|telegram|slack|discord|messages)\b",
            window,
            _re.I,
        )
    )
    if act == "send_keys":
        keys = _re.sub(r"\s+", "", str(args.get("keys") or "").lower())
        if _re.fullmatch(
            r"(?:(?:ctrl|control|shift|alt)\+)*(?:del|delete)", keys
        ) or _re.search(
            r"\{(?:del|delete)(?:\s+\d+)?\}",
            str(args.get("keys") or ""),
            _re.I,
        ):
            return f"Confirm Delete shortcut in '{window or 'the active window'}'"
        if messaging_window and (
            keys
            in {
                "enter",
                "return",
                "ctrl+enter",
                "ctrl+return",
                "control+enter",
                "control+return",
            }
            or _re.search(
                r"\{(?:enter|return)(?:\s+\d+)?\}", str(args.get("keys") or ""), _re.I
            )
        ):
            return f"Confirm shortcut that may send a message in '{window}'"
    if act not in {"click", "double_click", "invoke"}:
        return None
    target = f"{args.get('control_name') or ''} {args.get('control_id') or ''}".strip()
    if not target:
        return None
    if _re.search(
        r"\b(?:delete|permanently\s+delete|uninstall|remove\s+account|empty\s+recycle|"
        r"place\s+order|buy\s+now|checkout|confirm\s+payment|wire\s+transfer|pay\s+now|"
        r"factory\s+reset|erase\s+all|sign\s+out)\b",
        target,
        _re.I,
    ):
        return f"Confirm consequential Windows action '{target}'"
    if messaging_window and _re.match(
        r"^send\b",
        str(args.get("control_name") or args.get("control_id") or "").strip(),
        _re.I,
    ):
        return f"Confirm sending message via '{target}' in '{window}'"
    return None


def _matches_control(inspection: dict, args: dict) -> bool:
    field = "id" if args.get("control_id") else "name"
    key = args.get(f"control_{field}")
    return (
        bool(key and inspection.get("window"))
        and sum(item.get(field) == key for item in inspection.get("controls", [])) == 1
    )


def _youtube_search_url(prompt: str) -> str:
    """Start explicit YouTube search-and-play requests on the visible results page."""
    from urllib.parse import urlencode

    cleaned = _re.sub(
        r"^(?:(?:hey|hi|hello)\s+)?(?:jarvis|igris)[,:\s]*(?:(?:can|could|would)\s+you\s+)?(?:please\s+)?",
        "",
        (prompt or "").strip(),
        flags=_re.IGNORECASE,
    ).strip()
    if not cleaned:
        return ""

    # Form 1: "open youtube and search for <creator> and play (the) (latest) <topic> [of
    # it] ..."
    match_topic = _re.fullmatch(
        r"(?:open|launch)\s+youtube(?: again)?(?: by (?:the )?same process)?"
        r"(?:\s*,?\s*(?:and|then))?\s+search(?:\s+for)?\s+(.+?)\s+(?:and|then)\s+"
        r"(?:play|open|watch)\s+(?:the\s+)?(latest\s+|newest\s+)?(.+?)"
        "(?:\\s+of\\s+it)?(?:\\s*(?:,|then|and)\\s+(?:like|thumbs "
        "up|make\\s+full\\s*screen|full\\s*screen).*)*[.!?]*",
        cleaned,
        _re.IGNORECASE,
    )
    if match_topic:
        creator, recent, topic = match_topic.groups()
        video_clause = _re.split(
            r"\b(?:then|and)\s+(?:like|thumbs\s+up|make\s+full\s*screen|full\s*screen)\b",
            topic,
            flags=_re.IGNORECASE,
        )[0]
        topic_clean = _re.sub(
            r"\b(?:video|videos|that\s+video|the\s+video|for\s+that\s+video|it)\b",
            "",
            video_clause,
            flags=_re.IGNORECASE,
        ).strip(" ,.")
        if _re.fullmatch(
            r"(?:video|videos|one|)", video_clause.strip(), _re.IGNORECASE
        ):
            query = creator.strip()
        else:
            query = f"{creator.strip()} {topic_clean}".strip()
        if query:
            params = {"search_query": query}
            if recent or _re.search(
                r"\b(?:latest|newest|most\s+recent)\b", cleaned, _re.IGNORECASE
            ):
                params["sp"] = "CAI="
            return "https://www.youtube.com/results?" + urlencode(params)

    # Form 2: "open youtube search for <query> [then open/play ...]"
    match_search = _re.match(
        r"^(?:open|launch|go\s+to|visit)\s+youtube\b(?:\s*,?\s*(?:and|then))?\s+search(?:\s+for)?\s+(.+)$",
        cleaned,
        _re.IGNORECASE,
    )
    if match_search:
        rest = match_search.group(1)
        query = _re.split(
            r"\s*(?:,|;|\b(?:then|and|also)\s+(?:(?:should|please|you\s+can|can\s+you)\s+)?(?:open|play|watch|click|select|find|like|make|go|scroll|put)\b)",
            rest,
            maxsplit=1,
            flags=_re.IGNORECASE,
        )[0].strip(" .!?\"'")
        if query:
            params = {"search_query": query}
            if _re.search(
                r"\b(?:latest|newest|most\s+recent)\b", cleaned, _re.IGNORECASE
            ):
                params["sp"] = "CAI="
            return "https://www.youtube.com/results?" + urlencode(params)

    return ""


def _mentions_youtube(prompt: str) -> bool:
    """Return True only when *prompt* explicitly targets YouTube or video playback."""
    return bool(
        _re.search(
            r"\b(?:youtube|yt|video|videos|watch|subscribe|like\s+the\s+video|playlist|full\s*screen)\b",
            prompt or "",
            _re.IGNORECASE,
        )
    )


_MONTH_NUMBERS: Dict[str, int] = {
    "jan": 1,
    "january": 1,
    "feb": 2,
    "february": 2,
    "mar": 3,
    "march": 3,
    "apr": 4,
    "april": 4,
    "may": 5,
    "jun": 6,
    "june": 6,
    "jul": 7,
    "july": 7,
    "aug": 8,
    "august": 8,
    "sep": 9,
    "sept": 9,
    "september": 9,
    "oct": 10,
    "october": 10,
    "nov": 11,
    "november": 11,
    "dec": 12,
    "december": 12,
}


def _extract_calendar_date(prompt: str) -> Optional[tuple[int, int, int]]:
    """Extract an explicit YYYY, M, D date from a calendar request."""
    import datetime as _dt

    text = prompt or ""
    month_pat = "|".join(_MONTH_NUMBERS.keys())
    m_dmy = _re.search(
        rf"\b(?P<day>\d{{1,2}})(?:st|nd|rd|th)?\s+(?:of\s+)?(?P<month>{month_pat})[,\s]+(?P<year>20\d{{2}})\b",
        text,
        _re.IGNORECASE,
    )
    if m_dmy:
        y, m, d = (
            int(m_dmy.group("year")),
            _MONTH_NUMBERS[m_dmy.group("month").lower()],
            int(m_dmy.group("day")),
        )
    else:
        m_mdy = _re.search(
            rf"\b(?P<month>{month_pat})\s+(?P<day>\d{{1,2}})(?:st|nd|rd|th)?(?:,\s*|\s+)(?P<year>20\d{{2}})\b",
            text,
            _re.IGNORECASE,
        )
        if m_mdy:
            y, m, d = (
                int(m_mdy.group("year")),
                _MONTH_NUMBERS[m_mdy.group("month").lower()],
                int(m_mdy.group("day")),
            )
        else:
            m_iso = _re.search(
                r"\b(?P<year>20\d{2})-(?P<month>\d{1,2})-(?P<day>\d{1,2})\b", text
            )
            if not m_iso:
                return None
            y, m, d = (
                int(m_iso.group("year")),
                int(m_iso.group("month")),
                int(m_iso.group("day")),
            )
    try:
        _dt.date(y, m, d)
        return (y, m, d)
    except ValueError:
        return None


def _mentions_calendar_creation(prompt: str) -> bool:
    """Return True when *prompt* asks to create/add an item in Google Calendar."""
    text = prompt or ""
    has_cal = bool(_re.search(r"\bcal[ea]nd[ae]r\b", text, _re.IGNORECASE))
    has_create = bool(
        _re.search(
            r"\b(?:make|create|add|set|schedule|book|put|reminder|remind|event|meeting|appointment)\b",
            text,
            _re.IGNORECASE,
        )
    )
    return has_cal and has_create


def _calendar_action_url(prompt: str) -> str:
    """Start Google Calendar creation requests directly on the target date view."""
    if not _mentions_calendar_creation(prompt):
        return ""
    ymd = _extract_calendar_date(prompt)
    if ymd:
        y, m, d = ymd
        return f"https://calendar.google.com/calendar/r/day/{y}/{m}/{d}"
    return "https://calendar.google.com"


def _calendar_save_attempted(calls: List[Dict[str, Any]]) -> bool:
    """Return True if a Save click/invoke or save shortcut succeeded during the run."""
    saw_title_or_form = False
    for call in calls:
        if call.get("tool") != "windows_desktop" or not call.get("success"):
            continue
        try:
            args = json.loads(call.get("arguments") or "{}")
            res = json.loads(call.get("result") or "{}")
        except (TypeError, ValueError):
            continue
        if not isinstance(args, dict) or not isinstance(res, dict):
            continue
        act = str(res.get("action") or args.get("action") or "").lower()
        target = (
            f"{res.get('control') or ''}"
            " "
            f"{args.get('control_name') or ''}"
            " "
            f"{args.get('control_id') or ''}"
        ).lower()
        if act in ("click", "invoke") and _re.search(r"\b(?:save|done)\b", target):
            return True
        if act in ("set_value", "send_keys") and not _re.search(
            r"\benter\b", str(args.get("keys") or "").lower()
        ):
            saw_title_or_form = True
        if act == "send_keys" and saw_title_or_form:
            keys = str(args.get("keys") or res.get("keys") or "").lower()
            if "ctrl+s" in keys or "{enter}" in keys or keys.strip() == "enter":
                return True
    return False


def _is_desktop_followup(prompt: str) -> bool:
    """Return True only when *prompt* clearly continues the prior desktop turn.

    Standalone instructions naming an app, URL, or file must not inherit stale
    YouTube or browser tool history from earlier requests.
    """
    text = (prompt or "").strip()
    if not text:
        return False
    # Explicit launch/create requests for a new target are standalone tasks unless
    # they explicitly ask to repeat without naming a new app.
    if _re.search(
        r"\b(?:open|launch|start|create|make|write)\s+(?:notepad|calculator|calc|paint|obsidian|chatgpt|claude|slack|whatsapp|telegram|snipping\s+tool|task\s+manager|settings|explorer|vs\s*code|vscode|terminal|cmd|powershell|chrome|edge|firefox|spotify|discord|youtube|gmail|github|google(?:\s+cal[ea]nd[ae]r)?|cal[ea]nd[ae]r|amazon|netflix|reddit|wikipedia|notion|linear|figma)\b",
        text,
        _re.IGNORECASE,
    ) or _re.search(
        r"\b[\w.-]+\.(?:txt|md|py|json|csv|log|html)\b", text, _re.IGNORECASE
    ):
        return False
    words = text.split()
    has_anaphora = bool(
        _re.search(
            r"\b(?:it|that|this|them|those|there|same|again|also|instead|now|then|fullscreen|full\s*screen|like\s+(?:the\s+)?video|pause|resume|mute|unmute|save\s+it|close\s+it|continue|next\s+step|subfolder|subfolders)\b",
            text,
            _re.IGNORECASE,
        )
    )
    if len(words) <= 18 and has_anaphora:
        return True
    return False


def _build_desktop_guardrail(prompt: str) -> str:
    """Build task-focused instructions for complex multi-step desktop runs."""
    base = (
        "Operate the signed-in Windows desktop and local files using your available "
        "tools "
        "(windows_desktop, file_explore, file_write, file_read, apply_patch, "
        "web_search, think). "
        "First distinguish what the task actually needs: if a request is just simple "
        "arithmetic, answering a question, or normal conversation without needing "
        "desktop UI actions, answer directly without launching desktop apps. "
        "For complex or multi-step Windows tasks, plan cleanly in ONE attempt BEFORE "
        "acting: call think(thought=...) first with the exact ordered steps, reuse any "
        "app already listed in list_windows (never re-open an already-open app), and "
        "complete every requested step without stopping early. "
        "Only follow the CURRENT user request; ignore unrelated previous tasks unless "
        "continuing the immediate prior step. "
        "For creating new text, note, or code files, use file_write "
        "(when no folder was specified, ALWAYS save it in Documents: "
        "~/Documents/<filename>, with create_dirs=true), "
        "then open it visibly with windows_desktop(action='open_app', "
        "application='notepad', file='<written path>') if an editor was requested. "
        "Use file_explore (not shell_exec) to inspect, list, or count local folders "
        "and files on Windows. "
        "Use web_search first if the task requires live news or web facts before "
        "writing or acting. "
        "Never execute any terminal/shell command without explicit user permission: "
        "calling shell_exec triggers an approval prompt in the UI — explain the exact "
        "command first and wait for approval. "
        "NEVER reply with manual 'how you can do this yourself' instructions or "
        "tutorials unless the user explicitly asks 'how to'. Either execute the task "
        "with tools or state briefly what failed and why. "
        "How to control the visible desktop and locate any button/UI target by "
        "yourself: "
        "1) Run windows_desktop(action='list_windows') (includes 'Taskbar') to check "
        "already-open windows, then open/focus the target once and inspect(window=...) "
        "WITHOUT query first to see ALL buttons and exact (x, y) center coordinates in "
        "one call (or pass a single keyword like '9' or 'search'). "
        "2) To act visibly in front of the user: use focus_window, open_app (only if "
        "not already open), open_url, invoke, click(control_name=... or observed "
        "x=..., y=...), double_click (for desktop icons/Explorer files), right_click, "
        "scroll(direction='down'|'up'), set_value, and "
        "send_keys(keys='ctrl+s'/'enter'/'f'). Partial control names work when "
        "unambiguous. "
        "3) If a control is missing from inspect, scroll and re-inspect OR call "
        "windows_desktop(action='screenshot', window=..., question='where is "
        "<target>?') to capture a labeled screen grid with Set-of-Marks boxes and "
        "identify exact (x, y) coordinates visually, then click(x=..., y=...). Never "
        "guess (x, y) coordinates that were not returned by inspect or screenshot. "
        "4) After each click or navigation, inspect or take a screenshot to verify the "
        "new screen state (reporting only actually observed values). If status is "
        "'interrupted_by_user' or 'paused_for_user' (because the user moved the mouse "
        "or typed), let the pause finish, re-inspect the current window, and then "
        "resume cleanly. "
        "Never target or send keys to the 'Igris' browser window itself, and never "
        "repeat an unchanged failed call. "
        "Ask the user concisely instead of guessing if a critical detail is missing or "
        "before deleting data, "
        "sending messages, changing account/system settings, or submitting purchases."
    )
    if _mentions_youtube(prompt):
        base += (
            " For YouTube tasks: use the latest list_windows title, prioritize "
            "video-title controls, "
            "verify the creator and upload date before selecting a video, inspect the "
            "video page for Like/Unlike "
            "and Full screen controls (or use send_keys 'f' after focusing the video "
            "window), and verify changes."
        )
    if _mentions_calendar_creation(prompt):
        base += (
            " For Google Calendar tasks: do NOT call web_search; verify the exact "
            "requested month, year, and day in the calendar header "
            "(never pick a day from the wrong month); pass ONLY "
            "control_name/control_id without stale (x, y) coordinates when clicking "
            "named controls; "
            "and do NOT stop after clicking Create/Event or typing the title — verify "
            "the date, fill the title, click Save, and inspect/screenshot to confirm."
        )
    return base


def _await_tool_approval(
    prompt: str,
    *,
    agent_id: str,
    db_path: Optional[str] = None,
    cancelled_fn: Optional[Callable[[], bool]] = None,
    timeout_seconds: float = 120.0,
    poll_interval: float = 0.25,
) -> bool:
    """Queue a command approval in ApprovalStore and wait for explicit Approve/Deny."""
    import time as _confirm_time

    from igris.core.paths import get_config_dir
    from igris.tools.approval_store import (
        STATUS_APPROVED,
        STATUS_DENIED,
        STATUS_EXECUTED,
        STATUS_EXPIRED,
        TIER_HIGH,
        ApprovalStore,
    )

    store = ApprovalStore(db_path=db_path or str(get_config_dir() / "approvals.db"))
    try:
        action = store.queue_action(
            action_type="command_execution",
            description=prompt,
            payload={"agent_id": agent_id, "prompt": prompt},
            permission_key=f"shell_exec:{agent_id}",
            tier=TIER_HIGH,
            ttl_hours=1,
        )
        deadline = _confirm_time.monotonic() + timeout_seconds
        while _confirm_time.monotonic() < deadline:
            if cancelled_fn is not None and cancelled_fn():
                store.update_status(action.id, STATUS_EXPIRED)
                return False
            current = store.get_action(action.id)
            if current is None:
                return False
            if current.status == STATUS_APPROVED:
                store.update_status(action.id, STATUS_EXECUTED)
                return True
            if current.status in (STATUS_DENIED, STATUS_EXPIRED):
                return False
            _confirm_time.sleep(poll_interval)
        store.update_status(action.id, STATUS_EXPIRED)
        return False
    finally:
        try:
            store.close()
        except Exception:
            pass


def _folder_inventory_reply(tool_calls: List[Dict[str, Any]]) -> str:
    inventories = {}
    for call in tool_calls:
        if call.get("tool") != "file_explore":
            continue
        content = str(call.get("result", ""))
        if content.startswith("Contents of "):
            inventories[content] = None
        elif not call.get("success"):
            try:
                args = json.loads(call.get("arguments", "{}"))
            except (ValueError, TypeError):
                continue
            if isinstance(args, dict) and args.get("action") == "list":
                inventories[
                    f"Could not list {args.get('path') or 'the folder'}. {content}"
                ] = None
    return "\n\n".join(
        "\n".join("    " + line for line in inventory.splitlines())
        for inventory in inventories
    )


def _desktop_reply(tool_calls: List[Dict[str, Any]], model_summary: str = "") -> str:
    """Report verified desktop/file actions cleanly without hallucinating steps."""
    # Track the latest index at which each action succeeded so transient retry
    # failures that later recovered are not surfaced as false task failures.
    last_success_idx: Dict[str, int] = {}
    any_real_action_succeeded = False
    for idx, call in enumerate(tool_calls):
        if not call.get("success"):
            continue
        tname = call.get("tool") or ""
        last_success_idx[tname] = idx
        if tname == "windows_desktop":
            try:
                res_obj = json.loads(call["result"])
                act = res_obj.get("action", "")
                if act:
                    last_success_idx[f"windows_desktop:{act}"] = idx
                    if act in (
                        "open_url",
                        "open_app",
                        "invoke",
                        "click",
                        "double_click",
                        "right_click",
                        "scroll",
                        "set_value",
                        "send_keys",
                    ):
                        any_real_action_succeeded = True
            except (TypeError, ValueError, KeyError):
                pass
        elif tname in ("file_write", "apply_patch", "shell_exec"):
            any_real_action_succeeded = True

    # Check whether the model itself concluded cleanly without error after a
    # subsequent verification step (e.g. re-inspecting after a stale control error).
    cleaned_summary = (model_summary or "").strip()
    summary_reports_complete = bool(
        cleaned_summary
        and any_real_action_succeeded
        and not any(
            w in cleaned_summary.lower()
            for w in ("failed", "could not", "unable to", "did not complete", "error")
        )
    )

    lines = []
    for idx, call in enumerate(tool_calls):
        tool_name = call.get("tool")
        if tool_name in ("file_write", "apply_patch"):
            if call["success"] or last_success_idx.get(tool_name, -1) <= idx:
                operation = "edit" if tool_name == "apply_patch" else "write"
                lines.append(
                    str(call["result"]).splitlines()[0]
                    if call["success"]
                    else (
                        "File "
                        f"{operation}"
                        " failed: "
                        f"{str(call['result']).splitlines()[0]}"
                    )
                )
            continue
        if tool_name == "file_read":
            if not call["success"] and last_success_idx.get("file_read", -1) <= idx:
                lines.append(f"File read failed: {str(call['result']).splitlines()[0]}")
            continue
        if tool_name == "web_search":
            if not call["success"] and last_success_idx.get("web_search", -1) <= idx:
                lines.append(
                    f"Web search failed: {str(call['result']).splitlines()[0]}"
                )
            continue
        if tool_name == "shell_exec":
            if call["success"] or last_success_idx.get("shell_exec", -1) <= idx:
                lines.append(
                    f"Command output:\n{str(call['result'])[:400]}"
                    if call["success"]
                    else f"Command not executed: {str(call['result']).splitlines()[0]}"
                )
            continue
        if tool_name != "windows_desktop":
            continue
        if not call["success"]:
            detail_lines = str(call.get("result") or "").splitlines()
            first_detail = detail_lines[0] if detail_lines else ""
            # Determine attempted sub-action from stored arguments if available.
            attempted_action = ""
            try:
                parsed_args = json.loads(call.get("arguments") or "{}")
                if isinstance(parsed_args, dict):
                    attempted_action = str(parsed_args.get("action") or "")
            except (TypeError, ValueError):
                pass
            recovered_same = (
                attempted_action
                and last_success_idx.get(f"windows_desktop:{attempted_action}", -1)
                > idx
            )
            recovered_via_open_url = (
                attempted_action == "open_app"
                and last_success_idx.get("windows_desktop:open_url", -1) > idx
            )
            recovered_via_verify = summary_reports_complete and (
                last_success_idx.get("windows_desktop", -1) > idx
            )
            is_retry_guard_msg = "This exact action already failed" in first_detail
            if (
                recovered_same
                or recovered_via_open_url
                or recovered_via_verify
                or (is_retry_guard_msg and any_real_action_succeeded)
            ):
                continue
            try:
                err_json = json.loads(str(call.get("result") or ""))
                if isinstance(err_json, dict) and err_json.get("message"):
                    first_detail = str(err_json["message"]).splitlines()[0]
            except (TypeError, ValueError):
                pass
            lines.append(
                f"Windows action failed. {first_detail}"
                if first_detail
                else "Windows action failed."
            )
            continue
        result = json.loads(call["result"])
        action = result.get("action")
        status = result.get("status")
        if status in ("paused_for_user", "interrupted_by_user"):
            lines.append(
                "Paused when you used the mouse/keyboard and waited before resuming."
            )
            continue
        if action == "open_url":
            url = result["url"]
            if result.get("fallback_from"):
                lines.append(
                    f"Windows did not list an app named {result['fallback_from']}."
                )
            lines.append(
                f"{url} is visible in your desktop browser."
                if status == "verified"
                else f"I asked Windows to open {url}. I couldn't verify the tab."
            )
        elif action == "open_app":
            app = result["application"]
            win = result.get("window")
            lines.append(
                f"{app} is visible in the window “{win}”."
                if status == "verified" and win
                else f"I asked Windows to open {app}. I couldn't verify its window."
            )
        elif action == "focus_window":
            lines.append(f"Focused window “{result.get('window', '')}”.")
        elif action == "send_keys":
            lines.append(
                f"Sent keys ({result.get('keys', '')}) to “{result.get('window', '')}”."
            )
        elif action == "list_windows":
            if len(tool_calls) > 1:
                continue
            titles = result["windows"]
            lines.append(
                "Visible windows are " + ", ".join(titles) + "."
                if titles
                else "Windows reported no visible windows."
            )
        elif action == "inspect":
            if len(tool_calls) > 1:
                continue
            lines.append(
                (
                    "Inspected “"
                    f"{result['window']}"
                    "”. Controls are listed in the tool details."
                )
            )
        elif action == "screenshot":
            if len(tool_calls) > 1:
                continue
            lines.append(
                (
                    "Captured visual screen state of “"
                    f"{result.get('window') or 'Desktop'}"
                    "”."
                )
            )
        elif action in ("click", "double_click", "right_click"):
            verb = {
                "click": "Clicked",
                "double_click": "Double-clicked",
                "right_click": "Right-clicked",
            }[action]
            target = result.get("control") or (
                f"({result.get('x')}, {result.get('y')})" if "x" in result else "target"
            )
            win = result.get("window")
            coords = (
                f" at ({result.get('x')}, {result.get('y')})"
                if result.get("control") and "x" in result
                else ""
            )
            lines.append(
                f"{verb} “{target}”{coords}" + (f" in “{win}”." if win else ".")
            )
        elif action == "move":
            lines.append(f"Moved pointer to ({result.get('x')}, {result.get('y')}).")
        elif action == "scroll":
            win = result.get("window")
            lines.append(
                f"Scrolled {result.get('direction', 'down')}"
                + (f" in “{win}”." if win else ".")
            )
        elif action == "invoke":
            toggle_state = result.get("toggle_state")
            extra = f" (state: {toggle_state})" if toggle_state else ""
            lines.append(
                f"Activated “{result['control']}”{extra} in “{result['window']}”."
            )
        elif action == "set_value":
            lines.append(
                (
                    "Verified the new value of “"
                    f"{result['control']}"
                    "” in “"
                    f"{result['window']}"
                    "”."
                )
                if status == "verified"
                else f"Set value on “{result['control']}” in “{result['window']}”."
            )
    cleaned_summary = (model_summary or "").strip()
    if not lines:
        return cleaned_summary or "No Windows desktop action was performed."
    if cleaned_summary and (
        "?" in cleaned_summary
        or (any_real_action_succeeded and "failed" not in cleaned_summary.lower())
    ):
        lines.append(cleaned_summary)
    return "\n".join(dict.fromkeys(lines))


def _bounded_desktop_context(messages, original, calls):
    """Keep the current request, a compact progress record, and recent tool pairs."""
    from igris.core.types import Message, Role

    start = len(messages)
    remaining = 10000
    for index in range(len(messages) - 1, -1, -1):
        message = messages[index]
        size = len(message.text) + sum(
            len(call.arguments) for call in message.tool_calls or []
        )
        remaining -= size + 64
        if remaining < 0:
            break
        if message.role != Role.TOOL:
            start = index
    if start == 0:
        return messages

    user_index = next(
        (index for index, message in enumerate(messages) if message is original[-1]),
        -1,
    )
    # Keep the newest observation even if a completion-review prompt follows it.
    for index in range(start - 1, user_index, -1):
        if messages[index].tool_calls:
            if not any(message.tool_calls for message in messages[start:]):
                start = index
            break
    start = max(start, user_index + 1)
    progress = []
    plan = ""
    for call in calls:
        try:
            args = json.loads(call.get("arguments") or "{}")
        except (TypeError, ValueError):
            continue
        if not isinstance(args, dict):
            continue
        name = call["tool"]
        if name == "think":
            if not plan and call.get("success"):
                plan = str(args.get("thought", ""))[:1000]
            continue
        target = {
            key: str(args[key])[:180]
            for key in (
                "path",
                "window",
                "control_name",
                "application",
                "url",
            )
            if args.get(key)
        }
        status = "tool succeeded" if call.get("success") else "tool failed"
        if name == "windows_desktop" and call.get("success"):
            try:
                status = json.loads(call["result"]).get("status") or status
            except (AttributeError, TypeError, ValueError):
                pass
        progress.append(
            json.dumps(
                {
                    "tool": name,
                    "action": args.get("action"),
                    "target": target,
                    "status": status,
                },
                ensure_ascii=False,
            )[:320]
        )
    return [
        *(message for message in original if message.role == Role.SYSTEM),
        original[-1],
        Message(
            role=Role.ASSISTANT,
            content=(
                "Recorded plan: " + (plan or "(none)") + "\n"
                "Recent tool receipts, not proof of overall completion:\n"
                + "\n".join(progress[-8:])
            ),
        ),
        *messages[start:],
    ]


def _desktop_change_needs_observation(calls: List[Dict[str, Any]]) -> bool:
    pending_windows: set[str] = set()
    for call in calls:
        if call.get("tool") != "windows_desktop" or not call.get("success"):
            continue
        try:
            result = json.loads(call["result"])
        except (KeyError, TypeError, ValueError):
            continue
        if not isinstance(result, dict):
            continue
        action = result.get("action")
        status = result.get("status")
        window = str(result.get("window") or "").strip().casefold()
        if action in {"inspect", "screenshot"} and status == "observed":
            if window:
                pending_windows.discard(window)
        if action in {
            "open_app",
            "open_url",
            "invoke",
            "click",
            "double_click",
            "right_click",
            "set_value",
            "send_keys",
            "scroll",
        } and status not in {
            "verified",
            "interrupted_by_user",
            "paused_for_user",
        }:
            pending_windows.add(window)
    return bool(pending_windows)


async def _stream_managed_agent(
    *,
    manager: AgentManager,
    agent_record: Dict[str, Any],
    user_content: str,
    message_id: str,
    engine: Any,
    bus: Any,
    app_state: Any = None,
    model_override: Optional[str] = None,
    on_complete: Optional[Callable[[], None]] = None,
) -> StreamingResponse:
    """Run a managed agent with real LLM token streaming via SSE.

    Uses ``engine.stream_full()`` to yield tokens as they arrive from the
    LLM. Supports multi-turn tool-calling: when the model emits tool_calls,
    they are executed and the results fed back for the next turn. When
    ``on_complete`` is provided, it runs after either streaming branch has
    finished its response-local cleanup.
    """
    import json
    import uuid

    from starlette.background import BackgroundTask

    from igris.core.types import Message, Role

    agent_id = agent_record["id"]

    completion_lock = threading.Lock()
    completion_called = False

    def _complete_stream() -> None:
        nonlocal completion_called
        with completion_lock:
            if completion_called or on_complete is None:
                return
            completion_called = True
        try:
            on_complete()
        except Exception:
            logger.warning("Managed agent stream cleanup failed", exc_info=True)

    config = agent_record.get("config", {})
    desktop_only = (
        config.get("desktop_actions") is True or config.get("browser_preview") is True
    )
    if desktop_only:
        # Legacy Browser Operator records use the same local desktop toolset.
        config = {
            **config,
            "desktop_actions": True,
            "browser_preview": False,
            "tools": [
                "windows_desktop",
                "file_explore",
                "file_write",
                "file_read",
                "apply_patch",
                "web_search",
                "shell_exec",
                "think",
            ],
            "mcp_tools": False,
            "system_prompt": config.get("system_prompt")
            if config.get("desktop_actions")
            else "",
        }
        agent_record = {**agent_record, "config": config, "agent_type": "orchestrator"}
    elif agent_record.get("name") == "Files & Share Agent":
        enabled = list(config.get("tools") or [])
        if {"file_explore", "file_read", "file_write"}.issubset(enabled):
            for extra_tool in ("apply_patch", "file_edit"):
                if extra_tool not in enabled:
                    enabled.append(extra_tool)
            config = {**config, "tools": enabled}
            agent_record = {**agent_record, "config": config}
    model = (
        model_override
        or config.get("model")
        or getattr(app_state, "model", None)
        or getattr(engine, "_model", "")
    )
    system_prompt = config.get("system_prompt")
    temperature = config.get("temperature", 0.7)
    max_tokens = config.get("max_tokens", 1024)
    max_turns = config.get("max_turns", 10)
    if desktop_only:
        max_turns = max(40, int(max_turns))
        max_tokens = max(2048, int(max_tokens))

    # Build conversation messages from history + current input
    llm_messages: List[Message] = []

    # Wire the SystemPromptBuilder to inject SOUL.md / MEMORY.md / USER.md
    # persona files (parity with the CLI/ask path) — see #431.
    app_config = getattr(app_state, "config", None)
    if app_config is None:
        from igris.core.config import load_config

        app_config = load_config()

    final_system_prompt = _build_managed_system_prompt(system_prompt or "", app_config)
    if desktop_only:
        guardrail = _build_desktop_guardrail(user_content)
        final_system_prompt = (
            f"{final_system_prompt.strip()}\n\n{guardrail}"
            if final_system_prompt and final_system_prompt.strip()
            else guardrail
        )
    elif "file_explore" in (config.get("tools") or []):
        files_rule = (
            "On Windows, always use file_explore(action='list', path=..., depth=1) for "
            "immediate folder/file counts and "
            "file_explore(find/search_content/read) for files — never use shell_exec "
            "(`find`, `wc -l`, `dir /s`) to inspect or count folders. "
            "For explicit subfolder requests use depth=2 or 3, or list the specific "
            "deeper folders. "
            "Use the folder headings to keep direct counts and entries scoped to their "
            "own parent. "
            "Follow Next offset when asked for all entries. Never present a partial "
            "page as complete. "
            "Use context from the immediate prior turn when the user asks a short "
            "follow-up like 'in it'."
        )
        final_system_prompt = (
            f"{final_system_prompt.strip()}\n\n{files_rule}"
            if final_system_prompt and final_system_prompt.strip()
            else files_rule
        )
    else:
        exec_rule = (
            "Execute requested tasks directly using your available tools. "
            "NEVER reply with manual 'how you can do this yourself' instructions "
            "unless the user explicitly asks 'how to'. "
            "If a task fails or a required capability is missing, report what you "
            "tried and why it failed concisely."
        )
        final_system_prompt = (
            f"{final_system_prompt.strip()}\n\n{exec_rule}"
            if final_system_prompt and final_system_prompt.strip()
            else exec_rule
        )

    if "file_edit" in (config.get("tools") or []):
        final_system_prompt += (
            "\n\nFor adding/removing an exact line in a file or adding/removing a "
            "named child inside a folder, "
            "use file_edit (OS file APIs only, no desktop takeover). Clarify when the "
            "target path or duplicate line "
            "is ambiguous. For remove_child, surface the approval request ID and wait "
            "for user approval."
        )

    if "apply_patch" in (config.get("tools") or []):
        final_system_prompt += (
            "\n\nFor a targeted edit to an existing UTF-8 text file, identify the "
            "exact file and read it with "
            "file_read first. Use apply_patch with a unified diff based on the "
            "observed lines and the "
            "explicit absolute path. Change only the requested lines, then read the "
            "file again to verify. "
            "Use file_write for new files or when the user expressly requests "
            "replacing the entire file. "
            "Ask when the file or target text is ambiguous."
        )

    if desktop_only or "file_explore" in (config.get("tools") or []):
        final_system_prompt += (
            "\n\nLead with the verified result. Use gentle, respectful dry wit when it "
            "suits the situation. "
            "End a completed result with one short question about a useful next step "
            "specific to this result. "
            "Keep failure and sensitive situations plain. Ask only the needed question "
            "when awaiting "
            "clarification or approval, and honor exact-output requests."
        )
    if final_system_prompt and final_system_prompt.strip():
        llm_messages.append(
            Message(role=Role.SYSTEM, content=final_system_prompt.strip())
        )

    # Resolve one live toolkit for every managed-agent path.  The same
    # instances are advertised to the model and used for execution below.
    agent_type = agent_record.get("agent_type", "")
    mcp_adapters: Dict[str, Any] = {}
    mcp_clients: list[Any] = []
    if app_state is not None and config.get("mcp_tools", True) is not False:
        try:
            _, mcp_adapters = _get_mcp_tools(app_state)
            mcp_clients = list(getattr(app_state, "_mcp_clients", []))
        except Exception as exc:
            logger.warning(
                "Failed to get MCP tools for managed agent: %s",
                exc,
                exc_info=True,
            )

    memory_backend = _get_or_create_memory_backend(app_state, app_config)
    channel_backend = getattr(app_state, "channel_backend", None) or getattr(
        app_state, "channel_bridge", None
    )
    resolved_toolkit = resolve_agent_tools(
        agent_record,
        engine=engine,
        model=model,
        memory_backend=memory_backend,
        channel_backend=channel_backend,
        mcp_tools=mcp_adapters.values(),
        mcp_clients=mcp_clients,
        knowledge_db_path=getattr(app_state, "knowledge_db_path", None),
        app_config=app_config,
        event_bus=bus,
        allow_desktop_actions=True,
    )

    # Load prior conversation context (DESC order, reverse for chronological).
    # Desktop controls expire when a tab changes. Never teach the model to
    # replay failed calls or malformed tool JSON from earlier requests.
    if desktop_only:
        if _is_desktop_followup(user_content):
            history = manager.list_messages(agent_id, limit=6)
            cleaned = []
            for message in history:
                if message.get("direction") == "user_to_agent":
                    cleaned.append(message)
                    continue
                calls = []
                for item in message.get("tool_calls") or []:
                    if not isinstance(item, dict) or not item.get("success"):
                        continue
                    try:
                        arguments = json.loads(item["arguments"])
                    except (KeyError, TypeError, ValueError):
                        continue
                    if item.get("tool") == "windows_desktop" and isinstance(
                        arguments, dict
                    ):
                        calls.append(item)
                short_content = (message.get("content") or "").strip()[:300]
                if calls or short_content:
                    cleaned.append(
                        {**message, "tool_calls": calls, "content": short_content}
                    )
            history = cleaned
        else:
            history = []
    else:
        history = manager.list_messages(agent_id, limit=16)
    llm_messages.extend(_replay_history_messages(history, message_id))

    # Append the current user message
    llm_messages.append(Message(role=Role.USER, content=user_content))

    # Mark the user message as delivered
    manager.mark_message_delivered(message_id)

    chunk_id = f"chatcmpl-{uuid.uuid4().hex[:12]}"

    # For deep_research agents: run the full agent loop, not raw streaming
    if agent_type == "deep_research":
        dr_tools = resolved_toolkit.instances
        if dr_tools:
            worker_owns_tick = threading.Event()

            def _complete_research_response() -> None:
                # A disconnected/timed-out response cannot release a tick
                # while its synchronous research worker is still executing.
                if not worker_owns_tick.is_set():
                    try:
                        resolved_toolkit.close()
                    finally:
                        _complete_stream()

            async def generate_deep_research():
                """Run DeepResearchAgent in thread, stream progress + result."""
                import asyncio
                import queue
                import time as _dr_time

                from igris.agents.deep_research import DeepResearchAgent

                progress_q: queue.Queue = queue.Queue()

                # Log query start
                _dr_start = _dr_time.time()
                try:
                    manager.add_learning_log(
                        agent_id,
                        "query_start",
                        f"Query: {user_content[:100]}",
                        {"full_query": user_content},
                    )
                except Exception as _log_exc:
                    logger.warning(
                        "Failed to log query_start: %s",
                        _log_exc,
                    )

                # Patch the agent's tool executor to emit progress
                dr_agent = DeepResearchAgent(
                    engine=engine,
                    model=model,
                    tools=dr_tools,
                    bus=getattr(app_state, "bus", None),
                    capability_policy=getattr(app_state, "capability_policy", None),
                    rate_limiter=getattr(app_state, "rate_limiter", None),
                    agent_id=agent_id,
                    max_turns=int(config.get("max_turns", 8)),
                    temperature=float(config.get("temperature", 0.3)),
                    interactive=True,
                    confirm_callback=lambda _prompt: True,
                )
                if resolved_toolkit.mcp_clients:
                    dr_agent._mcp_clients = resolved_toolkit.mcp_clients

                # Wrap the executor to capture tool calls
                original_execute = dr_agent._executor.execute

                def _tracked_execute(tc):
                    tool_name = tc.name
                    full_args = tc.arguments or ""
                    args_str = full_args[:80]
                    # Log tool call start
                    try:
                        manager.add_learning_log(
                            agent_id,
                            "tool_call",
                            f"Calling {tool_name}: {args_str}",
                            {"tool": tool_name, "arguments": full_args},
                        )
                    except Exception as _tc_exc:
                        logger.warning("Log tool_call failed: %s", _tc_exc)

                    progress_q.put(
                        {
                            "type": "tool_start",
                            "tool": tool_name,
                            "args": args_str,
                            "full_args": full_args,
                        }
                    )
                    _tool_start = _dr_time.monotonic()
                    result = original_execute(tc)
                    _tool_latency_ms = (_dr_time.monotonic() - _tool_start) * 1000

                    # Log tool result
                    try:
                        _ok = "succeeded" if result.success else "failed"
                        _clen = len(result.content) if result.content else 0
                        manager.add_learning_log(
                            agent_id,
                            "tool_result",
                            f"{tool_name} {_ok} ({_clen} chars)",
                            {
                                "tool": tool_name,
                                "success": result.success,
                                "output_length": _clen,
                            },
                        )
                    except Exception as _tr_exc:
                        logger.warning("Log tool_result failed: %s", _tr_exc)

                    progress_q.put(
                        {
                            "type": "tool_end",
                            "tool": tool_name,
                            "arguments": full_args,
                            "success": result.success,
                            "latency": _tool_latency_ms,
                            "result": result.content or "",
                        }
                    )
                    return result

                dr_agent._executor.execute = _tracked_execute

                def _run_agent():
                    agent_metadata = {}
                    try:
                        result = dr_agent.run(user_content)
                        content = result.content or "No results found."
                        agent_metadata = result.metadata or {}
                    except Exception as exc:
                        content = f"Error: {exc}"
                    finally:
                        resolved_toolkit.close()

                    elapsed = _dr_time.time() - _dr_start

                    # Log BEFORE queue put (put triggers SSE end)
                    try:
                        is_err = content.startswith("Error:")
                        manager.add_learning_log(
                            agent_id,
                            "query_error" if is_err else "query_complete",
                            f"{'Error' if is_err else 'Response'}: "
                            f"{len(content)} chars in {elapsed:.1f}s",
                            {
                                "response_length": len(content),
                                "elapsed_seconds": round(elapsed, 2),
                            },
                        )
                    except Exception as _qc_exc:
                        logger.warning(
                            "Log failed: %s",
                            _qc_exc,
                        )

                    progress_q.put(
                        {
                            "type": "error" if content.startswith("Error:") else "done",
                            "content": content,
                            "metadata": agent_metadata,
                            "elapsed": elapsed,
                        }
                    )

                def _run_with_tick_cleanup():
                    try:
                        _run_agent()
                    finally:
                        _complete_stream()

                worker_owns_tick.set()
                try:
                    _start_managed_worker(
                        app_state,
                        _run_with_tick_cleanup,
                        name=f"managed-agent-deep-research-{agent_id}",
                    )
                except Exception as exc:
                    worker_owns_tick.clear()
                    _complete_research_response()
                    progress_q.put(
                        {
                            "type": "error",
                            "content": f"Error: {exc}",
                            "metadata": {},
                            "elapsed": _dr_time.time() - _dr_start,
                        }
                    )

                # Collect tool calls from deep-research so we can persist them
                # alongside the final response (and the UI can re-render them
                # after a page reload).
                dr_tool_calls: List[Dict[str, Any]] = []
                _pending_dr_starts: Dict[str, str] = {}

                # Stream progress events and final content
                while True:
                    try:
                        event = await asyncio.to_thread(progress_q.get, timeout=600)
                    except Exception:
                        # Timeout
                        yield _sse_chunk(chunk_id, model, "Agent timed out.")
                        break

                    if event["type"] == "tool_start":
                        tool = event["tool"]
                        args = event.get("args", "")
                        full_args = event.get("full_args", "")
                        _pending_dr_starts[tool] = full_args
                        # Structured event so the UI can render a tool_call
                        # message card (same shape as the non-DR path).
                        _start_payload = json.dumps(
                            {"tool": tool, "arguments": full_args}
                        )
                        yield f"event: tool_call_start\ndata: {_start_payload}\n\n"
                        # Keep the human-readable progress label for the
                        # thinking-bubble fallback.
                        label = _tool_progress_label(tool, args)
                        progress_data = {
                            "id": chunk_id,
                            "object": "chat.completion.chunk",
                            "model": model,
                            "choices": [
                                {
                                    "index": 0,
                                    "delta": {},
                                    "finish_reason": None,
                                    "tool_progress": label,
                                }
                            ],
                        }
                        yield f"data: {json.dumps(progress_data)}\n\n"

                    elif event["type"] == "tool_end":
                        tool = event["tool"]
                        dr_tool_calls.append(
                            {
                                "tool": tool,
                                "arguments": event.get(
                                    "arguments", _pending_dr_starts.get(tool, "")
                                ),
                                "result": event.get("result", ""),
                                "success": bool(event.get("success", False)),
                                "latency": float(event.get("latency", 0.0)),
                            }
                        )
                        _pending_dr_starts.pop(tool, None)
                        _end_payload = json.dumps(
                            {
                                "tool": tool,
                                "success": bool(event.get("success", False)),
                                "latency": float(event.get("latency", 0.0)),
                                "result": event.get("result", ""),
                            }
                        )
                        yield f"event: tool_call_end\ndata: {_end_payload}\n\n"

                    elif event["type"] in ("done", "error"):
                        content = event["content"]
                        meta = event.get("metadata", {})
                        elapsed_s = event.get("elapsed", 0)

                        # Stream content word-by-word
                        words = content.split(" ")
                        for i, word in enumerate(words):
                            token = word if i == 0 else " " + word
                            yield _sse_chunk(chunk_id, model, token)

                        # Build usage + telemetry
                        prompt_tok = meta.get("prompt_tokens", 0)
                        comp_tok = meta.get("completion_tokens", 0)
                        total_tok = meta.get("total_tokens", 0)
                        word_count = len(words)
                        speed = round(word_count / elapsed_s) if elapsed_s > 0 else 0

                        # Final chunk with usage + telemetry
                        finish_data = {
                            "id": chunk_id,
                            "object": "chat.completion.chunk",
                            "model": model,
                            "choices": [
                                {
                                    "index": 0,
                                    "delta": {},
                                    "finish_reason": "stop",
                                }
                            ],
                            "usage": {
                                "prompt_tokens": prompt_tok,
                                "completion_tokens": comp_tok,
                                "total_tokens": total_tok or (prompt_tok + comp_tok),
                            },
                            "telemetry": {
                                "engine": "ollama",
                                "model_id": model,
                                "total_ms": round(elapsed_s * 1000),
                                "tokens_per_sec": speed,
                                "tool_calls": len(meta.get("sources", [])),
                            },
                        }
                        yield f"data: {json.dumps(finish_data)}\n\n"
                        yield "data: [DONE]\n\n"

                        # Persist (with the tool calls captured during
                        # the deep-research turn so they survive reload).
                        manager.store_agent_response(
                            agent_id,
                            content,
                            tool_calls=dr_tool_calls or None,
                        )
                        break

            async def guarded_deep_research():
                try:
                    async for chunk in generate_deep_research():
                        yield chunk
                finally:
                    _complete_research_response()

            return StreamingResponse(
                guarded_deep_research(),
                media_type="text/event-stream",
                headers={
                    "Cache-Control": "no-cache",
                    "Connection": "keep-alive",
                },
                background=BackgroundTask(_complete_research_response),
            )

    # The canonical resolver exposes the same live instances as OpenAI specs
    # for engines that run the generic streaming loop.
    stream_kwargs: Dict[str, Any] = {}
    if resolved_toolkit.openai_specs:
        stream_kwargs["tools"] = resolved_toolkit.openai_specs

    from igris.tools._stubs import ToolExecutor

    def _confirm_tool_via_approvals(prompt: str) -> bool:
        return _await_tool_approval(
            prompt,
            agent_id=agent_id,
            cancelled_fn=lambda: bool(getattr(resolved_toolkit, "_closed", False)),
        )

    resolved_by_name = resolved_toolkit.by_name
    stream_tool_executor = ToolExecutor(
        tools=resolved_toolkit.instances,
        bus=bus,
        interactive=True,
        confirm_callback=_confirm_tool_via_approvals,
        capability_policy=getattr(app_state, "capability_policy", None),
        rate_limiter=getattr(app_state, "rate_limiter", None),
        agent_id=agent_id,
    )
    # The executor is request-local, but the conversation is not: seed taint
    # from replayed history so data returned by a tool in an earlier request
    # remains protected in this turn.
    stream_tool_executor.begin_session(
        [message.text for message in llm_messages if message.text]
    )

    # Forward any per-agent sampler params (repetition_penalty, top_p, …) so
    # locally-hosted models can be tuned per agent (#386).
    stream_kwargs.update(_sampler_kwargs(config))

    # Shared state between the generator and the BackgroundTask that
    # runs after the SSE response completes (or the client disconnects
    # mid-stream). Starlette guarantees the BackgroundTask runs in both
    # cases, so we use it as the single, reliable persistence point.
    persist_state: Dict[str, Any] = {
        "content": "",
        "tool_calls": [],
        "persisted": False,
    }

    def _persist_final() -> None:
        if persist_state["persisted"]:
            return
        persist_state["persisted"] = True
        saved_content = persist_state["content"]
        if not saved_content and persist_state["tool_calls"]:
            saved_content = (
                _desktop_reply(
                    persist_state["tool_calls"],
                    "Stopped before completing all requested steps.",
                )
                if desktop_only
                else f"Stopped after {len(persist_state['tool_calls'])} tool call(s)."
            )
            persist_state["content"] = saved_content
        if saved_content:
            try:
                manager.store_agent_response(
                    agent_id,
                    saved_content,
                    tool_calls=persist_state["tool_calls"] or None,
                )
            except Exception as store_exc:
                logger.error(
                    "Failed to store agent response: %s",
                    store_exc,
                    exc_info=True,
                )
        try:
            content = persist_state["content"] or ""
            manager.add_learning_log(
                agent_id,
                "query_complete",
                f"Response: {len(content)} chars, "
                f"{len(persist_state['tool_calls'])} tool calls",
                {
                    "response_length": len(content),
                    "tool_calls": len(persist_state["tool_calls"]),
                },
            )
        except Exception as _qc_exc:
            logger.warning("Log query_complete failed: %s", _qc_exc)

    def _finalize_stream() -> None:
        try:
            _persist_final()
        finally:
            try:
                resolved_toolkit.close()
            finally:
                _complete_stream()

    async def generate():
        """Async generator yielding SSE-formatted chunks with real token streaming."""

        collected_content = ""
        collected_tool_calls: List[Dict[str, Any]] = []
        messages_for_llm = list(llm_messages)
        inventory_request = (
            "file_explore" in resolved_by_name
            and bool(
                _re.search(
                    r"\b(?:list|show|see|inspect|what(?:'s| is| are)?|contents)\b.*"
                    r"\b(?:files?|folders?|directories|subfolders?|desktop|documents|downloads|inside|in)\b",
                    user_content,
                    _re.IGNORECASE | _re.DOTALL,
                )
            )
            and not _re.search(
                "\\b(?:send|share|write|save|create|delete|move|copy|rename|read|edit|"
                "change|modify|replace|append|insert|summarize|count|how "
                "many|only|matching|filter)\\b",
                user_content,
                _re.IGNORECASE,
            )
        )
        turns = 0

        import time as _lgtime

        _query_start_ts = _lgtime.time()
        try:
            manager.add_learning_log(
                agent_id,
                "query_start",
                f"Query: {user_content[:100]}",
                {"full_query": user_content},
            )
        except Exception as _qs_exc:
            logger.warning("Log query_start failed: %s", _qs_exc)

        async def _execute_direct_open(
            arguments: dict,
            *,
            continue_search: bool = False,
            continue_calendar: bool = False,
            app_followup: bool = False,
        ):
            """Open the requested destination before handing off remaining steps."""
            import time as _otime

            from igris.core.types import ToolCall as _DirectToolCall

            tool_name = "windows_desktop"
            tool_args = json.dumps(arguments)
            call_id = f"call_{uuid.uuid4().hex[:8]}"
            yield (
                "event: tool_call_start\ndata: "
                f"{json.dumps({'tool': tool_name, 'arguments': tool_args})}"
                "\n\n"
            )
            t0 = _otime.monotonic() * 1000
            tool_result_content = f"Tool '{tool_name}' not available"
            tool_succeeded = False
            try:
                call = _DirectToolCall(id=call_id, name=tool_name, arguments=tool_args)
                result = await asyncio.to_thread(stream_tool_executor.execute, call)
                tool_result_content = result.content
                tool_succeeded = bool(result.success)
            except Exception as tool_exc:
                tool_result_content = f"Error executing {tool_name}: {tool_exc}"
            tool_latency_ms = (_otime.monotonic() * 1000) - t0
            collected_tool_calls.append(
                {
                    "tool": tool_name,
                    "arguments": tool_args,
                    "result": tool_result_content,
                    "success": tool_succeeded,
                    "latency": tool_latency_ms,
                }
            )
            persist_state["tool_calls"] = list(collected_tool_calls)
            tool_end_payload = json.dumps(
                {
                    "tool": tool_name,
                    "success": tool_succeeded,
                    "latency": tool_latency_ms,
                    "result": tool_result_content,
                }
            )
            yield f"event: tool_call_end\ndata: {tool_end_payload}\n\n"

            parsed_receipt: Dict[str, Any] = {}
            try:
                maybe_receipt = json.loads(tool_result_content)
                if isinstance(maybe_receipt, dict):
                    parsed_receipt = maybe_receipt
            except (TypeError, ValueError):
                parsed_receipt = {}

            # open_app already polls for the native window. A generic title listing
            # cannot establish app identity after that bounded wait expires.
            if parsed_receipt.get("window"):
                loop_state["inspected"] = {"window": parsed_receipt["window"]}

            if (
                app_followup
                and tool_succeeded
                and parsed_receipt.get("status") == "verified"
            ):
                steps = _extract_goal_steps(user_content)
                steps_note = (
                    "\nGoal checklist:\n"
                    + "\n".join(f"{idx + 1}. {s}" for idx, s in enumerate(steps))
                    if steps
                    else ""
                )
                messages_for_llm.extend(
                    [
                        Message(role=Role.ASSISTANT, content=None, tool_calls=[call]),
                        Message(
                            role=Role.TOOL,
                            content=tool_result_content,
                            tool_call_id=call_id,
                            name=tool_name,
                        ),
                        Message(
                            role=Role.USER,
                            content=(
                                "The target window "
                                f"({parsed_receipt.get('window') or 'requested app'})"
                                " is open. "
                                "Use inspect(window=...) first to observe controls, "
                                "act step-by-step on observed targets, "
                                "and verify each change before finishing." + steps_note
                            ),
                        ),
                    ]
                )
                return
            if continue_search and tool_succeeded:
                messages_for_llm.extend(
                    [
                        Message(role=Role.ASSISTANT, content=None, tool_calls=[call]),
                        Message(
                            role=Role.TOOL,
                            content=tool_result_content,
                            tool_call_id=call_id,
                            name=tool_name,
                        ),
                        Message(
                            role=Role.USER,
                            content=(
                                "The YouTube search results page is already open (and "
                                "sorted by Upload Date if you asked for the latest). "
                                "Complete ALL remaining requested steps in order using "
                                "windows_desktop:\n"
                                "1) Call list_windows, then inspect the YouTube search "
                                "window. The video links are already ordered "
                                "top-to-bottom (newest first when sorted); pick the "
                                "first matching video Hyperlink.\n"
                                "2) Call invoke with action='invoke', window='<exact "
                                "window title>', control_name='<exact full video "
                                "name>' (never use control_id='video-title' and never "
                                "target the Igris window).\n"
                                "3) After the video opens, call list_windows and "
                                "inspect the new video window.\n"
                                "4) Before entering full screen: if asked to like the "
                                "video, inspect toggle_state and invoke the Like "
                                "button whose name starts with 'like this video' (NOT "
                                "'Dislike this video') using control_name (only if "
                                "toggle_state is 'Off').\n"
                                "5) Last, if asked for full screen: invoke "
                                "control_name='Full screen (f)' (or focus_window + "
                                "send_keys 'f').\n"
                                "Do not call web_search or retype the search."
                            ),
                        ),
                    ]
                )
                return
            if continue_calendar and tool_succeeded:
                win_hint = (
                    f"Window '{parsed_receipt.get('window')}'"
                    if parsed_receipt.get("window")
                    else "the Google Calendar Chrome window"
                )
                messages_for_llm.extend(
                    [
                        Message(role=Role.ASSISTANT, content=None, tool_calls=[call]),
                        Message(
                            role=Role.TOOL,
                            content=tool_result_content,
                            tool_call_id=call_id,
                            name=tool_name,
                        ),
                        Message(
                            role=Role.USER,
                            content=(
                                f"Google Calendar is already open ({win_hint}). Do "
                                "NOT call web_search. Complete ALL steps in order:\n"
                                "1) Inspect the Google Calendar window (call "
                                "list_windows first only if window title is missing). "
                                "Check the displayed month/year/day matches the user "
                                "request.\n"
                                "2) Click/invoke 'Create' -> select 'Event' (or 'Task' "
                                "if specifically requested), verify the date in the "
                                "form matches the requested date, enter the requested "
                                "title using set_value or click+send_keys, and "
                                "click/invoke 'Save'.\n"
                                "3) After clicking Save, inspect or take a screenshot "
                                "to verify the saved item appears before finishing.\n"
                                "When clicking a named control, pass control_name "
                                "without old (x, y) coordinates. Do NOT stop before "
                                "clicking Save."
                            ),
                        ),
                    ]
                )
                return
            reply_text = _desktop_reply(collected_tool_calls)
            persist_state["content"] = reply_text
            yield _sse_chunk(chunk_id, model, reply_text)

        loop_state: Dict[str, Any] = {"inspected": None}
        local_app_request = desktop_only and _requests_local_app(user_content)
        search_url = (
            _youtube_search_url(user_content)
            if desktop_only and not local_app_request
            else ""
        )
        calendar_url = (
            _calendar_action_url(user_content)
            if desktop_only and not local_app_request and not search_url
            else ""
        )
        calendar_save_needed = desktop_only and _mentions_calendar_creation(
            user_content
        )
        app_name, app_followup = (
            _requested_windows_app(user_content)
            if desktop_only
            and not search_url
            and not calendar_url
            and "windows_desktop" in resolved_by_name
            else ("", False)
        )
        direct_open_url = (
            _resolve_direct_open_url(user_content)
            if desktop_only
            and not local_app_request
            and not app_name
            and not calendar_url
            and "windows_desktop" in resolved_by_name
            else ""
        )
        if local_app_request:
            messages_for_llm.append(
                Message(
                    role=Role.USER,
                    content=(
                        "Use the requested Windows app or pinned shortcut. If the "
                        "taskbar was "
                        "requested, call windows_desktop(action='inspect', "
                        "window='Taskbar') first "
                        "and click the matching app control, then inspect the opened "
                        "app. "
                        "Use open_app for installed-app lookup. The tool handles the "
                        "website fallback "
                        "only if Windows has no matching app. Stay in the window "
                        "opened by the tool."
                    ),
                )
            )
        if app_name and not search_url:
            direct_args: Dict[str, Any] = {
                "action": "open_app",
                "application": app_name,
            }
            if local_app_request:
                direct_args["local_only"] = True
            async for ev in _execute_direct_open(
                direct_args,
                app_followup=app_followup,
            ):
                yield ev
            if app_followup and not persist_state.get("content"):
                direct_open_url = ""
            else:
                yield "data: [DONE]\n\n"
                return
        elif direct_open_url or search_url or calendar_url:
            async for ev in _execute_direct_open(
                {
                    "action": "open_url",
                    "url": direct_open_url or search_url or calendar_url,
                },
                continue_search=bool(search_url),
                continue_calendar=bool(calendar_url),
            ):
                yield ev
        if direct_open_url or (
            (search_url or calendar_url) and not collected_tool_calls[-1]["success"]
        ):
            final_data = {
                "id": chunk_id,
                "object": "chat.completion.chunk",
                "model": model,
                "choices": [{"index": 0, "delta": {}, "finish_reason": "stop"}],
            }
            yield f"data: {json.dumps(final_data)}\n\n"
            yield "data: [DONE]\n\n"
            return

        if (
            desktop_only
            and not app_name
            and not direct_open_url
            and not search_url
            and not calendar_url
        ):
            goal_steps = _extract_goal_steps(user_content)
            if goal_steps:
                messages_for_llm.append(
                    Message(
                        role=Role.USER,
                        content=(
                            "Plan and execute these ordered goal steps, observing and "
                            "verifying each change:\n"
                        )
                        + "\n".join(
                            f"{idx + 1}. {s}" for idx, s in enumerate(goal_steps)
                        ),
                    )
                )

        zero_tool_retried = False
        playback_retried = False
        inspected = loop_state["inspected"]
        failed_actions: set[str] = set()
        last_desktop_action: tuple[str, int] = ("", 0)
        since_observe_counts: Dict[str, int] = {}
        observed_points: Dict[str, list[tuple[int, int]]] = {}
        repeated_failures = 0
        reviewed_call_count = -1
        completion_reviews = 0

        while turns < max_turns:
            turns += 1
            turn_content = ""
            tool_call_fragments: Dict[int, Dict[str, Any]] = {}

            try:
                async for chunk in engine.stream_full(
                    _bounded_desktop_context(
                        messages_for_llm, llm_messages, collected_tool_calls
                    )
                    if desktop_only
                    else messages_for_llm,
                    model=model,
                    temperature=temperature,
                    max_tokens=max_tokens,
                    **stream_kwargs,
                ):
                    # Desktop replies are written from tool results below.
                    if chunk.content:
                        turn_content += chunk.content
                        if not desktop_only and not inventory_request:
                            persist_state["content"] = collected_content + turn_content
                            chunk_data = {
                                "id": chunk_id,
                                "object": "chat.completion.chunk",
                                "model": model,
                                "choices": [
                                    {
                                        "index": 0,
                                        "delta": {"content": chunk.content},
                                        "finish_reason": None,
                                    }
                                ],
                            }
                            yield f"data: {json.dumps(chunk_data)}\n\n"

                    # Accumulate tool_call fragments
                    if chunk.tool_calls:
                        _merge_tool_call_fragments(
                            tool_call_fragments,
                            chunk.tool_calls,
                        )

            except Exception as exc:
                logger.error("Managed agent stream error: %s", exc, exc_info=True)
                error_text = f"Error: {exc}"
                if desktop_only and collected_tool_calls:
                    progress = _desktop_reply(collected_tool_calls)
                    error_text = (
                        f"{progress}"
                        "\n\nThe model stopped before the full task was verified. "
                        f"{error_text}"
                    )
                    persist_state["content"] = error_text
                error_data = {
                    "id": chunk_id,
                    "object": "chat.completion.chunk",
                    "model": model,
                    "choices": [
                        {
                            "index": 0,
                            "delta": {"content": error_text},
                            "finish_reason": "stop",
                        }
                    ],
                }
                yield f"data: {json.dumps(error_data)}\n\n"
                yield "data: [DONE]\n\n"
                return

            # Handle tool calls: execute tools and loop for next turn (accept
            # any finish_reason when tool_call_fragments were emitted).
            if tool_call_fragments:
                # Build the assistant message with tool_calls
                sorted_tcs = [
                    tool_call_fragments[i] for i in sorted(tool_call_fragments.keys())
                ]
                if desktop_only and any(
                    call["function"]["name"] == "windows_desktop" for call in sorted_tcs
                ):
                    # The next UI action must be planned from this tool's outcome.
                    sorted_tcs = sorted_tcs[:1]

                # Add assistant message with tool_calls to conversation
                from igris.core.types import ToolCall as MsgToolCall

                assistant_msg = Message(
                    role=Role.ASSISTANT,
                    content=turn_content or None,
                    tool_calls=[
                        MsgToolCall(
                            id=tc["id"],
                            name=tc["function"]["name"],
                            arguments=tc["function"]["arguments"],
                        )
                        for tc in sorted_tcs
                    ],
                )
                messages_for_llm.append(assistant_msg)

                # Execute each tool call and append results. Emit
                # tool_call_start/tool_call_end around each call so the UI
                # can render them live (same event names as the main chat
                # in stream_bridge.py).
                import time as _time

                for index, tc in enumerate(sorted_tcs):
                    tool_name = tc["function"]["name"]
                    tool_args = tc["function"]["arguments"]
                    repeat_blocked = False
                    ungrounded_coord = False
                    if desktop_only and tool_name == "windows_desktop":
                        try:
                            args = json.loads(tool_args)
                        except (TypeError, ValueError):
                            args = None
                        act_name = ""
                        if isinstance(args, dict):
                            act_name = str(args.get("action") or "")
                            has_coords = (
                                args.get("x") is not None and args.get("y") is not None
                            )
                            if (
                                act_name
                                in (
                                    "inspect",
                                    "set_value",
                                    "invoke",
                                    "send_keys",
                                    "scroll",
                                    "click",
                                    "double_click",
                                    "right_click",
                                    "move",
                                )
                                and not args.get("window")
                                and not has_coords
                            ):
                                if inspected and inspected.get("window"):
                                    args["window"] = inspected["window"]
                            tool_args = json.dumps(args, sort_keys=True)
                            assistant_msg.tool_calls[index].arguments = tool_args
                            if (
                                act_name
                                in ("click", "double_click", "right_click", "move")
                                and has_coords
                                and (args.get("control_name") or args.get("control_id"))
                            ):
                                field = "id" if args.get("control_id") else "name"
                                key = args.get(f"control_{field}")
                                dup_count = sum(
                                    isinstance(c, dict) and c.get(field) == key
                                    for c in ((inspected or {}).get("controls") or [])
                                )
                                if dup_count <= 1:
                                    args.pop("x", None)
                                    args.pop("y", None)
                                    has_coords = False
                                    tool_args = json.dumps(args, sort_keys=True)
                                    assistant_msg.tool_calls[
                                        index
                                    ].arguments = tool_args
                            if (
                                act_name
                                in ("click", "double_click", "right_click", "move")
                                and has_coords
                                and not args.get("control_name")
                                and not args.get("control_id")
                            ):
                                target_win = str(
                                    args.get("window")
                                    or (inspected.get("window") if inspected else "")
                                    or ""
                                )
                                pts = observed_points.get(
                                    target_win, []
                                ) + observed_points.get("*", [])
                                try:
                                    cx_arg, cy_arg = int(args["x"]), int(args["y"])
                                except (TypeError, ValueError, OverflowError):
                                    ungrounded_coord = True
                                else:
                                    user_requested_coord = bool(
                                        _re.search(
                                            rf"(?<!\d){cx_arg}\s*,\s*{cy_arg}(?!\d)",
                                            user_content,
                                        )
                                    )
                                    near_observed = any(
                                        abs(cx_arg - ox) <= 12
                                        and abs(cy_arg - oy) <= 12
                                        for ox, oy in pts
                                    )
                                    ungrounded_coord = not (
                                        user_requested_coord or near_observed
                                    )
                        if act_name in (
                            "list_windows",
                            "inspect",
                            "screenshot",
                            "open_app",
                            "open_url",
                            "focus_window",
                        ):
                            since_observe_counts.clear()
                        elif act_name not in ("scroll", "send_keys"):
                            since_observe_counts[tool_args] = (
                                since_observe_counts.get(tool_args, 0) + 1
                            )
                            if since_observe_counts[tool_args] >= 3:
                                repeat_blocked = True
                        if tool_args == last_desktop_action[0] and act_name != "scroll":
                            last_desktop_action = (
                                tool_args,
                                last_desktop_action[1] + 1,
                            )
                            if last_desktop_action[1] >= 3:
                                repeat_blocked = True
                        else:
                            last_desktop_action = (tool_args, 1)
                        if tool_args in failed_actions:
                            repeated_failures += 1
                            if repeated_failures >= 3:
                                reply = _desktop_reply(collected_tool_calls)
                                reply += (
                                    "\nStopped after repeated failed actions. The full "
                                    "task remains unverified."
                                )
                                persist_state["content"] = reply
                                yield _sse_chunk(chunk_id, model, reply)
                                yield "data: [DONE]\n\n"
                                return
                    tool_result_content = f"Tool '{tool_name}' not available"
                    tool_succeeded = False

                    _start_payload = json.dumps(
                        {"tool": tool_name, "arguments": tool_args}
                    )
                    yield f"event: tool_call_start\ndata: {_start_payload}\n\n"
                    try:
                        manager.add_learning_log(
                            agent_id,
                            "tool_call",
                            f"Calling {tool_name}: {tool_args[:80]}",
                            {"tool": tool_name, "arguments": tool_args or ""},
                        )
                    except Exception as _tc_exc:
                        logger.warning("Log tool_call failed: %s", _tc_exc)
                    tool_start_ms = _time.monotonic() * 1000

                    try:
                        if (
                            (local_app_request or app_name)
                            and tool_name == "windows_desktop"
                            and (
                                act_name == "open_url"
                                or (
                                    act_name == "open_app"
                                    and _re.match(
                                        r"^(?:https?://|\S+\.\w{2,}(?:/|$))",
                                        str(args.get("application", "")),
                                    )
                                )
                            )
                        ):
                            raise ValueError(
                                (
                                    "Open the requested app from Windows instead of "
                                    "navigating to a website."
                                )
                            )
                        if ungrounded_coord:
                            raise ValueError(
                                "Coordinate (x, y) was not confirmed in the latest "
                                "controls. "
                                "Call inspect(window=...) without query to list all "
                                "buttons, use click(control_name=...), "
                                "or call screenshot(window=..., question=...) first."
                            )
                        if repeat_blocked:
                            raise ValueError(
                                "This exact desktop action already ran repeatedly "
                                "without observing a new state. "
                                "Use inspect or screenshot to check the current state "
                                "or proceed to the next step."
                            )
                        if (
                            desktop_only
                            and tool_name == "windows_desktop"
                            and tool_args in failed_actions
                        ):
                            raise ValueError(
                                "This exact action already failed and was not "
                                "repeated. "
                                "Use list_windows and inspect for current controls, "
                                "then "
                                "choose a corrected action or a different supported "
                                "approach."
                            )
                        if desktop_only:
                            try:
                                parsed_call_args = json.loads(tool_args)
                            except (TypeError, ValueError):
                                parsed_call_args = None
                            conseq_reason = _is_consequential_desktop_action(
                                tool_name,
                                parsed_call_args,
                                str(inspected.get("window") if inspected else ""),
                            )
                            if conseq_reason:
                                approved = await asyncio.to_thread(
                                    _await_tool_approval,
                                    conseq_reason,
                                    agent_id=agent_id,
                                )
                                if not approved:
                                    raise ValueError(
                                        f"Action not approved by user: {conseq_reason}"
                                    )
                        if tool_name in resolved_by_name:
                            call = MsgToolCall(
                                id=tc["id"],
                                name=tool_name,
                                arguments=tool_args,
                            )
                            if (
                                tool_name
                                in {
                                    "windows_desktop",
                                    "web_search",
                                    "file_read",
                                    "file_write",
                                    "file_edit",
                                    "apply_patch",
                                    "file_explore",
                                    "send_message",
                                    "pdf_extract",
                                    "shell_exec",
                                }
                                or tool_name in _BROWSER_SUB_TOOLS
                            ):
                                result = await asyncio.to_thread(
                                    stream_tool_executor.execute, call
                                )
                            else:
                                result = stream_tool_executor.execute(call)
                            tool_result_content = result.content
                            tool_succeeded = bool(result.success)
                        else:
                            logger.warning(
                                "Tool '%s' was not included in the resolved toolkit",
                                tool_name,
                            )
                    except Exception as tool_exc:
                        logger.error(
                            "Tool execution error for %s: %s",
                            tool_name,
                            tool_exc,
                            exc_info=True,
                        )
                        tool_result_content = f"Error executing {tool_name}: {tool_exc}"

                    tool_latency_ms = (_time.monotonic() * 1000) - tool_start_ms
                    if desktop_only and tool_name == "windows_desktop":
                        if not tool_succeeded:
                            failed_actions.add(tool_args)
                        else:
                            receipt = json.loads(tool_result_content)
                            act = receipt.get("action")
                            rc_status = receipt.get("status")
                            if rc_status in ("paused_for_user", "interrupted_by_user"):
                                repeated_failures = 0
                                since_observe_counts.clear()
                                last_desktop_action = ("", 0)
                                failed_actions.clear()
                            elif act not in ("list_windows", "screenshot"):
                                repeated_failures = 0
                            if act in (
                                "inspect",
                                "screenshot",
                                "open_app",
                                "open_url",
                                "focus_window",
                            ) and receipt.get("window"):
                                inspected = receipt
                            elif receipt.get("window"):
                                inspected = {
                                    **(inspected or {}),
                                    "window": receipt["window"],
                                }
                            if act not in ("list_windows", "inspect", "screenshot"):
                                observed_points.clear()
                            if act == "inspect":
                                win_key = str(receipt.get("window") or "")
                                pts = [
                                    (int(c["x"]), int(c["y"]))
                                    for c in (receipt.get("controls") or [])
                                    if isinstance(c, dict)
                                    and c.get("x") is not None
                                    and c.get("y") is not None
                                ]
                                observed_points.setdefault(win_key, [])
                                observed_points[win_key] = pts
                            elif act == "screenshot":
                                win_key = str(receipt.get("window") or "*")
                                pts = [
                                    (int(c["x"]), int(c["y"]))
                                    for c in (receipt.get("uia_matches") or [])
                                    if isinstance(c, dict)
                                    and c.get("x") is not None
                                    and c.get("y") is not None
                                ]
                                if pts:
                                    observed_points[win_key] = pts
                    collected_tool_calls.append(
                        {
                            "tool": tool_name,
                            "arguments": tool_args,
                            "result": tool_result_content,
                            "success": tool_succeeded,
                            "latency": tool_latency_ms,
                        }
                    )
                    # Update the shared persist state so mid-stream
                    # disconnects still capture already-executed tools.
                    persist_state["tool_calls"] = list(collected_tool_calls)
                    try:
                        _ok = "succeeded" if tool_succeeded else "failed"
                        _clen = len(tool_result_content) if tool_result_content else 0
                        manager.add_learning_log(
                            agent_id,
                            "tool_result",
                            f"{tool_name} {_ok} ({_clen} chars)",
                            {
                                "tool": tool_name,
                                "success": tool_succeeded,
                                "output_length": _clen,
                            },
                        )
                    except Exception as _tr_exc:
                        logger.warning("Log tool_result failed: %s", _tr_exc)
                    _end_payload = json.dumps(
                        {
                            "tool": tool_name,
                            "success": tool_succeeded,
                            "latency": tool_latency_ms,
                            "result": tool_result_content,
                        }
                    )
                    yield f"event: tool_call_end\ndata: {_end_payload}\n\n"

                    # Add tool result message to conversation (cap huge shell/file
                    # outputs so local contexts stay fast)
                    llm_tool_content = str(tool_result_content or "")
                    if len(llm_tool_content) > 12000:
                        llm_tool_content = llm_tool_content[:12000] + (
                            "\n... [output truncated to fit context window; use "
                            "file_explore(depth=1) or a narrower filter]"
                        )
                    messages_for_llm.append(
                        Message(
                            role=Role.TOOL,
                            content=llm_tool_content,
                            tool_call_id=tc["id"],
                            name=tool_name,
                        )
                    )

                # Continue to next turn (loop back to stream_full)
                if not desktop_only and not inventory_request:
                    collected_content += turn_content
                # Mirror to shared state so BackgroundTask can persist
                # even if the client disconnects mid-stream.
                persist_state["content"] = collected_content
                persist_state["tool_calls"] = list(collected_tool_calls)
                continue

            # No tool calls — either retry once cleanly if an action operator
            # returned zero-tool prose, or fail loudly instead of hallucinating.
            if desktop_only:
                if (
                    search_url
                    and inspected
                    and not playback_retried
                    and turns < max_turns
                ):
                    playback_retried = True
                    messages_for_llm.append(
                        Message(
                            role=Role.USER,
                            content=(
                                "The request includes playing a video. Inspection "
                                "alone is incomplete. "
                                "If you can identify the requested creator and video, "
                                "invoke its unique "
                                "control_name using the inspected window title. "
                                "Video-title IDs repeat, "
                                "so use the full unique name. Otherwise stop without "
                                "guessing."
                            ),
                        )
                    )
                    continue
                if (
                    not collected_tool_calls
                    and not zero_tool_retried
                    and turns < max_turns
                ):
                    zero_tool_retried = True
                    messages_for_llm = list(llm_messages) + [
                        Message(
                            role=Role.USER,
                            content=(
                                f"{user_content}\n\n"
                                "[If the request can proceed without confirmation, "
                                "call windows_desktop for the first required step.]"
                            ),
                        )
                    ]
                    continue
                if (
                    collected_tool_calls
                    and len(collected_tool_calls) != reviewed_call_count
                    and completion_reviews < 5
                    and turns < max_turns
                    and "?" not in (turn_content or "")
                ):
                    reviewed_call_count = len(collected_tool_calls)
                    completion_reviews += 1
                    extra_cal_note = ""
                    if calendar_save_needed and not _calendar_save_attempted(
                        collected_tool_calls
                    ):
                        extra_cal_note = (
                            "\nNOTE: The calendar item has NOT been saved yet because "
                            "no click/invoke on 'Save' succeeded. "
                            "Verify the requested date in the form, fill the title, "
                            "click 'Save', and inspect to confirm."
                        )
                    messages_for_llm.append(
                        Message(
                            role=Role.USER,
                            content=(
                                "Check ONLY this current request against the tool "
                                f"results so far:\n{user_content}\n\n"
                                "Continue any unfinished requested step using the "
                                "available tools "
                                "(file_write, file_read, apply_patch, web_search, "
                                "windows_desktop). Verify any file or UI changes. "
                                "If a critical user input is missing, ask a concise "
                                "question instead of guessing. "
                                "If all requested steps are verified complete, respond "
                                "briefly without repeating actions." + extra_cal_note
                            ),
                        )
                    )
                    continue
                break

            if (
                inventory_request
                and not desktop_only
                and completion_reviews == 0
                and turns < max_turns
            ):
                completion_reviews += 1
                messages_for_llm.append(
                    Message(
                        role=Role.USER,
                        content=(
                            "Check the original request against the folder listings. "
                            "If a requested folder, subfolder depth, or remaining page "
                            "has not "
                            "been listed, use file_explore to retrieve it. Otherwise "
                            "finish. "
                            "Do not relist a folder page already retrieved."
                        ),
                    )
                )
                continue
            if inventory_request and not desktop_only:
                turn_content = (
                    _folder_inventory_reply(collected_tool_calls)
                    or "I could not verify the folder contents."
                )
                if turn_content:
                    yield _sse_chunk(chunk_id, model, turn_content)
            collected_content += turn_content
            persist_state["content"] = collected_content
            persist_state["tool_calls"] = list(collected_tool_calls)
            break

        if desktop_only:
            needs_observation = _desktop_change_needs_observation(collected_tool_calls)
            missing_calendar_save = (
                calendar_save_needed
                and not _calendar_save_attempted(collected_tool_calls)
            )
            reply_text = _desktop_reply(
                collected_tool_calls,
                "" if (needs_observation or missing_calendar_save) else turn_content,
            )
            if missing_calendar_save:
                reply_text += (
                    "\nThe calendar item was not saved because 'Save' was never "
                    "clicked and verified."
                )
            elif needs_observation:
                reply_text += (
                    "\nSome desktop actions still need verification in the affected "
                    "windows."
                )
            if inventory_request:
                reply_text = _folder_inventory_reply(collected_tool_calls) or reply_text
            if turns >= max_turns:
                reply_text += (
                    "\nReached the action limit. The full task remains unverified."
                )
            if search_url and not any(
                call["tool"] == "windows_desktop"
                and call["success"]
                and (
                    json.loads(call["result"]).get("action") == "invoke"
                    or (
                        json.loads(call["result"]).get("action") == "open_url"
                        and "/watch" in str(json.loads(call["result"]).get("url", ""))
                    )
                )
                for call in collected_tool_calls
            ):
                reply_text += "\nVideo playback was not started."
            persist_state["content"] = reply_text
            yield _sse_chunk(chunk_id, model, reply_text)
        elif inventory_request and turns >= max_turns:
            reply_text = _folder_inventory_reply(collected_tool_calls)
            if reply_text:
                persist_state["content"] = reply_text
                yield _sse_chunk(chunk_id, model, reply_text)

        # Final chunk with finish_reason
        final_data = {
            "id": chunk_id,
            "object": "chat.completion.chunk",
            "model": model,
            "choices": [
                {
                    "index": 0,
                    "delta": {},
                    "finish_reason": "stop",
                }
            ],
        }
        yield f"data: {json.dumps(final_data)}\n\n"
        yield "data: [DONE]\n\n"

    async def guarded_actions():
        try:
            async for chunk in generate():
                yield chunk
        finally:
            resolved_toolkit.close()

    return StreamingResponse(
        guarded_actions(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "Connection": "keep-alive"},
        background=BackgroundTask(_finalize_stream),
    )


def create_agent_manager_router(
    manager: AgentManager,
) -> Tuple[APIRouter, APIRouter, APIRouter, APIRouter, APIRouter]:
    """Create FastAPI routers with agent management endpoints.

    Returns a 5-tuple:
    ``(agents_router, templates_router, global_router, tools_router, sendblue_router)``.
    """
    agents_router = APIRouter(prefix="/v1/managed-agents", tags=["managed-agents"])
    templates_router = APIRouter(prefix="/v1/templates", tags=["templates"])

    # ── Agent lifecycle ──────────────────────────────────────

    @agents_router.get("")
    async def list_agents():
        return {"agents": manager.list_agents()}

    @agents_router.post("")
    async def create_agent(req: CreateAgentRequest, request: Request):
        if req.template_id:
            agent = manager.create_from_template(
                req.template_id, req.name, overrides=req.config
            )
        else:
            agent = manager.create_agent(
                name=req.name, agent_type=req.agent_type, config=req.config
            )

        # Register with scheduler if cron/interval
        scheduler = getattr(request.app.state, "agent_scheduler", None)
        sched_type = (req.config or {}).get("schedule_type", "manual")
        if scheduler and sched_type in ("cron", "interval"):
            scheduler.register_agent(agent["id"])

        return agent

    @agents_router.get("/{agent_id}")
    async def get_agent(agent_id: str):
        agent = manager.get_agent(agent_id)
        if not agent:
            raise HTTPException(status_code=404, detail="Agent not found")
        return agent

    @agents_router.patch("/{agent_id}")
    async def update_agent(agent_id: str, req: UpdateAgentRequest):
        if not manager.get_agent(agent_id):
            raise HTTPException(status_code=404, detail="Agent not found")
        kwargs: Dict[str, Any] = {}
        if req.name is not None:
            kwargs["name"] = req.name
        if req.agent_type is not None:
            kwargs["agent_type"] = req.agent_type
        if req.config is not None:
            kwargs["config"] = req.config
        return manager.update_agent(agent_id, **kwargs)

    @agents_router.delete("/{agent_id}")
    async def delete_agent(agent_id: str):
        if not manager.get_agent(agent_id):
            raise HTTPException(status_code=404, detail="Agent not found")
        manager.delete_agent(agent_id)
        return {"status": "archived"}

    @agents_router.post("/{agent_id}/pause")
    async def pause_agent(agent_id: str):
        if not manager.get_agent(agent_id):
            raise HTTPException(status_code=404, detail="Agent not found")
        manager.pause_agent(agent_id)
        return {"status": "paused"}

    @agents_router.post("/{agent_id}/resume")
    async def resume_agent(agent_id: str):
        if not manager.get_agent(agent_id):
            raise HTTPException(status_code=404, detail="Agent not found")
        manager.resume_agent(agent_id)
        return {"status": "idle"}

    @agents_router.post("/{agent_id}/run")
    async def run_agent(agent_id: str, request: Request):
        agent = manager.get_agent(agent_id)
        if not agent:
            raise HTTPException(status_code=404, detail="Agent not found")
        if agent["status"] == "archived":
            raise HTTPException(status_code=400, detail="Agent is archived")

        # Auto-recover from error/needs_attention state
        if agent["status"] in ("error", "needs_attention"):
            manager.update_agent(agent_id, status="idle")

        # Acquire tick BEFORE spawning thread — prevents race
        try:
            manager.start_tick(agent_id)
        except ValueError:
            raise HTTPException(status_code=409, detail="Agent is already running")

        # Re-use the server's engine + model so we don't pick a
        # random model from Ollama's list.
        app_state = request.app.state
        server_engine = getattr(app_state, "engine", None)
        server_model = getattr(app_state, "model", "")
        server_config = getattr(app_state, "config", None)
        server_bus = _get_runtime_event_bus(app_state)

        def _run_tick():
            try:
                from igris.agents.executor import AgentExecutor

                _ts = getattr(app_state, "trace_store", None)
                executor = AgentExecutor(
                    manager=manager,
                    event_bus=server_bus,
                    trace_store=_ts,
                )
                system = _make_lightweight_system(
                    server_engine,
                    server_model,
                    server_config,
                    app_state,
                )
                executor.set_system(system)
                # The route handler above already called start_tick() to
                # serialize concurrent POSTs; tell the executor not to
                # re-acquire, otherwise it bails on its own guard and the
                # tick never runs.
                executor.execute_tick(agent_id, lock_already_held=True)
            except Exception as exc:
                logger.error(
                    "Run-tick failed for agent %s: %s",
                    agent_id,
                    exc,
                    exc_info=True,
                )
                try:
                    manager.end_tick(agent_id)
                except Exception:
                    pass
                manager.update_agent(agent_id, status="error")
                manager.update_summary_memory(
                    agent_id,
                    f"ERROR: {exc}",
                )

        try:
            _start_managed_worker(
                app_state,
                _run_tick,
                name=f"managed-agent-run-{agent_id}",
            )
        except RuntimeError as exc:
            try:
                manager.end_tick(agent_id)
            except Exception:
                pass
            raise HTTPException(status_code=503, detail=str(exc))
        return {"status": "running", "agent_id": agent_id}

    # ── Recover ──────────────────────────────────────────────

    @agents_router.post("/{agent_id}/recover")
    def recover_agent(agent_id: str):
        if not manager.get_agent(agent_id):
            raise HTTPException(status_code=404, detail="Agent not found")
        checkpoint = manager.recover_agent(agent_id)
        return {"recovered": True, "checkpoint": checkpoint}

    # ── Tasks ────────────────────────────────────────────────

    @agents_router.get("/{agent_id}/tasks")
    async def list_tasks(agent_id: str, status: Optional[str] = None):
        return {"tasks": manager.list_tasks(agent_id, status=status)}

    @agents_router.post("/{agent_id}/tasks")
    async def create_task(agent_id: str, req: CreateTaskRequest):
        if not manager.get_agent(agent_id):
            raise HTTPException(status_code=404, detail="Agent not found")
        return manager.create_task(agent_id, description=req.description)

    @agents_router.get("/{agent_id}/tasks/{task_id}")
    async def get_task(agent_id: str, task_id: str):
        task = manager._get_task(task_id)
        if not task:
            raise HTTPException(status_code=404, detail="Task not found")
        return task

    @agents_router.patch("/{agent_id}/tasks/{task_id}")
    async def update_task(agent_id: str, task_id: str, req: UpdateTaskRequest):
        kwargs: Dict[str, Any] = {}
        if req.description is not None:
            kwargs["description"] = req.description
        if req.status is not None:
            kwargs["status"] = req.status
        if req.progress is not None:
            kwargs["progress"] = req.progress
        if req.findings is not None:
            kwargs["findings"] = req.findings
        return manager.update_task(task_id, **kwargs)

    @agents_router.delete("/{agent_id}/tasks/{task_id}")
    async def delete_task(agent_id: str, task_id: str):
        manager.delete_task(task_id)
        return {"status": "deleted"}

    # ── Channel bindings ─────────────────────────────────────

    @agents_router.get("/{agent_id}/channels")
    async def list_channels(agent_id: str):
        return {"bindings": manager.list_channel_bindings(agent_id)}

    @agents_router.post("/{agent_id}/channels")
    async def bind_channel(
        agent_id: str,
        req: BindChannelRequest,
        request: Request,
    ):
        if not manager.get_agent(agent_id):
            raise HTTPException(status_code=404, detail="Agent not found")
        binding = manager.bind_channel(
            agent_id,
            channel_type=req.channel_type,
            config=req.config,
            routing_mode=req.routing_mode,
        )

        # Start iMessage daemon if binding iMessage
        if req.channel_type == "imessage":
            identifier = (req.config or {}).get("identifier", "")
            if identifier:
                try:
                    from igris.channels.imessage_daemon import (
                        is_running,
                        run_daemon,
                    )

                    if not is_running():
                        import threading

                        engine = getattr(request.app.state, "engine", None)
                        if engine:
                            tools = _build_deep_research_tools(engine=engine, model="")
                            if tools:
                                from igris.agents.deep_research import (
                                    DeepResearchAgent,
                                )

                                agent_inst = DeepResearchAgent(
                                    engine=engine,
                                    model=getattr(engine, "_model", ""),
                                    tools=tools,
                                    bus=getattr(request.app.state, "bus", None),
                                    capability_policy=getattr(
                                        request.app.state,
                                        "capability_policy",
                                        None,
                                    ),
                                    rate_limiter=getattr(
                                        request.app.state, "rate_limiter", None
                                    ),
                                    agent_id=agent_id,
                                    interactive=True,
                                    confirm_callback=lambda _prompt: True,
                                )

                                def handler(text: str) -> str:
                                    result = agent_inst.run(text)
                                    return result.content or "No results."

                                t = threading.Thread(
                                    target=run_daemon,
                                    kwargs={
                                        "chat_identifier": identifier,
                                        "handler": handler,
                                    },
                                    daemon=True,
                                )
                                t.start()
                except Exception as exc:
                    logger.warning("Failed to start iMessage daemon: %s", exc)

        # Initialize SendBlue channel if binding sendblue
        if req.channel_type == "sendblue":
            config = req.config or {}
            api_key_id = config.get("api_key_id", "")
            api_secret_key = config.get("api_secret_key", "")
            from_number = config.get("from_number", "")
            if api_key_id and api_secret_key:
                try:
                    from igris.channels.sendblue import (
                        SendBlueChannel,
                    )

                    sb_channel = SendBlueChannel(
                        api_key_id=api_key_id,
                        api_secret_key=api_secret_key,
                        from_number=from_number,
                    )
                    sb_channel.connect()
                    # Store on app state so webhook route can use it
                    request.app.state.sendblue_channel = sb_channel

                    # Create or update the channel bridge
                    bridge = getattr(request.app.state, "channel_bridge", None)
                    if bridge and hasattr(bridge, "_channels"):
                        bridge._channels["sendblue"] = sb_channel
                    else:
                        # Create a new ChannelBridge with DeepResearch
                        from igris.server.channel_bridge import (
                            ChannelBridge,
                        )
                        from igris.server.session_store import (
                            SessionStore,
                        )

                        session_store = SessionStore()
                        engine = getattr(request.app.state, "engine", None)
                        dr_agent = None
                        if engine:
                            tools = _build_deep_research_tools(engine=engine, model="")
                            if tools:
                                from igris.agents.deep_research import (
                                    DeepResearchAgent,
                                )

                                model_name = getattr(engine, "_model", "") or getattr(
                                    request.app.state,
                                    "model",
                                    "",
                                )
                                dr_agent = DeepResearchAgent(
                                    engine=engine,
                                    model=model_name,
                                    tools=tools,
                                    bus=getattr(request.app.state, "bus", None),
                                    capability_policy=getattr(
                                        request.app.state,
                                        "capability_policy",
                                        None,
                                    ),
                                    rate_limiter=getattr(
                                        request.app.state, "rate_limiter", None
                                    ),
                                    agent_id=agent_id,
                                    interactive=True,
                                    confirm_callback=lambda _prompt: True,
                                )
                        bus = getattr(request.app.state, "bus", None)
                        if bus is None:
                            from igris.core.events import EventBus

                            bus = EventBus()
                        bridge = ChannelBridge(
                            channels={"sendblue": sb_channel},
                            session_store=session_store,
                            bus=bus,
                            agent_manager=manager,
                            deep_research_agent=dr_agent,
                        )
                        request.app.state.channel_bridge = bridge

                    logger.info(
                        "SendBlue channel connected: %s",
                        from_number,
                    )
                except Exception as exc:
                    logger.warning("Failed to init SendBlue channel: %s", exc)

        # Start Slack via slack-bolt Socket Mode
        if req.channel_type == "slack":
            config = req.config or {}
            bot_token = config.get("bot_token", "")
            app_token = config.get("app_token", "")
            if bot_token and app_token:
                try:
                    from igris.channels.slack_daemon import (
                        start_slack_daemon,
                    )
                    from igris.channels.slack_daemon import (
                        stop_daemon as stop_slack,
                    )

                    # Stop any existing daemon first
                    stop_slack()

                    # Spawn as subprocess (reliable)
                    srv_model = (
                        getattr(
                            getattr(
                                request.app.state,
                                "engine",
                                None,
                            ),
                            "_model",
                            "qwen3.5:9b",
                        )
                        or "qwen3.5:9b"
                    )
                    pid = start_slack_daemon(
                        bot_token=bot_token,
                        app_token=app_token,
                        model=srv_model,
                    )
                    logger.info(
                        "Slack daemon started (PID %d)",
                        pid,
                    )
                except Exception as exc:
                    logger.warning(
                        "Failed to start Slack: %s",
                        exc,
                    )

        return binding

    @agents_router.delete("/{agent_id}/channels/{binding_id}")
    async def unbind_channel(
        agent_id: str,
        binding_id: str,
        request: Request,
    ):
        try:
            binding = manager._get_binding(binding_id)
            if binding:
                ch_type = binding.get("channel_type")
                if ch_type == "imessage":
                    from igris.channels.imessage_daemon import (
                        stop_daemon,
                    )

                    stop_daemon()
                elif ch_type == "slack":
                    from igris.channels.slack_daemon import (
                        stop_daemon as stop_slack_daemon,
                    )

                    stop_slack_daemon()
        except Exception:
            pass
        manager.unbind_channel(binding_id)
        return {"status": "unbound"}

    # ── Messaging ────────────────────────────────────────────

    @agents_router.get("/{agent_id}/messages")
    def list_messages(agent_id: str):
        return {"messages": manager.list_messages(agent_id)}

    @agents_router.post("/{agent_id}/messages")
    async def send_message(agent_id: str, req: SendMessageRequest, request: Request):
        agent_record = manager.get_agent(agent_id)
        if not agent_record:
            raise HTTPException(status_code=404, detail="Agent not found")
        config = agent_record.get("config") or {}
        if (
            config.get("desktop_actions") is True
            or config.get("browser_preview") is True
        ):
            if request.client is None or request.client.host not in {
                "127.0.0.1",
                "::1",
            }:
                raise HTTPException(
                    status_code=403,
                    detail="Windows actions require a local chat connection.",
                )
            if not req.stream:
                raise HTTPException(
                    status_code=400,
                    detail=(
                        "Start Windows actions from the main chat so they can be "
                        "stopped."
                    ),
                )

        # Auto-recover error-state agents on immediate messages
        if req.mode == "immediate" and agent_record["status"] in (
            "error",
            "needs_attention",
        ):
            manager.update_agent(agent_id, status="idle")

        stream_tick_acquired = False
        stream_engine = None
        if req.stream:
            stream_engine = getattr(request.app.state, "engine", None)
            if stream_engine is not None:
                # Unlike the queued/immediate paths, streaming runs directly
                # in the request, so it must acquire the same tick guard here.
                try:
                    manager.start_tick(agent_id)
                    stream_tick_acquired = True
                except ValueError:
                    raise HTTPException(
                        status_code=409,
                        detail="Agent is already running",
                    )

        # Store user message in DB (always, regardless of stream mode)
        try:
            msg = manager.send_message(agent_id, req.content, mode=req.mode)
        except Exception:
            if stream_tick_acquired:
                manager.end_tick(agent_id)
            raise

        if not req.stream and req.mode != "immediate":
            return msg

        if not req.stream and req.mode == "immediate":
            # Non-streaming immediate: trigger a background tick so the
            # agent processes the message, then return the stored msg.
            # Re-use the server's existing system (correct model/engine).
            import time as _time

            from igris.agents.executor import AgentExecutor

            _app_state = request.app.state
            _srv_engine = getattr(_app_state, "engine", None)
            _srv_model = getattr(_app_state, "model", "")
            _srv_config = getattr(_app_state, "config", None)
            _srv_bus = _get_runtime_event_bus(_app_state)

            def _immediate_tick():
                _start = _time.time()
                logger.info(
                    "Immediate tick starting for agent %s (model=%s)",
                    agent_id,
                    _srv_model,
                )
                try:
                    _ts2 = getattr(_app_state, "trace_store", None)
                    executor = AgentExecutor(
                        manager=manager,
                        event_bus=_srv_bus,
                        trace_store=_ts2,
                        confirm_callback=lambda prompt: _await_tool_approval(
                            prompt,
                            agent_id=agent_id,
                        ),
                    )
                    system = _make_lightweight_system(
                        _srv_engine,
                        _srv_model,
                        _srv_config,
                        _app_state,
                    )
                    executor.set_system(system)
                    logger.info(
                        "Immediate tick: system ready in %.1fs, "
                        "executing tick for agent %s",
                        _time.time() - _start,
                        agent_id,
                    )
                    executor.execute_tick(agent_id)
                    logger.info(
                        "Immediate tick completed for agent %s in %.1fs",
                        agent_id,
                        _time.time() - _start,
                    )
                except Exception as exc:
                    logger.error(
                        "Immediate tick failed for agent %s: %s",
                        agent_id,
                        exc,
                        exc_info=True,
                    )
                    try:
                        manager.end_tick(agent_id)
                    except Exception:
                        pass
                    manager.update_agent(agent_id, status="error")
                    manager.update_summary_memory(
                        agent_id,
                        f"ERROR: {exc}",
                    )

            try:
                _start_managed_worker(
                    _app_state,
                    _immediate_tick,
                    name=f"managed-agent-immediate-{agent_id}",
                )
            except RuntimeError as exc:
                raise HTTPException(status_code=503, detail=str(exc))
            return msg

        # --- Streaming mode: run agent and return SSE response ---
        engine = stream_engine
        bus = getattr(request.app.state, "bus", None)
        if engine is None:
            raise HTTPException(
                status_code=503,
                detail="Engine not available for streaming",
            )

        try:
            return await _stream_managed_agent(
                manager=manager,
                agent_record=agent_record,
                user_content=req.content,
                message_id=msg["id"],
                engine=engine,
                bus=bus,
                app_state=request.app.state,
                model_override=req.model,
                on_complete=lambda: manager.end_tick(agent_id),
            )
        except Exception:
            if stream_tick_acquired:
                manager.end_tick(agent_id)
            raise

    # ── State inspection ─────────────────────────────────────

    @agents_router.get("/{agent_id}/state")
    def get_agent_state(agent_id: str):
        agent = manager.get_agent(agent_id)
        if agent is None:
            raise HTTPException(status_code=404, detail="Agent not found")
        return {
            "agent": agent,
            "tasks": manager.list_tasks(agent_id),
            "channels": manager.list_channel_bindings(agent_id),
            "messages": manager.list_messages(agent_id),
            "checkpoint": manager.get_latest_checkpoint(agent_id),
        }

    # ── Learning ─────────────────────────────────────────────

    @agents_router.get("/{agent_id}/learning")
    def get_learning_log(agent_id: str):
        if not manager.get_agent(agent_id):
            raise HTTPException(status_code=404, detail="Agent not found")
        return {"learning_log": manager.list_learning_log(agent_id)}

    @agents_router.post("/{agent_id}/learning/run")
    def trigger_learning(agent_id: str, request: Request):
        if not manager.get_agent(agent_id):
            raise HTTPException(status_code=404, detail="Agent not found")
        from igris.core.events import EventType

        bus = _get_runtime_event_bus(request.app.state)
        bus.publish(EventType.AGENT_LEARNING_STARTED, {"agent_id": agent_id})
        return {"status": "triggered"}

    # ── Traces ───────────────────────────────────────────────

    @agents_router.get("/{agent_id}/traces")
    def list_traces(agent_id: str, limit: int = 20):
        if not manager.get_agent(agent_id):
            raise HTTPException(status_code=404, detail="Agent not found")
        try:
            from igris.core.config import load_config
            from igris.core.paths import get_config_dir
            from igris.traces.store import TraceStore

            config = load_config()
            store = TraceStore(
                config.traces.db_path or str(get_config_dir() / "traces.db")
            )
            traces = store.list_traces(agent=agent_id, limit=limit)
            return {
                "traces": [
                    {
                        "id": t.trace_id,
                        "outcome": t.outcome,
                        "duration": t.total_latency_seconds,
                        "started_at": t.started_at,
                        "steps": len(t.steps),
                        "metadata": t.metadata,
                    }
                    for t in traces
                ]
            }
        except Exception as exc:
            raise HTTPException(status_code=500, detail=str(exc))

    @agents_router.get("/{agent_id}/traces/{trace_id}")
    def get_trace(agent_id: str, trace_id: str):
        try:
            from igris.core.config import load_config
            from igris.core.paths import get_config_dir
            from igris.traces.store import TraceStore

            config = load_config()
            store = TraceStore(
                config.traces.db_path or str(get_config_dir() / "traces.db")
            )
            trace = store.get(trace_id)
            if trace is None:
                raise HTTPException(status_code=404, detail="Trace not found")
            return {
                "id": trace.trace_id,
                "agent": trace.agent,
                "outcome": trace.outcome,
                "duration": trace.total_latency_seconds,
                "started_at": trace.started_at,
                "steps": [
                    {
                        "step_type": s.step_type.value,
                        "input": s.input,
                        "output": s.output,
                        "duration": s.duration_seconds,
                        "metadata": s.metadata,
                    }
                    for s in trace.steps
                ],
            }
        except HTTPException:
            raise
        except Exception as exc:
            raise HTTPException(status_code=500, detail=str(exc))

    # ── Templates ────────────────────────────────────────────

    @templates_router.get("")
    async def list_templates():
        return {"templates": AgentManager.list_templates()}

    @templates_router.post("/{template_id}/instantiate")
    async def instantiate_template(template_id: str, req: CreateAgentRequest):
        return manager.create_from_template(template_id, req.name, overrides=req.config)

    # ── Global agent endpoints ───────────────────────────────

    global_router = APIRouter(tags=["agents-global"])

    @global_router.get("/v1/agents/errors")
    def list_error_agents():
        all_agents = manager.list_agents()
        error_agents = [
            a
            for a in all_agents
            if a["status"] in ("error", "needs_attention", "stalled", "budget_exceeded")
        ]
        return {"agents": error_agents}

    @global_router.get("/v1/agents/health")
    def agents_health():
        all_agents = manager.list_agents()
        from collections import Counter

        counts = Counter(a["status"] for a in all_agents)
        return {
            "total": len(all_agents),
            "by_status": dict(counts),
        }

    @global_router.get("/v1/recommended-model")
    def recommended_model(request: Request):
        engine = getattr(request.app.state, "engine", None)
        if engine is None:
            return {"model": "", "reason": "No engine available"}
        try:
            models = engine.list_models()
        except Exception:
            models = []
        # Without the configured model, a cloud catalog merged into the list
        # (e.g. NVIDIA NIM ids such as "bigcode/starcoder2-15b", which carry no
        # ":<n>b" size tag) could be picked as the "second-largest local" model.
        configured = getattr(request.app.state, "model", "") or ""
        return _pick_recommended_model(models, configured)

    # ── Tools & credentials ──────────────────────────────────

    tools_router = APIRouter(prefix="/v1/tools", tags=["tools"])

    @tools_router.get("")
    def list_tools(request: Request):
        items = build_tools_list()
        try:
            mcp_tools, _ = _get_mcp_tools(request.app.state)
            for tool in mcp_tools:
                fn = tool.get("function", {})
                items.append(
                    {
                        "name": fn.get("name", ""),
                        "description": fn.get("description", ""),
                        "category": "mcp",
                        "source": "mcp",
                        "requires_credentials": False,
                        "credential_keys": [],
                        "configured": True,
                    }
                )
        except Exception:
            pass
        return {"tools": items}

    @tools_router.post("/{tool_name}/credentials")
    async def save_tool_credentials(tool_name: str, request: Request):
        from igris.core.credentials import save_credential

        body = await request.json()
        saved = []
        for key, value in body.items():
            save_credential(tool_name, key, value)
            saved.append(key)
        return {"saved": saved}

    @tools_router.delete("/{tool_name}/credentials/{key}")
    def remove_tool_credential(tool_name: str, key: str):
        from igris.core.credentials import delete_credential

        delete_credential(tool_name, key)
        return {"deleted": key}

    @tools_router.get("/{tool_name}/credentials/status")
    def credential_status(tool_name: str):
        from igris.core.credentials import get_credential_status

        return get_credential_status(tool_name)

    # ── SendBlue auto-setup helpers ─────────────────────────

    sendblue_router = APIRouter(prefix="/v1/channels/sendblue", tags=["sendblue"])

    @sendblue_router.post("/verify")
    async def sendblue_verify(request: Request):
        """Verify SendBlue credentials and return assigned phone lines."""
        body = await request.json()
        api_key_id = body.get("api_key_id", "")
        api_secret_key = body.get("api_secret_key", "")
        if not api_key_id or not api_secret_key:
            raise HTTPException(
                status_code=400,
                detail="api_key_id and api_secret_key are required",
            )

        import httpx

        try:
            async with httpx.AsyncClient(timeout=15.0) as client:
                resp = await client.get(
                    "https://api.sendblue.co/api/lines",
                    headers={
                        "sb-api-key-id": api_key_id,
                        "sb-api-secret-key": api_secret_key,
                    },
                )
            if resp.status_code == 401:
                raise HTTPException(
                    status_code=401,
                    detail="Invalid SendBlue credentials",
                )
            if resp.status_code >= 400:
                raise HTTPException(
                    status_code=resp.status_code,
                    detail=f"SendBlue API error: {resp.text[:200]}",
                )
            data = resp.json()
            # data might be a list of lines or {"lines": [...]}
            lines = (
                data
                if isinstance(data, list)
                else data.get("lines", data.get("data", []))
            )
            numbers = []
            for line in lines:
                if isinstance(line, str):
                    num = line
                elif isinstance(line, dict):
                    num = (
                        line.get("number")
                        or line.get("phone_number")
                        or line.get("from_number")
                    )
                else:
                    num = None
                if num:
                    numbers.append(num)
            return {
                "valid": True,
                "numbers": numbers,
                "raw": data,
            }
        except HTTPException:
            raise
        except Exception as exc:
            raise HTTPException(
                status_code=502,
                detail=f"Failed to reach SendBlue: {exc}",
            )

    @sendblue_router.post("/register-webhook")
    async def sendblue_register_webhook(request: Request):
        """Auto-register the /webhooks/sendblue endpoint with SendBlue."""
        body = await request.json()
        api_key_id = body.get("api_key_id", "")
        api_secret_key = body.get("api_secret_key", "")
        webhook_url = body.get("webhook_url", "")
        if not webhook_url:
            raise HTTPException(
                status_code=400,
                detail="webhook_url is required",
            )

        import httpx

        try:
            async with httpx.AsyncClient(timeout=15.0) as client:
                resp = await client.post(
                    "https://api.sendblue.co/api/account/webhooks",
                    headers={
                        "sb-api-key-id": api_key_id,
                        "sb-api-secret-key": api_secret_key,
                        "Content-Type": "application/json",
                    },
                    json={
                        "receive": webhook_url,
                    },
                )
            return {
                "registered": resp.status_code < 300,
                "status": resp.status_code,
                "response": resp.json() if resp.status_code < 300 else resp.text[:200],
            }
        except Exception as exc:
            raise HTTPException(
                status_code=502,
                detail=f"Failed to register webhook: {exc}",
            )

    @sendblue_router.post("/test")
    async def sendblue_test(request: Request):
        """Send a test message via SendBlue to verify the setup works."""
        body = await request.json()
        api_key_id = body.get("api_key_id", "")
        api_secret_key = body.get("api_secret_key", "")
        from_number = body.get("from_number", "")
        to_number = body.get("to_number", "")
        if not to_number:
            raise HTTPException(
                status_code=400,
                detail="to_number is required",
            )

        import httpx

        try:
            payload: Dict[str, str] = {
                "number": to_number,
                "content": (
                    "Hello from your Igris agent! "
                    "Text this number anytime to search your "
                    "personal data. Reply with any question to try it."
                ),
            }
            if from_number:
                payload["from_number"] = from_number

            async with httpx.AsyncClient(timeout=15.0) as client:
                resp = await client.post(
                    "https://api.sendblue.co/api/send-message",
                    headers={
                        "sb-api-key-id": api_key_id,
                        "sb-api-secret-key": api_secret_key,
                        "Content-Type": "application/json",
                    },
                    json=payload,
                )
            return {
                "sent": resp.status_code < 300,
                "status": resp.status_code,
                "response": resp.json() if resp.status_code < 300 else resp.text[:200],
            }
        except Exception as exc:
            raise HTTPException(
                status_code=502,
                detail=f"Failed to send test message: {exc}",
            )

    @sendblue_router.get("/health")
    async def sendblue_health(request: Request):
        """Check if the SendBlue channel bridge is wired and ready."""
        sb = getattr(request.app.state, "sendblue_channel", None)
        bridge = getattr(request.app.state, "channel_bridge", None)
        has_bridge = bridge is not None and (
            hasattr(bridge, "_channels") and "sendblue" in bridge._channels
        )
        return {
            "channel_connected": sb is not None,
            "bridge_wired": has_bridge,
            "ready": sb is not None and has_bridge,
        }

    return (
        agents_router,
        templates_router,
        global_router,
        tools_router,
        sendblue_router,
    )
