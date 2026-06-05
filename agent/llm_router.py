"""
agent/llm_router.py

LLMRouter: Automatic model fallback + full conversation checkpointing.

How model switching works:
  - Every generate() call passes the FULL history (all turns so far).
  - When a model hits 429, it goes on cooldown and the SAME history is
    immediately replayed to the next available model — no turns are lost.
  - The new model sees everything the previous one did and resumes seamlessly.
  - Models that return 404/403 (not found / not supported) are permanently
    disabled for the session so the router never tries them again.
  - Transient network errors (connection reset, timeout) are retried on the
    same model with a short backoff — they are not the model's fault.

How checkpointing works:
  - After every turn, the orchestrator calls router.save_checkpoint(path, history, turn).
  - On restart, router.load_checkpoint(path) returns the saved history + turn number.
  - History is serialized to plain JSON (no Gemini SDK objects needed to reload).

Free-tier models only, ordered by decreasing capability (strongest first):
  1. gemini-2.5-pro          —  5 RPM, 100 RPD  <- best reasoning, try first
  2. gemini-2.5-flash        — 10 RPM, 250 RPD  <- fast, capable fallback
  3. gemini-2.5-flash-lite   — 15 RPM, 1000 RPD <- last resort

Rationale: this agent does complex code reasoning. A stronger model solving
the issue in fewer turns is better than a weaker model burning quota failing.

All three confirmed free tier as of 2026. gemini-2.0-* models were
deprecated Feb 2026 and retired March 3 2026 — do not add them back.
"""

import json
import os
import re
import time
import threading
from dataclasses import dataclass, field
from typing import Optional
from google.genai import types
from rich.console import Console

try:
    import httpx
    _HTTPX_AVAILABLE = True
except ImportError:
    _HTTPX_AVAILABLE = False

try:
    import httpcore
    _HTTPCORE_AVAILABLE = True
except ImportError:
    _HTTPCORE_AVAILABLE = False

console = Console()

MODEL_PRIORITY = [
    "gemini-2.5-pro",          #  5 RPM, 100 RPD — strongest, try first
    "gemini-2.5-flash",        # 10 RPM, 250 RPD — fast fallback
    "gemini-2.5-flash-lite",   # 15 RPM, 1000 RPD — last resort
]

DEFAULT_COOLDOWN_SECS = 65
NETWORK_RETRY_WAIT    = 5    # seconds to wait before retrying after a network error
NETWORK_MAX_RETRIES   = 3    # max consecutive network retries per model per turn


@dataclass
class ModelState:
    name: str
    available: bool = True
    disabled: bool = False        # True = permanently skip (404 / unsupported)
    cooldown_until: float = 0.0
    total_calls: int = 0
    total_errors: int = 0

    def is_available(self) -> bool:
        if self.disabled:
            return False
        if self.available:
            return True
        if time.time() >= self.cooldown_until:
            self.available = True
            return True
        return False

    def put_on_cooldown(self, seconds: int):
        self.available = False
        self.cooldown_until = time.time() + seconds
        self.total_errors += 1

    def disable_permanently(self):
        """Called when model returns 404 / NOT_FOUND / PERMISSION_DENIED."""
        self.disabled = True
        self.available = False
        self.total_errors += 1

    def cooldown_remaining(self) -> float:
        return max(0.0, self.cooldown_until - time.time())


