import os

import uvicorn

from twiggy.app import create_app

if __name__ == "__main__":
    port = int(os.getenv("PORT", "8000"))
    os.environ.setdefault("MCP_URL", f"http://127.0.0.1:{port}/mcp")  # Genie calls its own MCP server
    uvicorn.run(create_app(), host=os.getenv("HOST", "127.0.0.1"), port=port)
