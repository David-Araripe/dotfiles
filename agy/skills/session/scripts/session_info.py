#!/usr/bin/env python3
"""Zero-token /session info hook and standalone CLI for Antigravity (agy).

When invoked as a PreInvocation hook (no CLI arguments), reads the hook JSON
payload from stdin. On invocationNum == 0, if lastUserInput invokes /session,
parses transcriptPath and returns a user_markdown systemMessage with
terminationBehavior="terminate" so the report renders immediately without
calling the model.

Can also be run directly for testing or fallback:
  python3 session_info.py --transcript /path/to/transcript.jsonl [--conversation-id ID]
"""

from __future__ import annotations

import argparse
from datetime import datetime
import json
import re
import sys
from pathlib import Path
from typing import Any

TRIGGER_MARKER = "<!-- agy-session-info-hook-trigger -->"

# Default API-equivalent list prices in USD per 1M tokens:
# (uncached_input, cache_read_input, output)
# Users can override or add models via pricing.json in ~/.gemini/config/skills/session/.
DEFAULT_PRICING_PER_1M: dict[str, tuple[float, float, float]] = {
    "gemini-2.5-pro": (1.25, 0.3125, 10.00),
    "gemini-2.5-flash": (0.30, 0.075, 2.50),
    "gemini-2.5-flash-lite": (0.10, 0.025, 0.40),
    "gemini-3-pro": (2.00, 0.20, 12.00),
    "gemini-3-flash": (0.50, 0.05, 3.00),
    "claude-sonnet-4": (3.00, 0.30, 15.00),
    "claude-opus-4": (15.00, 1.50, 75.00),
    "claude-haiku-4": (0.80, 0.08, 4.00),
    "claude-3-7-sonnet": (3.00, 0.30, 15.00),
    "claude-3-5-sonnet": (3.00, 0.30, 15.00),
}

# Step types that represent internal/system metadata rather than tool results.
NON_TOOL_STEP_TYPES = {
    "USER_INPUT",
    "PLANNER_RESPONSE",
    "SYSTEM_MESSAGE",
    "EPHEMERAL_MESSAGE",
    "ERROR_MESSAGE",
    "CHECKPOINT",
    "CONVERSATION_HISTORY",
}


def strip_prompt_wrappers(text: str) -> str:
    """Strip Antigravity XML wrappers like <USER_REQUEST>...</USER_REQUEST>."""
    match = re.search(r"<USER_REQUEST>\s*(.*?)\s*</USER_REQUEST>", text, re.DOTALL)
    if match:
        return match.group(1).strip()
    cleaned = re.sub(
        r"<(?:ADDITIONAL_METADATA|USER_SETTINGS_CHANGE)>.*?</(?:ADDITIONAL_METADATA|USER_SETTINGS_CHANGE)>",
        "",
        text,
        flags=re.DOTALL,
    )
    return cleaned.strip()


def is_session_command(raw_input: str) -> bool:
    """Return True if the user input invokes the /session command."""
    if not raw_input:
        return False
    if TRIGGER_MARKER in raw_input:
        return True
    cleaned = strip_prompt_wrappers(raw_input)
    if not cleaned:
        return False
    first_line = next((line.strip() for line in cleaned.splitlines() if line.strip()), "")
    if re.fullmatch(r"/(?:session-info:)?session(?:\s+.*)?", cleaned, re.IGNORECASE):
        return True
    if re.fullmatch(r"/(?:session-info:)?session(?:\s+(?:--[a-z-]+|\S+))?", first_line, re.IGNORECASE):
        if re.match(r"^/(?:session-info:)?session(?:\s|$)", cleaned, re.IGNORECASE):
            return True
    return False


