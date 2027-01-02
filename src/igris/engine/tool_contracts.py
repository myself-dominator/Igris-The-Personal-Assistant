"""Ollama wire formats and tool argument checks before dispatch."""

from __future__ import annotations

import json
import math
from typing import Any


def apply_format(payload: dict[str, Any], requested: Any) -> None:
    if requested is None:
        return
    if isinstance(requested, dict):
        kind = requested.get("type")
        if kind == "json_schema":
            schema = requested.get("json_schema", requested)
            schema = schema.get("schema") if isinstance(schema, dict) else None
        elif kind == "json_object" or not requested:
            schema = "json"
        else:
            schema = requested
    else:
        schema = (
            requested.schema
            if getattr(requested, "type", "") == "json_schema"
            else "json"
        )
    if not schema:
        raise ValueError("A structured response requires a JSON schema.")
    payload["format"] = schema


def _check(value: Any, spec: dict[str, Any]) -> bool:
    if "enum" in spec and value not in spec["enum"]:
        return False
    if "const" in spec and value != spec["const"]:
        return False
    if "anyOf" in spec and not any(_check(value, s) for s in spec["anyOf"]):
        return False
    kind = spec.get("type")
    if isinstance(kind, list):
        return any(_check(value, {**spec, "type": k}) for k in kind)
    if isinstance(value, dict):
        if kind not in (None, "object"):
            return False
        props = spec.get("properties", {})
        if not all(name in value for name in spec.get("required", [])):
            return False
        extra = spec.get("additionalProperties", "properties" not in spec)
        for key, child in value.items():
            rule = props.get(key, extra)
            if rule is False or (isinstance(rule, dict) and not _check(child, rule)):
                return False
        return True
    if isinstance(value, list):
        return (
            kind in (None, "array")
            and spec.get("minItems", 0) <= len(value) <= spec.get("maxItems", 10000)
            and all(_check(child, spec.get("items", {})) for child in value)
        )
    if isinstance(value, bool):
        return kind in (None, "boolean")
    if isinstance(value, (int, float)):
        return (
            kind in (None, "number", "integer" if isinstance(value, int) else "number")
            and math.isfinite(value)
            and spec.get("minimum", -math.inf) <= value <= spec.get("maximum", math.inf)
        )
    if isinstance(value, str):
        return kind in (None, "string") and spec.get("minLength", 0) <= len(
            value
        ) <= spec.get("maxLength", 1000000)
    return value is None and kind in (None, "null")


def checked_arguments(name: str, raw: Any, tools: Any) -> str:
    """Enforce declared names, fields and primitive types without coercion."""
    contracts = {
        t["function"]["name"]: t["function"].get("parameters", {})
        for t in tools or []
        if isinstance(t, dict) and t.get("function", {}).get("name")
    }
    if not name or (tools and name not in contracts):
        raise ValueError("The model requested a tool outside this turn.")
    try:
        args = json.loads(raw) if isinstance(raw, str) else raw
        if not isinstance(args, dict) or not _check(args, contracts.get(name) or {}):
            raise ValueError
        return json.dumps(args, allow_nan=False)
    except (ValueError, RecursionError, TypeError, OverflowError):
        raise ValueError(
            "The model returned invalid tool arguments. No action was taken."
        ) from None


def plan_schema(tools: list[dict[str, Any]]) -> dict[str, Any]:
    """Select one closed, typed action or a final answer per agent iteration."""
    choices = [
        {
            "type": "object",
            "properties": {"answer": {"type": "string"}},
            "required": ["answer"],
            "additionalProperties": False,
        }
    ]
    for entry in tools:
        function = entry["function"]
        args = dict(function.get("parameters") or {})
        args.setdefault("type", "object")
        args.setdefault("additionalProperties", False)
        choices.append(
            {
                "type": "object",
                "properties": {
                    "tool": {"type": "string", "enum": [function["name"]]},
                    "args": args,
                },
                "required": ["tool", "args"],
                "additionalProperties": False,
            }
        )
    return {"anyOf": choices}


def parse_plan(raw: str, tools: list[dict[str, Any]]) -> dict[str, Any]:
    plan = json.loads(raw)
    if not isinstance(plan, dict):
        raise ValueError("Expected one JSON object.")
    if set(plan) == {"answer"} and isinstance(plan["answer"], str):
        return {"content": plan["answer"]}
    if (
        set(plan) != {"tool", "args"}
        or not isinstance(plan["tool"], str)
        or not isinstance(plan["args"], dict)
    ):
        raise ValueError("Invalid tool proposal.")
    args = checked_arguments(plan["tool"], plan["args"], tools)
    return {
        "content": "",
        "tool_calls": [
            {"function": {"name": plan["tool"], "arguments": json.loads(args)}}
        ],
    }
