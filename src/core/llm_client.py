"""Lightweight OpenAI-compatible LLM client with vision, tool calling, and usage tracking."""

from __future__ import annotations

import json
import logging
import sys
import time
from dataclasses import dataclass, field
from typing import Any

from openai import OpenAI

from src.config import Settings
from src.core.sentinel import scrub_sensitive_text
from src.vision.screen import EncodedImage

_LOG = logging.getLogger(__name__)


@dataclass(frozen=True)
class ToolCallRequest:
    id: str
    name: str
    arguments: dict[str, Any]


@dataclass(frozen=True)
class LLMResponse:
    content: str
    elapsed_sec: float
    model: str
    tool_calls: list[ToolCallRequest] = field(default_factory=list)
    prompt_tokens: int | None = None
    completion_tokens: int | None = None
    reasoning_tokens: int | None = None
    total_tokens: int | None = None
    finish_reason: str | None = None

    @property
    def summary_stats(self) -> str:
        parts = [f"{self.elapsed_sec:.2f}s"]
        if self.total_tokens is not None:
            if self.reasoning_tokens:
                parts.append(f"{self.total_tokens} tok (r:{self.reasoning_tokens})")
            else:
                parts.append(f"{self.total_tokens} tok")
        return " · ".join(parts)


def _extract_usage(resp: Any) -> tuple[int | None, int | None, int | None, int | None]:
    usage = getattr(resp, "usage", None)
    if not usage:
        return None, None, None, None
    prompt_tokens = getattr(usage, "prompt_tokens", None)
    completion_tokens = getattr(usage, "completion_tokens", None)
    total_tokens = getattr(usage, "total_tokens", None)
    details = getattr(usage, "completion_tokens_details", None)
    reasoning_tokens = getattr(details, "reasoning_tokens", None) if details else None
    return prompt_tokens, completion_tokens, reasoning_tokens, total_tokens


def _parse_tool_calls(message: Any) -> list[ToolCallRequest]:
    raw_calls = getattr(message, "tool_calls", None) or []
    parsed: list[ToolCallRequest] = []
    for idx, call in enumerate(raw_calls):
        fn = getattr(call, "function", None)
        if fn is None:
            continue
        name = str(getattr(fn, "name", "") or "").strip()
        if not name:
            continue
        raw_args = getattr(fn, "arguments", "{}") or "{}"
        if isinstance(raw_args, dict):
            args = raw_args
        else:
            try:
                args = json.loads(str(raw_args))
                if not isinstance(args, dict):
                    args = {}
            except json.JSONDecodeError:
                args = {}
        call_id = str(getattr(call, "id", f"call_{idx}"))
        parsed.append(ToolCallRequest(id=call_id, name=name, arguments=args))
    return parsed


