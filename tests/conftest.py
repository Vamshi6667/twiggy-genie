import asyncio
import json
import socket
import threading
import time

import httpx2
import pytest
import uvicorn

from twiggy import seed
from twiggy.app import create_app


class ScriptedLLM:
    """Plays back a fixed list of replies: str = final text, list = tool calls."""
    configured = True

    def __init__(self):
        self.script, self.seen_tools, self.n = [], [], 0

    async def stream(self, messages, tools):
        self.seen_tools.append([t["function"]["name"] for t in tools])
        step = self.script.pop(0) if self.script else "done"
        if callable(step):
            step = step(messages)
        if isinstance(step, str):
            yield ("text", step)
            yield ("end", {"role": "assistant", "content": step}, {"prompt_tokens": 10, "completion_tokens": 5})
            return
        calls = []
        for name, args in step:
            self.n += 1
            calls.append({"id": f"c{self.n}", "type": "function",
                          "function": {"name": name, "arguments": json.dumps(args)}})
        yield ("end", {"role": "assistant", "content": None, "tool_calls": calls},
               {"prompt_tokens": 10, "completion_tokens": 5})


@pytest.fixture(scope="session")
def server(tmp_path_factory):
    seed.DATA_DIR = tmp_path_factory.mktemp("nodata")  # tests always use the stand-in data
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    base = f"http://127.0.0.1:{port}"
    llm = ScriptedLLM()
    app = create_app(str(tmp_path_factory.mktemp("db") / "t.db"), base, llm)
    srv = uvicorn.Server(uvicorn.Config(app, port=port, log_level="warning"))
    threading.Thread(target=srv.run, daemon=True).start()
    while not srv.started:
        time.sleep(0.05)
    yield base, app.state.shop, llm
    srv.should_exit = True


@pytest.fixture
def make_user(server):
    base = server[0]

    def make(diet="nonveg", allergens=(), city="Bengaluru", budget=500):
        r = httpx2.post(f"{base}/api/eval/token",
                        json={"diet": diet, "allergens": list(allergens), "city": city, "budget": budget})
        r.raise_for_status()
        return r.json()["token"]
    return make


def chat(base, token, message):
    r = httpx2.post(f"{base}/api/chat", json={"message": message},
                    headers={"Authorization": f"Bearer {token}"}, timeout=30)
    return [json.loads(line[6:]) for line in r.text.splitlines() if line.startswith("data: ")]


def mcp_call(base, token, calls):
    from mcp import Client
    from mcp.client.streamable_http import streamable_http_client

    async def go():
        async with httpx2.AsyncClient(headers={"Authorization": f"Bearer {token}"}) as http:
            async with Client(streamable_http_client(f"{base}/mcp", http_client=http)) as c:
                out = []
                for name, args in calls:
                    r = await c.call_tool(name, args)
                    out.append((r.is_error, r.structured_content, " ".join(getattr(x, "text", "") for x in r.content)))
                return out, await c.list_tools()
    return asyncio.run(go())
