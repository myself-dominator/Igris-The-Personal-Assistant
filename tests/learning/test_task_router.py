"""Tests for task- and application-aware model & agent routing."""

from igris.learning.routing.task_router import (
    classify_task,
    is_embedding_model,
    plan_task_route,
    select_model_for_task,
)


def test_classify_windows_desktop_applications():
    assert classify_task("Open Notepad and type hello") == (
        "windows",
        "windows",
        "Notepad",
    )
    assert classify_task("Launch VS Code") == ("windows", "windows", "VS Code")
    assert classify_task("Open Calculator") == ("windows", "windows", "Calculator")
    assert classify_task("Take a screenshot of my screen")[:2] == ("windows", "windows")
    assert classify_task("Windows: check the active window")[:2] == (
        "windows",
        "windows",
    )


def test_classify_browser_web_applications():
    assert classify_task("Open https://example.com")[:2] == ("browser", "browser")
    assert classify_task("Open YouTube and play music") == (
        "browser",
        "browser",
        "YouTube",
    )
    assert classify_task("Check my Gmail inbox in the browser")[:2] == (
        "browser",
        "browser",
    )
    assert classify_task("Open github.com/igris")[:2] == ("browser", "browser")


def test_classify_research_and_questions():
    assert classify_task("Deep research on Windows UI automation") == (
        "research",
        "research",
        "Knowledge Base",
    )
    assert classify_task("Research my notes about quarterly goals") == (
        "research",
        "research",
        "Knowledge Base",
    )
    # Questions must not launch desktop/browser operators implicitly
    _, target_agent, _ = classify_task("How do I open Notepad?")
    assert target_agent == "chat"


def test_select_model_for_task_and_excludes_embeddings():
    models = ["nomic-embed-text:latest", "qwen3.5:4b", "hermes3:8b", "qwen2.5-coder:7b"]
    assert is_embedding_model("nomic-embed-text:latest")
    assert not is_embedding_model("hermes3:8b")

    assert select_model_for_task("windows", models) == "qwen3.5:4b"
    assert select_model_for_task("browser", models) == "qwen3.5:4b"
    assert select_model_for_task("coding", models) == "qwen2.5-coder:7b"
    assert select_model_for_task("reasoning", models) == "qwen3.5:4b"
    assert select_model_for_task("quick_chat", models) == "qwen3.5:4b"


def test_plan_task_route_matches_managed_agents():
    agents = [
        {
            "id": "ag-win",
            "name": "Windows Operator",
            "agent_type": "orchestrator",
            "config": {"desktop_actions": True},
        },
        {
            "id": "ag-brw",
            "name": "Browser Operator",
            "agent_type": "orchestrator",
            "config": {"browser_preview": True},
        },
        {
            "id": "ag-res",
            "name": "My Assistant",
            "agent_type": "deep_research",
            "config": {},
        },
    ]
    models = ["qwen3.5:4b", "hermes3:8b"]

    win_plan = plan_task_route(
        "Open Spotify", available_models=models, managed_agents=agents
    )
    assert win_plan.target_agent == "windows"
    assert win_plan.target_model == "qwen3.5:4b"
    assert win_plan.application == "Spotify"
    assert win_plan.managed_agent_id == "ag-win"

    chat_plan = plan_task_route("Hi!", available_models=models, managed_agents=agents)
    assert chat_plan.task_kind == "quick_chat"
    assert chat_plan.target_agent == "chat"
    assert chat_plan.target_model == "qwen3.5:4b"
