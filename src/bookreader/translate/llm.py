"""LLM backends. The app depends on this interface, not on a specific model."""

from __future__ import annotations

import json
import re
import time
from typing import Any, Protocol

import httpx

from ..jobs import TransientError


class LLMBackend(Protocol):
    def chat(self, model: str, system: str, user: str, *, temperature: float = 0.3, num_ctx: int = 8192,
             max_tokens: int = 4096, json_mode: bool = False) -> str: ...

    def unload(self, model: str) -> None: ...

    def models(self) -> list[dict[str, Any]]: ...


class OllamaBackend:
    """Ollama HTTP API (MIT-licensed runtime, Metal-accelerated on Apple Silicon)."""

    def __init__(self, url: str = "http://127.0.0.1:11434", timeout: float = 900):
        self.url = url.rstrip("/")
        self.client = httpx.Client(timeout=httpx.Timeout(timeout, connect=10), trust_env=False)

    def health(self) -> dict[str, Any]:
        try:
            r = self.client.get(f"{self.url}/api/version", timeout=5)
            r.raise_for_status()
            return {"ok": True, "version": r.json().get("version", "")}
        except httpx.HTTPError as e:
            return {"ok": False, "error": f"Ollama is not reachable at {self.url}: {e}"}

    def models(self) -> list[dict[str, Any]]:
        r = self.client.get(f"{self.url}/api/tags", timeout=10)
        r.raise_for_status()
        return [{"name": m["name"], "size": m.get("size", 0),
                 "parameter_size": m.get("details", {}).get("parameter_size", ""),
                 "quantization": m.get("details", {}).get("quantization_level", "")} for m in r.json().get("models", [])]

    def loaded(self) -> list[dict[str, Any]]:
        try:
            r = self.client.get(f"{self.url}/api/ps", timeout=5)
            return r.json().get("models", [])
        except httpx.HTTPError:
            return []

    def chat(self, model: str, system: str, user: str, *, temperature: float = 0.3, num_ctx: int = 8192,
             max_tokens: int = 4096, json_mode: bool = False) -> str:
        body: dict[str, Any] = {
            "model": model,
            "messages": [{"role": "system", "content": system}, {"role": "user", "content": user}],
            "stream": False,
            "think": False,  # reasoning traces waste time and context for translation
            "keep_alive": "15m",
            "options": {"temperature": temperature, "num_ctx": num_ctx, "num_predict": max_tokens,
                        "top_p": 0.9, "repeat_penalty": 1.05},
        }
        if json_mode:
            body["format"] = "json"
        for attempt in range(3):
            try:
                r = self.client.post(f"{self.url}/api/chat", json=body)
                if r.status_code == 400 and "think" in r.text:
                    body.pop("think", None)  # model without a thinking switch
                    continue
                if r.status_code == 404:
                    raise RuntimeError(f"Model '{model}' is not installed. Run: ollama pull {model}")
                r.raise_for_status()
                data = r.json()
                return strip_reasoning(data.get("message", {}).get("content", ""))
            except (httpx.ConnectError, httpx.ReadTimeout, httpx.RemoteProtocolError) as e:
                if attempt == 2:
                    raise TransientError(f"Ollama request failed: {e}") from e
                time.sleep(3 * (attempt + 1))
            except httpx.HTTPStatusError as e:
                if e.response.status_code >= 500 and attempt < 2:
                    time.sleep(3 * (attempt + 1))
                    continue
                raise
        raise TransientError("Ollama request failed")

    def chat_json(self, model: str, system: str, user: str, **kw: Any) -> Any:
        raw = self.chat(model, system, user, json_mode=True, **kw)
        return parse_json_loose(raw)

    def delete_model(self, model: str) -> None:
        """Remove a model from Ollama's store (frees its disk space)."""
        r = self.client.request("DELETE", f"{self.url}/api/delete", json={"model": model}, timeout=60)
        if r.status_code == 404:
            raise KeyError(f"Model '{model}' is not installed.")
        r.raise_for_status()

    def unload(self, model: str | None = None) -> None:
        names = [model] if model else [m.get("name") for m in self.loaded()]
        for name in names:
            if not name:
                continue
            try:
                self.client.post(f"{self.url}/api/generate", json={"model": name, "keep_alive": 0}, timeout=30)
            except httpx.HTTPError:
                pass


_THINK = re.compile(r"<think>.*?</think>\s*", re.S | re.I)


def strip_reasoning(text: str) -> str:
    """Remove inline reasoning from "thinking" models (Qwen3-style <think>…</think>) so it never reaches a book."""
    text = _THINK.sub("", text)
    if re.match(r"\s*<think>", text, re.I):  # reasoning cut off before it closed: no answer in it
        return ""
    return text.replace("</think>", "").strip()


def parse_json_loose(raw: str) -> Any:
    raw = raw.strip()
    if raw.startswith("```"):
        raw = raw.strip("`")
        raw = raw.split("\n", 1)[1] if "\n" in raw else raw
    try:
        return json.loads(raw)
    except json.JSONDecodeError:
        start = min([i for i in (raw.find("{"), raw.find("[")) if i >= 0] or [0])
        end = max(raw.rfind("}"), raw.rfind("]"))
        return json.loads(raw[start:end + 1])