class LLMClient:
    """Thin wrapper over OpenAI Python SDK for OpenAI-compatible endpoints."""

    def __init__(self, settings: Settings, *, timeout: float = 60.0, audit_store: Any = None) -> None:
        self.settings = settings
        self._audit_store = audit_store
        self.client = OpenAI(
            api_key=settings.llm_api_key,
            base_url=settings.llm_base_url,
            timeout=timeout,
            max_retries=1,
        )

    def set_audit_store(self, store: Any) -> None:
        self._audit_store = store

    def _log_usage(
        self,
        *,
        finish_reason: str | None,
        prompt_tokens: int | None,
        reasoning_tokens: int | None,
        completion_tokens: int | None,
        content_len: int,
        has_tool_calls: bool,
        elapsed: float,
        attempt: int,
        max_tokens: int,
    ) -> None:
        msg = (
            f"[LLM] attempt={attempt} max_tok={max_tokens} finish={finish_reason} "
            f"prompt={prompt_tokens} reasoning={reasoning_tokens} completion={completion_tokens} "
            f"content_len={content_len} tool_calls={has_tool_calls} elapsed={elapsed:.2f}s"
        )
        print(scrub_sensitive_text(msg), file=sys.stderr, flush=True)
        if self._audit_store is not None and (content_len == 0 and not has_tool_calls):
            try:
                self._audit_store.record_audit("llm", "chat", self.settings.llm_model, "EMPTY", str(finish_reason or "EMPTY"), msg)
            except Exception as exc:
                _LOG.warning("Failed to write LLM audit_log: %s", exc)

    def list_models(self) -> list[str]:
        """List available model IDs from /v1/models (if supported by endpoint)."""
        response = self.client.models.list()
        models = [m.id for m in getattr(response, "data", []) if getattr(m, "id", None)]
        return sorted(set(models))

    def chat(
        self,
        prompt: str,
        *,
        encoded_image: EncodedImage | None = None,
        system_prompt: str | None = None,
        history: list[dict[str, Any]] | None = None,
        tools: list[dict[str, Any]] | None = None,
        tool_choice: str | None = None,
        max_tokens: int | None = None,
        temperature: float = 0.2,
        model: str | None = None,
        extra_body: dict[str, Any] | None = None,
        use_reasoning_effort: bool = True,
    ) -> LLMResponse:
        """Send a text, vision, or tool-calling chat completion request."""
        target_model = model or self.settings.llm_model
        is_vision = encoded_image is not None
        if max_tokens is None:
            max_tokens = 2048 if is_vision else 1536
        else:
            # Enforce safe floor so reasoning_tokens never starve text/vision output
            min_floor = 2048 if is_vision else 1536
            if max_tokens < min_floor:
                max_tokens = min_floor

        messages: list[dict[str, Any]] = []
        if system_prompt:
            messages.append({"role": "system", "content": scrub_sensitive_text(system_prompt)})
        if history:
            for item in history:
                if item.get("role") in {"user", "assistant", "tool"}:
                    content_val = item.get("content")
                    if isinstance(content_val, str):
                        messages.append({**item, "content": scrub_sensitive_text(content_val)})
                    else:
                        messages.append(item)

        safe_prompt = scrub_sensitive_text(prompt)
        if encoded_image is not None:
            user_content: Any = [
                {"type": "text", "text": safe_prompt},
                {
                    "type": "image_url",
                    "image_url": {"url": encoded_image.data_url},
                },
            ]
        else:
            user_content = safe_prompt
        messages.append({"role": "user", "content": user_content})

        kwargs: dict[str, Any] = {
            "model": target_model,
            "messages": messages,
            "max_tokens": max_tokens,
            "temperature": temperature,
        }
        if tools:
            kwargs["tools"] = tools
            if tool_choice:
                kwargs["tool_choice"] = tool_choice

        merged_extra: dict[str, Any] = {}
        if use_reasoning_effort and self.settings.reasoning_effort:
            merged_extra["reasoning_effort"] = self.settings.reasoning_effort
        if extra_body:
            merged_extra.update(extra_body)
        if merged_extra:
            kwargs["extra_body"] = merged_extra

        last_res: LLMResponse | None = None
        cur_max_tokens = int(max_tokens)
        for attempt in (1, 2):
            kwargs["max_tokens"] = cur_max_tokens
            if attempt == 2:
                # Retry with expanded token budget + minimal reasoning effort
                retry_extra = dict(merged_extra)
                retry_extra["reasoning_effort"] = "minimal"
                kwargs["extra_body"] = retry_extra

            t0 = time.perf_counter()
            try:
                resp = self.client.chat.completions.create(**kwargs)
            except Exception as exc:
                err_detail = scrub_sensitive_text(f"{type(exc).__name__}: {exc}")
                print(f"[LLM] ERROR attempt={attempt} max_tok={cur_max_tokens} {err_detail}", file=sys.stderr, flush=True)
                if self._audit_store is not None:
                    try:
                        self._audit_store.record_audit("llm", "chat", target_model, "ERROR", "FAIL", err_detail)
                    except Exception:
                        pass
                raise
            elapsed = time.perf_counter() - t0

            choice = resp.choices[0]
            content = (choice.message.content or "").strip()
            tool_calls = _parse_tool_calls(choice.message)
            p_tok, c_tok, r_tok, t_tok = _extract_usage(resp)
            finish_reason = getattr(choice, "finish_reason", None)

            self._log_usage(
                finish_reason=finish_reason,
                prompt_tokens=p_tok,
                reasoning_tokens=r_tok,
                completion_tokens=c_tok,
                content_len=len(content),
                has_tool_calls=bool(tool_calls),
                elapsed=elapsed,
                attempt=attempt,
                max_tokens=cur_max_tokens,
            )

            last_res = LLMResponse(
                content=content,
                elapsed_sec=elapsed,
                model=target_model,
                tool_calls=tool_calls,
                prompt_tokens=p_tok,
                completion_tokens=c_tok,
                reasoning_tokens=r_tok,
                total_tokens=t_tok,
                finish_reason=finish_reason,
            )

            if content or tool_calls:
                return last_res

            # Empty output without tool_calls -> retry once with 1.5x max_tokens
            if attempt == 1:
                bumped = max(int(cur_max_tokens * 1.5), 3072 if is_vision else 2304)
                cur_max_tokens = min(bumped, 4096)
                _LOG.warning(
                    "LLM returned empty content (finish=%s, reasoning=%s); retrying with max_tokens=%d reasoning_effort=minimal",
                    finish_reason,
                    r_tok,
                    cur_max_tokens,
                )

        assert last_res is not None
        return last_res

    def chat_text(
        self,
        prompt: str,
        *,
        system_prompt: str | None = None,
        max_tokens: int = 1536,
        temperature: float = 0.2,
    ) -> tuple[str, float]:
        res = self.chat(
            prompt,
            system_prompt=system_prompt,
            max_tokens=max_tokens,
            temperature=temperature,
        )
        return res.content, res.elapsed_sec

    def chat_vision(
        self,
        prompt: str,
        encoded_image: EncodedImage,
        *,
        system_prompt: str | None = None,
        max_tokens: int = 2048,
        temperature: float = 0.2,
    ) -> tuple[str, float]:
        res = self.chat(
            prompt,
            encoded_image=encoded_image,
            system_prompt=system_prompt,
            max_tokens=max_tokens,
            temperature=temperature,
        )
        return res.content, res.elapsed_sec
