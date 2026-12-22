"""Minimal client for the Gemini Interactions API.

Nothing here logs prompts, file contents, response bodies or keys.
"""
import json
import logging
import os
import time

import requests

log = logging.getLogger(__name__)

API_URL = "https://generativelanguage.googleapis.com/v1beta/interactions"
API_REVISION = "2026-05-20"
# 3.6 first: on the free tier it answers far faster than 3.8 for comparable quality.
DEFAULT_MODEL = "gemini-3.6-flash"
FALLBACK_MODELS = ("gemini-3.8-flash", "gemini-3.5-flash-lite")
FALLBACK_STATUSES = (404, 429, 503)

CONNECT_TIMEOUT = 10
READ_TIMEOUT = 100


class GeminiError(Exception):
    """A failure with a message that is safe to show to the user."""

    def __init__(self, message, status=502):
        super().__init__(message)
        self.message = message
        self.status = status


class BadResponse(GeminiError):
    """The model replied, but not with usable JSON (worth one retry)."""


def require_api_key():
    key = (os.getenv("GEMINI_API_KEY") or "").strip()
    if not key:
        raise GeminiError(
            "Question generation is not set up yet: the server has no Gemini API key "
            "(GEMINI_API_KEY).",
            503,
        )
    return key


def _models():
    primary = (os.getenv("GEMINI_MODEL") or "").strip() or DEFAULT_MODEL
    return list(dict.fromkeys((primary, DEFAULT_MODEL, *FALLBACK_MODELS)))


def _extract_text(payload):
    """Return the last text the model produced, walking steps from the end."""
    if not isinstance(payload, dict):
        return None
    steps = payload.get("steps")
    if not isinstance(steps, list):
        return None
    for step in reversed(steps):
        if not isinstance(step, dict) or step.get("type") in ("user_input", "thought"):
            continue
        content = step.get("content")
        if not isinstance(content, list):
            continue
        parts = [
            c["text"]
            for c in content
            if isinstance(c, dict) and isinstance(c.get("text"), str) and c["text"].strip()
        ]
        if parts:
            return "".join(parts)
    return None


def _parse_json(text):
    text = text.strip()
    if text.startswith("```"):
        text = text.split("\n", 1)[-1]
        text = text.rsplit("```", 1)[0]
    data = json.loads(text)
    if not isinstance(data, dict):
        raise ValueError("not an object")
    return data


def generate_json(prompt, schema, pdf_base64=None, deadline=None):
    """Call Gemini and return the parsed JSON object.

    `deadline` is a time.monotonic() value bounding the whole operation.
    """
    key = require_api_key()
    if pdf_base64:
        payload_input = [
            {"type": "document", "data": pdf_base64, "mime_type": "application/pdf"},
            {"type": "text", "text": prompt},
        ]
    else:
        payload_input = prompt

    last_status = None
    for model in _models():
        read_timeout = READ_TIMEOUT
        if deadline is not None:
            remaining = deadline - time.monotonic()
            if remaining < 15:
                raise GeminiError("Generation took too long. Try fewer items or a shorter file.")
            read_timeout = min(read_timeout, remaining)
        try:
            response = requests.post(
                API_URL,
                headers={
                    "x-goog-api-key": key,
                    "Content-Type": "application/json",
                    "Api-Revision": API_REVISION,
                },
                json={
                    "model": model,
                    "input": payload_input,
                    "store": False,
                    "generation_config": {"thinking_level": "low"},
                    "response_format": {
                        "type": "text",
                        "mime_type": "application/json",
                        "schema": schema,
                    },
                },
                timeout=(CONNECT_TIMEOUT, read_timeout),
            )
        except requests.Timeout:
            log.warning("Gemini request timed out (model=%s)", model)
            last_status = "timeout"
            continue
        except requests.RequestException as exc:
            log.warning("Gemini connection error: %s", type(exc).__name__)
            raise GeminiError("Could not reach the AI service. Please try again shortly.") from None

        status = response.status_code
        if status == 200:
            try:
                text = _extract_text(response.json())
                if text is None:
                    raise ValueError("no text")
                return _parse_json(text)
            except (ValueError, RecursionError):
                log.warning("Gemini returned unusable output (model=%s)", model)
                raise BadResponse(
                    "The AI service returned an unreadable answer. Please try again."
                ) from None

        log.warning("Gemini HTTP %s (model=%s)", status, model)
        last_status = status
        if status not in FALLBACK_STATUSES:
            break

    if last_status == "timeout":
        raise GeminiError(
            "The AI service took too long to respond. Please try again, "
            "perhaps with fewer items or a shorter file."
        )
    if last_status == 429:
        raise GeminiError(
            "The free AI quota is used up for now. Please wait a few minutes "
            "(or until tomorrow for the daily limit) and try again.",
            429,
        )
    if last_status in (401, 403):
        raise GeminiError("The server's Gemini API key was rejected.", 503)
    if last_status == 503:
        raise GeminiError("The AI service is busy right now. Please try again shortly.", 503)
    if last_status == 413:
        raise GeminiError("This file is too large for the AI service. Try a shorter one.")
    if last_status == 400:
        raise GeminiError(
            "The AI service could not process this material (or the server's API key is "
            "invalid). Try a different file or paste the text instead."
        )
    raise GeminiError("The AI service had a problem. Please try again shortly.")