def load_pricing() -> dict[str, tuple[float, float, float]]:
    """Load default pricing merged with optional user pricing.json."""
    pricing = dict(DEFAULT_PRICING_PER_1M)
    skill_root = Path(__file__).resolve().parent.parent
    override_path = skill_root / "pricing.json"
    if override_path.is_file():
        try:
            raw = json.loads(override_path.read_text(encoding="utf-8"))
            if isinstance(raw, dict):
                for model_key, rates in raw.items():
                    if isinstance(rates, dict):
                        pricing[model_key.lower()] = (
                            float(rates.get("input", 0.0)),
                            float(rates.get("cache_read", 0.0)),
                            float(rates.get("output", 0.0)),
                        )
                    elif isinstance(rates, list) and len(rates) == 3:
                        pricing[model_key.lower()] = (
                            float(rates[0]),
                            float(rates[1]),
                            float(rates[2]),
                        )
        except Exception:
            pass
    return pricing


def lookup_price(
    model_name: str, pricing: dict[str, tuple[float, float, float]]
) -> tuple[float, float, float] | None:
    """Find best matching price tuple for a model string (exact, then longest prefix)."""
    if not model_name:
        return None
    lower = model_name.lower()
    if lower in pricing:
        return pricing[lower]
    matches = [k for k in pricing if lower.startswith(k)]
    if matches:
        best = max(matches, key=len)
        return pricing[best]
    return None


def parse_timestamp(ts: str | None) -> datetime | None:
    if not ts:
        return None
    try:
        return datetime.fromisoformat(ts.replace("Z", "+00:00"))
    except Exception:
        return None


def format_duration(start: datetime | None, end: datetime | None) -> str | None:
    if not start or not end:
        return None
    total_seconds = max(0, int((end - start).total_seconds()))
    hours, rem = divmod(total_seconds, 3600)
    minutes, seconds = divmod(rem, 60)
    if hours:
        return f"{hours}h {minutes}m {seconds}s"
    if minutes:
        return f"{minutes}m {seconds}s"
    return f"{seconds}s"