class LLMRouter:
    """
    Wraps the Gemini client. Provides:
      - Automatic model fallback on 429 / RESOURCE_EXHAUSTED
      - Permanent skip for 404 / unsupported models
      - Retry with backoff for transient network errors (WinError 10054, timeouts, etc.)
      - Conversation checkpointing (save/load history as JSON)
    """

    def __init__(self, client, model_list: list[str] = None):
        self.client = client
        self._lock = threading.Lock()
        model_list = model_list or MODEL_PRIORITY
        self.models: list[ModelState] = [ModelState(name=m) for m in model_list]
        console.print(
            f"  [cyan]LLMRouter:[/cyan] Loaded {len(self.models)} models → "
            + " → ".join(m.name for m in self.models)
        )

    # ──────────────────────────────────────────────────────────────────────────
    # Core generate — model switching happens here
    # ──────────────────────────────────────────────────────────────────────────

    def generate(self, contents, config, max_attempts: int = None) -> object:
        """
        Call generate_content with automatic model fallback.

        Error handling:
          - 429 / quota   → put model on cooldown, try next model immediately
          - 404 / 403     → disable model permanently, try next model
          - network error → retry same model up to NETWORK_MAX_RETRIES times
                            with NETWORK_RETRY_WAIT seconds between attempts
          - other         → re-raise immediately (real bug)
        """
        max_attempts = max_attempts or (len(self.models) * 4)
        network_retries = 0   # consecutive network error counter for current model

        for attempt in range(max_attempts):
            model = self._pick_model()
            if model is None:
                active = [m for m in self.models if not m.disabled]
                if not active:
                    raise RuntimeError(
                        "LLMRouter: All models are permanently disabled (404/unsupported). "
                        "Update MODEL_PRIORITY in llm_router.py with valid model names."
                    )
                wait = self._shortest_cooldown()
                console.print(
                    f"  [yellow]⚠ All models on cooldown — waiting {wait:.0f}s...[/yellow]"
                )
                time.sleep(wait + 1)
                network_retries = 0
                continue

            try:
                model.total_calls += 1
                console.print(f"  [dim]→ model: {model.name}[/dim]")
                result = self.client.models.generate_content(
                    model=model.name,
                    contents=contents,
                    config=config,
                )
                network_retries = 0   # successful call resets the counter
                return result

            except Exception as e:
                err_str = str(e)
                exc_type = type(e).__name__

                if self._is_rate_limit(err_str):
                    wait = self._parse_retry_delay(err_str)
                    console.print(
                        f"  [yellow]⚠ Rate limit on [bold]{model.name}[/bold] "
                        f"(cooldown {wait}s) — switching model...[/yellow]"
                    )
                    model.put_on_cooldown(wait)
                    network_retries = 0
                    continue

                elif self._is_server_error(err_str):
                    network_retries += 1
                    if network_retries <= NETWORK_MAX_RETRIES:
                        wait = NETWORK_RETRY_WAIT * network_retries
                        console.print(
                            f"  [yellow]⚠ Server error on [bold]{model.name}[/bold] "
                            f"(503 UNAVAILABLE) — retry {network_retries}/{NETWORK_MAX_RETRIES} "
                            f"in {wait}s...[/yellow]"
                        )
                        time.sleep(wait)
                        continue
                    else:
                        console.print(
                            f"  [red]✗ {NETWORK_MAX_RETRIES} consecutive 503s "
                            f"on [bold]{model.name}[/bold] — switching model...[/red]"
                        )
                        model.put_on_cooldown(60)
                        network_retries = 0
                        continue

                elif self._is_not_found(err_str):
                    console.print(
                        f"  [red]✗ Model [bold]{model.name}[/bold] not available "
                        f"(404/unsupported) — disabling permanently.[/red]"
                    )
                    model.disable_permanently()
                    network_retries = 0
                    continue

                elif self._is_network_error(e, err_str):
                    network_retries += 1
                    if network_retries <= NETWORK_MAX_RETRIES:
                        wait = NETWORK_RETRY_WAIT * network_retries   # 5s, 10s, 15s
                        console.print(
                            f"  [yellow]⚠ Network error on [bold]{model.name}[/bold] "
                            f"({exc_type}) — retry {network_retries}/{NETWORK_MAX_RETRIES} "
                            f"in {wait}s...[/yellow]"
                        )
                        time.sleep(wait)
                        # Don't advance attempt counter — retry same model
                        continue
                    else:
                        # Too many consecutive network failures — try next model
                        console.print(
                            f"  [red]✗ {NETWORK_MAX_RETRIES} consecutive network errors "
                            f"on [bold]{model.name}[/bold] — switching model...[/red]"
                        )
                        model.put_on_cooldown(30)   # brief cooldown, not permanent
                        network_retries = 0
                        continue

                else:
                    raise   # unexpected error — propagate immediately

        raise RuntimeError(
            "LLMRouter: All models exhausted after max attempts. Check your API quotas."
        )

    # ──────────────────────────────────────────────────────────────────────────
    # Checkpointing — save & load conversation history to disk
    # ──────────────────────────────────────────────────────────────────────────

    def save_checkpoint(self, path: str, history: list, turn: int, meta: dict = None):
        os.makedirs(os.path.dirname(path), exist_ok=True)
        serialized = _serialize_history(history)
        data = {
            "turn": turn,
            "history": serialized,
            "meta": meta or {},
            "model_states": [
                {
                    "name": m.name,
                    "total_calls": m.total_calls,
                    "total_errors": m.total_errors,
                    "disabled": m.disabled,
                }
                for m in self.models
            ],
        }
        tmp = path + ".tmp"
        with open(tmp, "w") as f:
            json.dump(data, f, indent=2)
        os.replace(tmp, path)

    def load_checkpoint(self, path: str) -> Optional[dict]:
        if not os.path.exists(path):
            return None

        with open(path) as f:
            data = json.load(f)

        for saved in data.get("model_states", []):
            for m in self.models:
                if m.name == saved["name"] and saved.get("disabled"):
                    m.disable_permanently()

        history = _deserialize_history(data["history"])
        console.print(
            f"  [green]✓ Checkpoint loaded:[/green] turn {data['turn']}, "
            f"{len(history)} history entries"
        )
        return {
            "turn": data["turn"],
            "history": history,
            "meta": data.get("meta", {}),
        }

    # ──────────────────────────────────────────────────────────────────────────
    # Status
    # ──────────────────────────────────────────────────────────────────────────

    def status(self) -> str:
        lines = []
        for m in self.models:
            if m.disabled:
                lines.append(f"  ✗  {m.name} — disabled (not found/unsupported)")
            elif m.is_available():
                lines.append(f"  ✅ {m.name} — available (calls: {m.total_calls})")
            else:
                lines.append(
                    f"  ⏸  {m.name} — cooldown {m.cooldown_remaining():.0f}s "
                    f"(errors: {m.total_errors})"
                )
        return "\n".join(lines)

    # ──────────────────────────────────────────────────────────────────────────
    # Private
    # ──────────────────────────────────────────────────────────────────────────

    def _pick_model(self) -> Optional[ModelState]:
        with self._lock:
            for m in self.models:
                if m.is_available():
                    return m
        return None

    def _shortest_cooldown(self) -> float:
        with self._lock:
            remaining = [m.cooldown_remaining() for m in self.models if not m.disabled]
        return min(remaining) if remaining else DEFAULT_COOLDOWN_SECS

    @staticmethod
    def _is_server_error(err_str: str) -> bool:
        return (
            "503" in err_str
            or "UNAVAILABLE" in err_str
            or "high demand" in err_str.lower()
            or "502" in err_str
            or "500" in err_str
        )

    @staticmethod
    def _is_rate_limit(err_str: str) -> bool:
        return (
            "429" in err_str
            or "RESOURCE_EXHAUSTED" in err_str
            or "quota" in err_str.lower()
        )

    @staticmethod
    def _is_not_found(err_str: str) -> bool:
        return (
            "404" in err_str
            or "NOT_FOUND" in err_str
            or "not supported for generateContent" in err_str
            or "403" in err_str
            or "PERMISSION_DENIED" in err_str
        )

    @staticmethod
    def _is_network_error(exc: Exception, err_str: str) -> bool:
        """
        Detect transient network failures that are safe to retry:
          - httpx.ReadError / ConnectError / TimeoutException (includes WinError 10054)
          - httpcore equivalents
          - Generic connection-reset / timeout keywords
        """
        # Check by exception type name (works even if httpx not imported at top)
        transient_types = {
            "ReadError", "ConnectError", "TimeoutException",
            "RemoteProtocolError", "LocalProtocolError",
            "ConnectTimeout", "ReadTimeout", "WriteTimeout",
            "PoolTimeout", "NetworkError",
        }
        if type(exc).__name__ in transient_types:
            return True

        # Check httpx exception hierarchy if available
        if _HTTPX_AVAILABLE:
            if isinstance(exc, (httpx.ReadError, httpx.ConnectError,
                                httpx.TimeoutException, httpx.NetworkError)):
                return True

        # Check httpcore exception hierarchy if available (bubbles up before httpx wraps it)
        if _HTTPCORE_AVAILABLE:
            if isinstance(exc, (httpcore.ReadError, httpcore.ConnectError,
                                httpcore.TimeoutException, httpcore.NetworkError,
                                httpcore.RemoteProtocolError)):
                return True

        # Fallback: check error string keywords
        network_keywords = [
            "10054",            # WinError: connection forcibly closed
            "10053",            # WinError: connection aborted
            "connection reset",
            "forcibly closed",
            "connection aborted",
            "broken pipe",
            "timed out",
            "timeout",
            "ssl",
            "eof occurred",
        ]
        err_lower = err_str.lower()
        return any(kw in err_lower for kw in network_keywords)

    @staticmethod
    def _parse_retry_delay(err_str: str) -> int:
        match = re.search(r'retryDelay.*?(\d+)s', err_str)
        return int(match.group(1)) + 5 if match else DEFAULT_COOLDOWN_SECS


