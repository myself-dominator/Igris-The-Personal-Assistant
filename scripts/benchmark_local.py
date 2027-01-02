"""Benchmark local routing and optional loopback inference with synthetic inputs."""

from __future__ import annotations

import argparse
import json
import math
import statistics
import tempfile
import time
from pathlib import Path

from igris.functions.quick_actions import quick_action
from igris.tasks.store import TaskStore


def summary(samples: list[float]) -> dict[str, float]:
    return {
        "median": round(statistics.median(samples), 3),
        "p95": round(sorted(samples)[math.ceil(0.95 * len(samples)) - 1], 3),
    }


def local_runs(count: int) -> dict:
    with tempfile.TemporaryDirectory(prefix="igris-benchmark-") as folder:
        store = TaskStore(Path(folder) / "tasks.db")
        samples = []
        try:
            for index in range(count):
                start = time.perf_counter()
                result = quick_action(
                    f"Add task Sample {index}", store, True, str(index)
                )
                if not result or not result.startswith("Added"):
                    raise RuntimeError("Local task creation failed")
                samples.append((time.perf_counter() - start) * 1000)
            if len(store.list_active()) != count:
                raise RuntimeError("Incorrect receipt count")
        finally:
            store.close()
        return {"local_task_ms": summary(samples), "receipts": count}


def engine_runs(port: int, count: int, model: str, length: int) -> dict:
    import httpx

    rates, first, totals, lengths = [], [], [], []
    with httpx.Client(
        base_url=f"http://127.0.0.1:{port}",
        trust_env=False,
        timeout=httpx.Timeout(180, connect=3),
    ) as client:
        for index in range(count + 1):
            prompt = (
                f"Trial {index}. "
                + "item " * length
                + "\nWrite a detailed 500-word report on how to organize a desk."
            )
            start = time.perf_counter()
            initial = None
            usage = {}
            with client.stream(
                "POST",
                "/v1/chat/completions",
                json={
                    "model": model,
                    "messages": [{"role": "user", "content": prompt}],
                    "stream": True,
                    "stream_options": {"include_usage": True},
                    "temperature": 0,
                    "max_tokens": 256,
                    "seed": 42,
                },
            ) as response:
                response.raise_for_status()
                for line in response.iter_lines():
                    if not line.startswith("data:") or line[5:].strip() == "[DONE]":
                        continue
                    item = json.loads(line[5:])
                    usage = item.get("usage") or usage
                    choices = item.get("choices", [])
                    if (
                        initial is None
                        and choices
                        and choices[0]["delta"].get("content")
                    ):
                        initial = time.perf_counter()
            end = time.perf_counter()
            tokens = usage.get("completion_tokens", 0)
            if initial is None or tokens < 2 or not usage.get("prompt_tokens"):
                raise RuntimeError(
                    "The server did not report a usable stream with usage."
                )
            if index:  # Exclude the cold start from warm latency.
                first.append((initial - start) * 1000)
                totals.append((end - start) * 1000)
                rates.append((tokens - 1) / (end - initial))
                lengths.append(usage["prompt_tokens"])
    return {
        "port": port,
        "prompt_tokens": summary(lengths),
        "first_text_ms": summary(first),
        "total_ms": summary(totals),
        "stream_tokens_per_second": summary(rates),
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--runs", type=int, default=20)
    parser.add_argument(
        "--port",
        type=int,
        action="append",
        default=[],
        help="Optional local OpenAI-compatible endpoint, repeat to compare.",
    )
    parser.add_argument("--model", default="qwen3.5:4b")
    parser.add_argument("--length", type=int, default=2048)
    args = parser.parse_args()
    if not 1 <= args.runs <= 1000 or not 1 <= args.length <= 32768:
        parser.error("Use 1–1000 runs and 1–32768 input repetitions.")
    print(json.dumps(local_runs(args.runs)))
    for port in args.port:
        if not 1 <= port <= 65535:
            parser.error("Invalid loopback port")
        print(json.dumps(engine_runs(port, args.runs, args.model, args.length)))


if __name__ == "__main__":
    main()