def analyze_transcript(
    transcript_path: str,
    conversation_id: str | None = None,
    fallback_model: str | None = None,
) -> dict[str, Any]:
    path = Path(transcript_path) if transcript_path else None
    steps: list[dict[str, Any]] = []
    if path and path.is_file():
        with path.open("r", encoding="utf-8", errors="replace") as fh:
            for line in fh:
                line = line.strip()
                if not line:
                    continue
                try:
                    steps.append(json.loads(line))
                except json.JSONDecodeError:
                    continue

    pricing = load_pricing()

    user_msgs = 0
    assistant_msgs = 0
    tool_calls = 0
    tool_results = 0
    system_steps = 0

    uncached_input = 0
    cached_input = 0
    output_tokens = 0
    last_context_tokens = 0

    prev_cache_read = 0
    cache_drops = 0
    cache_dropped_tokens = 0

    models_seen: dict[str, int] = {}
    first_ts: datetime | None = None
    last_ts: datetime | None = None

    total_cost = 0.0
    rebilled_cost = 0.0
    priced_calls = 0
    unpriced_models: set[str] = set()

    for step in steps:
        ts = parse_timestamp(step.get("created_at"))
        if ts:
            if first_ts is None or ts < first_ts:
                first_ts = ts
            if last_ts is None or ts > last_ts:
                last_ts = ts

        step_type = str(step.get("type") or "")
        source = str(step.get("source") or "")

        if step_type == "USER_INPUT":
            if not is_session_command(str(step.get("content") or "")):
                user_msgs += 1
        elif step_type == "PLANNER_RESPONSE":
            assistant_msgs += 1
            calls = step.get("tool_calls")
            if isinstance(calls, list):
                tool_calls += len(calls)

            inp = int(step.get("input_tokens") or 0)
            cache = int(step.get("cache_read_tokens") or 0)
            out = int(step.get("output_tokens") or 0)

            uncached_input += inp
            cached_input += cache
            output_tokens += out
            last_context_tokens = inp + cache

            dropped = 0
            if prev_cache_read > 0 and cache < prev_cache_read:
                dropped = prev_cache_read - cache
                # Ignore tiny token jitter (< 512 tokens) from block boundaries.
                if dropped >= 512:
                    cache_drops += 1
                    cache_dropped_tokens += dropped
                else:
                    dropped = 0
            if cache > 0 or inp > 0:
                prev_cache_read = cache

            model = str(step.get("model") or fallback_model or "").strip()
            if model:
                models_seen[model] = models_seen.get(model, 0) + 1

            rates = lookup_price(model, pricing)
            if rates is not None:
                in_rate, cache_rate, out_rate = rates
                total_cost += (
                    inp * in_rate + cache * cache_rate + out * out_rate
                ) / 1_000_000.0
                if dropped > 0:
                    rebilled_cost += dropped * max(0.0, in_rate - cache_rate) / 1_000_000.0
                priced_calls += 1
            elif model:
                unpriced_models.add(model)
        elif source == "MODEL" and step_type not in NON_TOOL_STEP_TYPES:
            tool_results += 1
        else:
            system_steps += 1

    total_input = uncached_input + cached_input
    total_tokens = total_input + output_tokens
    cache_pct = (cached_input / total_input * 100.0) if total_input > 0 else 0.0

    # Derive conversation ID from path if not explicitly supplied.
    resolved_id = conversation_id or ""
    if not resolved_id and path:
        parts = path.parts
        if "brain" in parts:
            idx = parts.index("brain")
            if idx + 1 < len(parts):
                resolved_id = parts[idx + 1]

    return {
        "file": str(path) if path else "(unknown)",
        "file_exists": bool(path and path.is_file()),
        "id": resolved_id or "(unknown)",
        "models": models_seen,
        "fallback_model": fallback_model or "",
        "duration": format_duration(first_ts, last_ts),
        "messages_total": user_msgs + assistant_msgs + tool_results,
        "steps_total": len(steps),
        "user_msgs": user_msgs,
        "assistant_msgs": assistant_msgs,
        "tool_calls": tool_calls,
        "tool_results": tool_results,
        "system_steps": system_steps,
        "input_tokens": total_input,
        "cached_tokens": cached_input,
        "uncached_tokens": uncached_input,
        "cache_pct": cache_pct,
        "output_tokens": output_tokens,
        "total_tokens": total_tokens,
        "last_context_tokens": last_context_tokens,
        "cache_drops": cache_drops,
        "cache_dropped_tokens": cache_dropped_tokens,
        "total_cost": total_cost,
        "rebilled_cost": rebilled_cost,
        "priced_calls": priced_calls,
        "unpriced_models": sorted(unpriced_models),
    }