# ──────────────────────────────────────────────────────────────────────────────
# History serialization helpers
# ──────────────────────────────────────────────────────────────────────────────

def _serialize_history(history: list) -> list:
    result = []
    for content in history:
        parts = []
        for part in content.parts:
            if part.text is not None:
                parts.append({"type": "text", "text": part.text})
            elif part.function_call is not None:
                fc = part.function_call
                parts.append({
                    "type": "function_call",
                    "name": fc.name,
                    "args": dict(fc.args) if fc.args else {},
                })
            elif part.function_response is not None:
                fr = part.function_response
                parts.append({
                    "type": "function_response",
                    "name": fr.name,
                    "response": fr.response,
                })
        result.append({"role": content.role, "parts": parts})
    return result


def _deserialize_history(data: list) -> list:
    history = []
    for entry in data:
        parts = []
        for p in entry["parts"]:
            if p["type"] == "text":
                parts.append(types.Part(text=p["text"]))
            elif p["type"] == "function_call":
                parts.append(types.Part(
                    function_call=types.FunctionCall(
                        name=p["name"],
                        args=p["args"],
                    )
                ))
            elif p["type"] == "function_response":
                parts.append(types.Part(
                    function_response=types.FunctionResponse(
                        name=p["name"],
                        response=p["response"],
                    )
                ))
        history.append(types.Content(role=entry["role"], parts=parts))
    return history
