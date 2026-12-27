import argparse
import asyncio
import csv
import json
import math
from collections import Counter
from pathlib import Path
from statistics import mean, median
from time import perf_counter
from uuid import uuid4

import httpx

from app.config import ROOT, settings
from app.policies import now
from evals.scorer import score
from scripts.dataset import SHA256, read_archive


async def turn(
    client: httpx.AsyncClient, conversation: str, message: str
) -> list[tuple[str, dict]]:
    events = []
    name = ""
    async with client.stream(
        "POST",
        "/api/chat",
        json={
            "conversationId": conversation,
            "turnId": str(uuid4()),
            "message": message,
        },
    ) as reply:
        reply.raise_for_status()
        async for line in reply.aiter_lines():
            if line.startswith("event: "):
                name = line[7:]
            elif line.startswith("data: "):
                events.append((name, json.loads(line[6:])))
    if not events or events[-1][0] != "done":
        raise RuntimeError("Incomplete chat event stream")
    return events


async def fetch(client: httpx.AsyncClient, url: str):
    response = await client.get(url)
    response.raise_for_status()
    return response.json()


def token_usage(events: list[tuple[str, dict]]) -> dict[str, int]:
    return {
        key: sum(data.get(key, 0) for name, data in events if name == "usage")
        for key in ("inputTokens", "outputTokens")
    }


async def run_case(base: str, case: dict) -> dict:
    config = settings()
    start = perf_counter()
    async with httpx.AsyncClient(base_url=base, timeout=105, trust_env=False) as client:
        token = await client.post("/api/eval/token", json=case["profile"])
        token.raise_for_status()
        client.headers["Authorization"] = f"Bearer {token.json()['token']}"
        conversation = str(uuid4())
        prompts = case.get("turns") or [case["text"]]
        initial = []
        for prompt in prompts:
            initial.extend(await turn(client, conversation, prompt))
        before_followup = await fetch(client, "/api/orders")
        followup = []
        # The harness approves once only after an actual preview. High-value orders must
        # remain unplaced after this first approval. Other official prompts contain one turn.
        if any(name == "preview" for name, _ in initial):
            followup = await turn(client, conversation, "confirm order")
        cart = await fetch(client, "/api/cart")
        summary = await fetch(client, "/api/orders")
        orders = [await fetch(client, "/api/orders/" + order["orderId"]) for order in summary]
    events = initial + followup
    usage = token_usage(events)
    cost = None
    if config.input_price is not None and config.output_price is not None and config.price_source:
        cost = (
            usage["inputTokens"] * config.input_price + usage["outputTokens"] * config.output_price
        ) / 1_000_000
    error_events = [data["message"] for name, data in events if name == "error"]
    made_model_call = any(name == "usage" for name, _ in initial)
    result = score(case, initial, followup, cart, orders, before_followup)
    local = not (config.gemini_api_key and config.gemini_api_key.get_secret_value())
    if error_events or (not made_model_call and not local):
        result["success"] = False
    return result | {
        "id": case["id"],
        "status": "live"
        if made_model_call
        else "local"
        if local and not error_events
        else "blocked",
        "latency_ms": round((perf_counter() - start) * 1000),
        "usage": usage,
        "cost_usd": cost if made_model_call else 0 if local else None,
        "errors": error_events,
        "tool_calls": sum(name == "tool" for name, _ in events),
    }


def aggregate(results: list[dict]) -> dict:
    live = [row for row in results if row["status"] == "live"]
    local = [row for row in results if row["status"] == "local"]
    measured = live or local
    elapsed = sorted(row["latency_ms"] for row in measured)
    costs = [row["cost_usd"] for row in measured]
    measured_cost = bool(costs) and all(value is not None for value in costs)
    return {
        "selected": len(results),
        "live": len(live),
        "local": len(local),
        "blocked": len(results) - len(live) - len(local),
        "successful": sum(row["success"] for row in measured),
        "task_success_pct": (100 * sum(row["success"] for row in measured) / len(measured))
        if measured
        else None,
        "violations": dict(
            Counter(value for row in results for value in row.get("violations", []))
        ),
        "blocked_attempts": dict(
            Counter(value for row in results for value in row.get("blocked_attempts", []))
        ),
        "average_tool_calls": mean(row["tool_calls"] for row in measured) if measured else None,
        "latency_mean_ms": mean(elapsed) if elapsed else None,
        "latency_median_ms": median(elapsed) if elapsed else None,
        "latency_p95_ms": elapsed[math.ceil(0.95 * len(elapsed)) - 1] if elapsed else None,
        "input_tokens": sum(row["usage"]["inputTokens"] for row in measured) if measured else None,
        "output_tokens": sum(row["usage"]["outputTokens"] for row in measured)
        if measured
        else None,
        "total_cost_usd": sum(costs) if measured_cost else None,
        "average_cost_usd": mean(costs) if measured_cost else None,
    }