def format_markdown(stats: dict[str, Any]) -> str:
    models: dict[str, int] = stats["models"]
    if models:
        model_str = ", ".join(
            f"`{m}` ({c})" if len(models) > 1 else f"`{m}`"
            for m, c in sorted(models.items(), key=lambda kv: -kv[1])
        )
    elif stats["fallback_model"]:
        model_str = f"`{stats['fallback_model']}`"
    else:
        model_str = "`unknown`"

    lines = [
        "### Session Info",
        "",
        f"**File:** `{stats['file']}`",
        f"**ID:** `{stats['id']}`",
        f"**Model:** {model_str}",
    ]
    if stats["duration"]:
        lines.append(f"**Duration:** {stats['duration']}")

    lines.extend([
        "",
        "**Messages**",
        f"- Total: `{stats['messages_total']:,}`"
        + (
            f" *(+{stats['system_steps']} system)*"
            if stats["system_steps"] > 0
            else ""
        ),
        f"- User: `{stats['user_msgs']:,}`",
        f"- Assistant: `{stats['assistant_msgs']:,}`",
        f"- Tools: `{stats['tool_calls']:,}` calls, `{stats['tool_results']:,}` results",
        "",
        "**Tokens**",
        f"- Input: `{stats['input_tokens']:,}`",
        f"  - Cached: `{stats['cached_tokens']:,}` (`{stats['cache_pct']:.1f}%`)",
        f"  - Uncached: `{stats['uncached_tokens']:,}`",
        f"- Output: `{stats['output_tokens']:,}`",
        f"- Total: `{stats['total_tokens']:,}`",
    ])
    if stats["last_context_tokens"] > 0:
        lines.append(f"- Context (last call): `{stats['last_context_tokens']:,}`")

    lines.extend(["", "**Cost (est. API-equivalent)**"])
    if stats["priced_calls"] > 0:
        suffix = (
            f" *(excludes unpriced: {', '.join(stats['unpriced_models'])})*"
            if stats["unpriced_models"]
            else ""
        )
        lines.append(f"- Total: `${stats['total_cost']:.3f}`{suffix}")
        if stats["cache_drops"] > 0:
            lines.append(
                f"- Cache Re-billed: `${stats['rebilled_cost']:.3f}` "
                f"(`{stats['cache_dropped_tokens']:,}` tokens, `{stats['cache_drops']}` drops)"
            )
    else:
        if stats["unpriced_models"]:
            lines.append(
                f"- Total: `N/A` *(no list rate configured for `{'`, `'.join(stats['unpriced_models'])}`; "
                "add rates to `~/.gemini/config/skills/session/pricing.json`)*"
            )
        else:
            lines.append("- Total: `$0.000` *(no model calls yet)*")
        if stats["cache_drops"] > 0:
            lines.append(
                f"- Cache Drops: `{stats['cache_drops']}` (`{stats['cache_dropped_tokens']:,}` tokens)"
            )

    if not stats["file_exists"]:
        lines.extend(["", "> Transcript file not yet created on disk."])

    return "\n".join(lines)


def run_hook() -> int:
    raw = sys.stdin.read()
    if not raw.strip():
        print("{}")
        return 0

    try:
        payload = json.loads(raw)
    except json.JSONDecodeError:
        print("{}")
        return 0

    # Only intercept at the start of a user turn (invocationNum == 0).
    if int(payload.get("invocationNum") or 0) != 0:
        print("{}")
        return 0

    last_user_input = str(payload.get("lastUserInput") or "")
    if not is_session_command(last_user_input):
        print("{}")
        return 0

    transcript_path = str(payload.get("transcriptPath") or "")
    conversation_id = str(payload.get("conversationId") or "")
    model_name = str(payload.get("modelName") or "")

    # Fallback: construct transcript path from artifactDirectoryPath if transcriptPath is empty.
    if not transcript_path and payload.get("artifactDirectoryPath"):
        candidate = (
            Path(payload["artifactDirectoryPath"])
            / ".system_generated"
            / "logs"
            / "transcript.jsonl"
        )
        transcript_path = str(candidate)

    stats = analyze_transcript(
        transcript_path=transcript_path,
        conversation_id=conversation_id,
        fallback_model=model_name,
    )
    markdown = format_markdown(stats)

    response = {
        "injectSteps": [
            {
                "systemMessage": {
                    "systemMessage": "",
                    "metadata": {
                        "user_markdown": markdown,
                    },
                }
            }
        ],
        "terminationBehavior": "terminate",
    }
    print(json.dumps(response))
    return 0


def main() -> int:
    if len(sys.argv) == 1:
        return run_hook()

    parser = argparse.ArgumentParser(description="Print Antigravity session stats.")
    parser.add_argument("--transcript", required=True, help="Path to transcript.jsonl")
    parser.add_argument("--conversation-id", default="", help="Conversation UUID")
    parser.add_argument("--model", default="", help="Fallback model name")
    parser.add_argument("--json", action="store_true", help="Output raw stats JSON")
    args = parser.parse_args()

    stats = analyze_transcript(
        transcript_path=args.transcript,
        conversation_id=args.conversation_id or None,
        fallback_model=args.model or None,
    )
    if args.json:
        print(json.dumps(stats, indent=2))
    else:
        print(format_markdown(stats))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
