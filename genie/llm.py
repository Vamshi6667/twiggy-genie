"""Minimal streaming client for any OpenAI-compatible chat API with tool calling."""
import asyncio
import json
import os

import httpx2


class LLM:
    def __init__(self, base_url: str, api_key: str, model: str):
        self.base_url, self.api_key, self.model = base_url.rstrip("/"), api_key, model

    @classmethod
    def from_env(cls):
        return cls(os.getenv("LLM_BASE_URL", "https://api.groq.com/openai/v1"), os.getenv("LLM_API_KEY", ""),
                   os.getenv("LLM_MODEL", ""))

    @property
    def configured(self) -> bool:
        return bool(self.api_key and self.model)

    async def stream(self, messages: list, tools: list):
        """Yields ("text", str) pieces, then ("end", message, usage)."""
        if not self.configured:
            raise RuntimeError("Set LLM_API_KEY and LLM_MODEL to use Genie chat.")
        body = {"model": self.model, "messages": messages, "tools": tools, "temperature": 0.2,
                "stream": True, "stream_options": {"include_usage": True}}
        async with httpx2.AsyncClient(timeout=90) as http:
            for attempt in range(4):
                async with http.stream("POST", f"{self.base_url}/chat/completions", json=body,
                                       headers={"Authorization": f"Bearer {self.api_key}"}) as r:
                    if r.status_code == 429 and attempt < 3:  # free tiers rate-limit often
                        await asyncio.sleep(min(float(r.headers.get("retry-after", 5 * (attempt + 1))), 30))
                        continue
                    if r.status_code >= 400:
                        raise RuntimeError(f"LLM HTTP {r.status_code}: {(await r.aread())[:300].decode(errors='replace')}")
                    text, calls, usage = "", {}, {}
                    async for line in r.aiter_lines():
                        if not line.startswith("data:") or line.strip() == "data: [DONE]":
                            continue
                        chunk = json.loads(line[5:])
                        usage = chunk.get("usage") or usage
                        for choice in chunk.get("choices") or []:
                            delta = choice.get("delta") or {}
                            if delta.get("content"):
                                text += delta["content"]
                                yield ("text", delta["content"])
                            for i, tc in enumerate(delta.get("tool_calls") or []):
                                key = tc.get("index", tc.get("id") or i)
                                call = calls.setdefault(key, {"id": "", "type": "function",
                                                              "function": {"name": "", "arguments": ""}})
                                call["id"] = tc.get("id") or call["id"]
                                if tc.get("extra_content"):  # Gemini thought signatures must be echoed back
                                    call["extra_content"] = tc["extra_content"]
                                fn = tc.get("function") or {}
                                call["function"]["name"] = fn.get("name") or call["function"]["name"]
                                call["function"]["arguments"] += fn.get("arguments") or ""
                    message = {"role": "assistant", "content": text or None}
                    if calls:
                        message["tool_calls"] = list(calls.values())
                    yield ("end", message, usage)
                    return