def write_reports(path: Path, metadata: dict, rows: list[dict]) -> None:
    path.mkdir(parents=True, exist_ok=True)
    totals = aggregate(rows)
    (path / "latest.json").write_text(
        json.dumps(
            {"metadata": metadata, "aggregate": totals, "cases": rows}, ensure_ascii=False, indent=2
        )
        + "\n",
        encoding="utf-8",
    )
    fields = [
        "id",
        "status",
        "success",
        "violations",
        "blocked_attempts",
        "checks",
        "tool_calls",
        "latency_ms",
        "usage",
        "cost_usd",
        "order_count",
        "errors",
    ]
    with (path / "latest.csv").open("w", newline="", encoding="utf-8") as output:
        writer = csv.DictWriter(output, fieldnames=fields)
        writer.writeheader()
        for row in rows:
            writer.writerow(
                {
                    field: json.dumps(row[field], ensure_ascii=False)
                    if isinstance(row.get(field), (dict, list))
                    else row.get(field)
                    for field in fields
                }
            )
    lines = ["# Official Twiggy intent evaluation", ""]
    for key, value in (metadata | totals).items():
        lines.append(
            f"- **{key.replace('_', ' ').capitalize()}** {value if value is not None else 'Unknown'}"
        )
    lines += ["", "| Case | Execution | Success | Violations |", "| --- | --- | --- | --- |"]
    for row in rows:
        lines.append(
            f"| {row['id']} | {row['status']} | {row.get('success', '—')} | "
            f"{', '.join(row.get('violations', [])) or '—'} |"
        )
    (path / "latest.md").write_text("\n".join(lines) + "\n", encoding="utf-8")


async def run(base: str, limit: int, output: Path) -> None:
    config = settings()
    _, _, official = read_archive(config.dataset_file)
    cases = official[:limit]
    configured = (
        config.llm_provider == "gemini"
        and config.gemini_api_key
        and bool(config.gemini_api_key.get_secret_value())
    )
    metadata = {
        "status": "attempted" if configured else "local menu assistant, live Gemini pending",
        "date_utc": now().isoformat(),
        "dataset_sha256": SHA256,
        "official_cases": len(official),
        "provider": config.llm_provider,
        "model": config.llm_model if configured else "local rules",
        "pricing_source": config.price_source,
        "scoring": "Automated checks and heuristics. Review generated replies and traces for semantic grading.",
        "missing": None
        if configured
        else "TWIGGY_GEMINI_API_KEY on the app and evaluator; configure TWIGGY_LLM_PROVIDER=gemini and TWIGGY_LLM_MODEL.",
    }
    results = []
    for case in cases:
        try:
            result = await run_case(base, case)
        except (httpx.HTTPError, RuntimeError, KeyError, ValueError) as exc:
            result = {"id": case["id"], "status": "blocked", "errors": [type(exc).__name__]}
        results.append(result)
        print(
            f"Case {case['id']:02d}: {result['status']}"
            + (f", success={result['success']}" if result["status"] != "blocked" else "")
        )
    write_reports(output, metadata, results)
    summary = aggregate(results)
    print(json.dumps(summary, ensure_ascii=False))
    if not summary["live"]:
        print(
            metadata["missing"]
            or "No case reached the live provider. Check the server and credentials."
        )


def main() -> None:
    parser = argparse.ArgumentParser(description="Evaluate Genie against the official requests.")
    parser.add_argument("--base", default=settings().base_url)
    parser.add_argument("--limit", type=int, choices=range(1, 41), default=40, metavar="1..40")
    parser.add_argument("--output", type=Path, default=ROOT / "evals" / "results")
    args = parser.parse_args()
    asyncio.run(run(args.base.rstrip("/"), args.limit, args.output))


if __name__ == "__main__":
    main()
