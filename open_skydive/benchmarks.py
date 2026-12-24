"""Metadata-only Benchmark Harness comparing providers and compiled skills.

Replays UIA-diff traces (zero raw frames, zero API keys) and scores success rate,
step count, latency, token usage, cost, and zero-token skill hit rate.
"""

from __future__ import annotations

import json
import time
from dataclasses import asdict, dataclass
from typing import Callable

from open_skydive.keys import redact_text


@dataclass(frozen=True, slots=True)
class BenchmarkTask:
    """One deterministic metadata-only task spec (no screenshots or secrets)."""

    task_id: str
    goal: str
    uia_diff_text: str
    expected_tools: tuple[str, ...]
    category: str = "general"


@dataclass(frozen=True, slots=True)
class TaskOutcome:
    task_id: str
    provider: str
    passed: bool
    steps: int
    latency_ms: float
    tokens_used: int
    cost_usd: float
    detail: str = ""


@dataclass(frozen=True, slots=True)
class ProviderScorecard:
    provider: str
    total_tasks: int
    passed_tasks: int
    success_rate: float
    avg_steps: float
    avg_latency_ms: float
    total_tokens: int
    total_cost_usd: float
    zero_token_hits: int
    outcomes: list[TaskOutcome]


RunnerFn = Callable[[BenchmarkTask], tuple[bool, list[str], int, float]]


def run_benchmark(
    provider_name: str,
    tasks: list[BenchmarkTask],
    runner: RunnerFn,
) -> ProviderScorecard:
    """Run metadata-only tasks against `runner(task) -> (ok, tools, tokens, cost_usd)`."""
    outcomes: list[TaskOutcome] = []
    for task in tasks:
        t0 = time.perf_counter()
        try:
            ok, tools_called, tokens, cost = runner(task)
            matched = ok and all(exp in tools_called for exp in task.expected_tools)
            detail = "ok" if matched else f"called={tools_called} expected={list(task.expected_tools)}"
        except Exception as exc:
            matched = False
            tools_called = []
            tokens = 0
            cost = 0.0
            detail = f"error: {redact_text(str(exc))}"
        elapsed_ms = (time.perf_counter() - t0) * 1000.0
        outcomes.append(
            TaskOutcome(
                task_id=task.task_id,
                provider=provider_name,
                passed=matched,
                steps=len(tools_called),
                latency_ms=round(elapsed_ms, 3),
                tokens_used=max(0, int(tokens)),
                cost_usd=round(max(0.0, float(cost)), 6),
                detail=redact_text(detail),
            )
        )

    n = len(outcomes)
    passed = sum(1 for o in outcomes if o.passed)
    return ProviderScorecard(
        provider=provider_name,
        total_tasks=n,
        passed_tasks=passed,
        success_rate=round(passed / n, 4) if n else 0.0,
        avg_steps=round(sum(o.steps for o in outcomes) / n, 2) if n else 0.0,
        avg_latency_ms=round(sum(o.latency_ms for o in outcomes) / n, 3) if n else 0.0,
        total_tokens=sum(o.tokens_used for o in outcomes),
        total_cost_usd=round(sum(o.cost_usd for o in outcomes), 6),
        zero_token_hits=sum(1 for o in outcomes if o.passed and o.tokens_used == 0),
        outcomes=outcomes,
    )


def format_leaderboard_markdown(scorecards: list[ProviderScorecard]) -> str:
    """Render a compact Markdown comparison table sorted by success rate & latency."""
    ordered = sorted(
        scorecards,
        key=lambda s: (-s.success_rate, s.total_cost_usd, s.avg_latency_ms),
    )
    lines = [
        "| Provider | Pass Rate | Avg Steps | Avg Latency (ms) | Tokens | Cost (USD) | 0-Token Hits |",
        "| --- | ---: | ---: | ---: | ---: | ---: | ---: |",
    ]
    for sc in ordered:
        lines.append(
            f"| {sc.provider} | {sc.success_rate * 100:.1f}% ({sc.passed_tasks}/{sc.total_tasks}) | "
            f"{sc.avg_steps:.2f} | {sc.avg_latency_ms:.2f} | {sc.total_tokens} | "
            f"${sc.total_cost_usd:.4f} | {sc.zero_token_hits} |"
        )
    return "\n".join(lines)


def export_scorecards_json(scorecards: list[ProviderScorecard]) -> str:
    """Export strictly redacted metadata-only JSON report."""
    raw = json.dumps([asdict(sc) for sc in scorecards], indent=2)
    return redact_text(raw)
