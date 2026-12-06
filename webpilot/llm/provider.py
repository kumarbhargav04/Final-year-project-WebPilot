"""Unified Multimodal LLM Client supporting Gemini, OpenAI, Anthropic, OpenAI-compatible, and Local fallback."""

from __future__ import annotations

import json
import re
from typing import Any, Optional

import httpx

from webpilot.config import settings


def _extract_json_object(raw_text: str) -> dict[str, Any]:
    """Parse JSON from LLM output, handling markdown code fences cleanly."""
    text = raw_text.strip()
    fence_match = re.search(r"```(?:json)?\s*([\s\S]*?)```", text, flags=re.IGNORECASE)
    if fence_match:
        text = fence_match.group(1).strip()
    try:
        parsed = json.loads(text)
        return parsed if isinstance(parsed, dict) else {"data": parsed}
    except json.JSONDecodeError:
        start = text.find("{")
        end = text.rfind("}")
        if start != -1 and end != -1 and end > start:
            parsed = json.loads(text[start : end + 1])
            return parsed if isinstance(parsed, dict) else {"data": parsed}
        raise


class MultimodalLLMClient:
    """Async multimodal client sending DOM + Accessibility context + screenshots to LLMs."""

    def __init__(self, provider_override: Optional[str] = None) -> None:
        self.provider = settings.get_effective_provider(provider_override)
        self.model = settings.get_model(self.provider)
        self.api_key = settings.get_api_key(self.provider)

    @property
    def is_remote_enabled(self) -> bool:
        if self.provider == "local":
            return False
        if self.provider == "openai_compatible":
            return bool(settings.openai_compatible_base_url)
        return bool(self.api_key)

    async def complete_json(
        self,
        system_prompt: str,
        user_prompt: str,
        image_b64: Optional[str] = None,
        image_mime: str = "image/jpeg",
        temperature: float = 0.1,
    ) -> dict[str, Any]:
        """Send text + optional screenshot to configured multimodal LLM and parse JSON."""
        if not self.is_remote_enabled:
            raise RuntimeError(f"No API key configured for provider '{self.provider}'.")

        if self.provider == "gemini":
            return await self._call_gemini(system_prompt, user_prompt, image_b64, image_mime, temperature)
        if self.provider in {"openai", "openai_compatible"}:
            return await self._call_openai_compat(system_prompt, user_prompt, image_b64, image_mime, temperature)
        if self.provider == "anthropic":
            return await self._call_anthropic(system_prompt, user_prompt, image_b64, image_mime, temperature)
        raise RuntimeError(f"Unsupported LLM provider: {self.provider}")

    async def _call_gemini(
        self,
        system_prompt: str,
        user_prompt: str,
        image_b64: Optional[str],
        image_mime: str,
        temperature: float,
    ) -> dict[str, Any]:
        url = (
            f"https://generativelanguage.googleapis.com/v1beta/models/"
            f"{self.model}:generateContent?key={self.api_key}"
        )
        parts: list[dict[str, Any]] = [{"text": user_prompt}]
        if image_b64:
            parts.append({"inline_data": {"mime_type": image_mime, "data": image_b64}})

        payload = {
            "system_instruction": {"parts": [{"text": system_prompt}]},
            "contents": [{"role": "user", "parts": parts}],
            "generationConfig": {
                "temperature": temperature,
                "responseMimeType": "application/json",
            },
        }
        async with httpx.AsyncClient(timeout=45.0) as client:
            resp = await client.post(url, json=payload)
            resp.raise_for_status()
            data = resp.json()

        candidates = data.get("candidates") or []
        if not candidates:
            raise RuntimeError(f"Gemini returned empty candidates: {data}")
        text_parts = [
            p.get("text", "")
            for p in (candidates[0].get("content", {}).get("parts") or [])
            if "text" in p
        ]
        return _extract_json_object("\n".join(text_parts))

    async def _call_openai_compat(
        self,
        system_prompt: str,
        user_prompt: str,
        image_b64: Optional[str],
        image_mime: str,
        temperature: float,
    ) -> dict[str, Any]:
        base_url = (
            "https://api.openai.com/v1"
            if self.provider == "openai"
            else (settings.runtime_overrides.get("openai_compatible_base_url") or settings.openai_compatible_base_url).rstrip("/")
        )
        url = f"{base_url}/chat/completions"
        headers = {"Content-Type": "application/json"}
        if self.api_key:
            headers["Authorization"] = f"Bearer {self.api_key}"

        user_content: Any
        if image_b64:
            user_content = [
                {"type": "text", "text": user_prompt},
                {"type": "image_url", "image_url": {"url": f"data:{image_mime};base64,{image_b64}"}},
            ]
        else:
            user_content = user_prompt

        payload: dict[str, Any] = {
            "model": self.model,
            "temperature": temperature,
            "messages": [
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": user_content},
            ],
        }
        if self.provider == "openai":
            payload["response_format"] = {"type": "json_object"}

        async with httpx.AsyncClient(timeout=45.0) as client:
            resp = await client.post(url, headers=headers, json=payload)
            resp.raise_for_status()
            data = resp.json()

        content = data["choices"][0]["message"]["content"]
        return _extract_json_object(content)

    async def _call_anthropic(
        self,
        system_prompt: str,
        user_prompt: str,
        image_b64: Optional[str],
        image_mime: str,
        temperature: float,
    ) -> dict[str, Any]:
        url = "https://api.anthropic.com/v1/messages"
        headers = {
            "x-api-key": self.api_key,
            "anthropic-version": "2023-06-01",
            "content-type": "application/json",
        }
        content_blocks: list[dict[str, Any]] = []
        if image_b64:
            content_blocks.append({
                "type": "image",
                "source": {
                    "type": "base64",
                    "media_type": image_mime,
                    "data": image_b64,
                },
            })
        content_blocks.append({"type": "text", "text": user_prompt})

        payload = {
            "model": self.model,
            "max_tokens": 2048,
            "temperature": temperature,
            "system": system_prompt,
            "messages": [{"role": "user", "content": content_blocks}],
        }
        async with httpx.AsyncClient(timeout=45.0) as client:
            resp = await client.post(url, headers=headers, json=payload)
            resp.raise_for_status()
            data = resp.json()

        texts = [b.get("text", "") for b in data.get("content", []) if b.get("type") == "text"]
        return _extract_json_object("\n".join(texts))
