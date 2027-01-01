"""Talks to Ollama on this computer."""

import logging
import re

import httpx

from engine import config

log = logging.getLogger(__name__)
# Ollama reads 4,096 tokens if it is not told otherwise, and drops the rest without a word. A long list of facts needs
# more. It is the same for every question, because Ollama loads the model again when it changes.
READS = 8192


def write(system: str, user: str) -> str | None:
    """The model's answer, or None if the local AI is not available."""
    try:
        # Without thinking first, which takes this kind of computer most of a minute for each answer. The facts are
        # given, and code checks what is written.
        response = httpx.post(f"{config.ollama_url()}/api/chat", timeout=httpx.Timeout(180, connect=2), json={
            "model": config.ollama_model(), "stream": False, "think": False,
            "options": {"temperature": 0.2, "num_ctx": READS},
            "messages": [{"role": "system", "content": system}, {"role": "user", "content": user}]})
        response.raise_for_status()
        text = response.json()["message"]["content"]
    except (httpx.HTTPError, KeyError, TypeError, ValueError) as e:
        log.info("Local AI not available: %s", e)
        return None
    return re.sub(r"<think>.*?</think>", "", text, flags=re.S).strip()


def status() -> dict:
    model = config.ollama_model()
    try:
        response = httpx.get(f"{config.ollama_url()}/api/tags", timeout=2)
        response.raise_for_status()
        installed = [m["name"] for m in response.json()["models"]]
    except (httpx.HTTPError, KeyError, TypeError, ValueError):
        return {"model": model, "running": False, "ready": False,
                "hint": "Ollama is not running. Leo will show evidence only."}
    ready = (model if ":" in model else f"{model}:latest") in installed  # a name without a tag means the latest
    return {"model": model, "running": True, "ready": ready, "hint": None if ready else f"Run: ollama pull {model}"}
