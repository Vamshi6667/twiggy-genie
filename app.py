"""Vercel entrypoint. Locally, keep using: python main.py"""
import os

from twiggy.app import create_app

host = os.getenv("VERCEL_PROJECT_PRODUCTION_URL") or os.getenv("VERCEL_URL")
# Vercel only allows writing to /tmp, and clears it when an instance is recycled.
app = create_app(os.getenv("DB_PATH", "/tmp/twiggy.db"), os.getenv("PUBLIC_BASE_URL") or (f"https://{host}" if host else None),
                 serverless=True)
