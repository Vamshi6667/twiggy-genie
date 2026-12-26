import os

import uvicorn
from flask import Flask

from twiggy.app import create_app

app = Flask(__name__)

if __name__ == "__main__":
    port = int(os.getenv("PORT", "8000"))
    os.environ.setdefault("MCP_URL", f"http://127.0.0.1:{port}/mcp")

    uvicorn.run(
        create_app(),
        host=os.getenv("HOST", "0.0.0.0"),
        port=port
    )