"""Picked up automatically by gunicorn when started from the project root."""
import os

bind = f"0.0.0.0:{os.getenv('PORT') or 8000}"
# One process keeps the in-memory rate limit accurate; threads serve pages while
# other requests wait on the AI service.
workers = 1
threads = 4
# Generation can take a few minutes; gunicorn's 30 s default would cut it off.
timeout = 300
