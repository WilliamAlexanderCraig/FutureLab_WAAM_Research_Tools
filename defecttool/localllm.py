"""Extraction with a local LLM served by LM Studio (OpenAI-compatible server, default http://localhost:1234).

Start it in LM Studio (Developer tab → Start Server) or with `lms server start`, and load a model.
Optional settings in .env:
    LMSTUDIO_URL=http://localhost:1234     # where the server listens
    LMSTUDIO_MODEL=qwen/qwen3.8-27b       # which loaded model to use (default: the first loaded LLM)
    LMSTUDIO_MAX_TOKENS=16000             # output budget per paper
"""

from __future__ import annotations

import json
import os
import time
import urllib.error
import urllib.request

OUTPUT_RESERVE = 8000          # tokens kept free for the reply when checking the context fits


class OutputLimit(RuntimeError):
    """The reply was cut off at max_tokens. Real extractions are far shorter (the largest local one so far was
    under 5,000 tokens), so this usually means the model got stuck repeating itself. `text` is what it wrote."""

    def __init__(self, message: str, text: str):
        super().__init__(message)
        self.text = text
CHARS_PER_TOKEN = 3.5          # conservative estimate for English scientific text


def base_url() -> str:
    return os.environ.get("LMSTUDIO_URL", "http://localhost:1234").rstrip("/")


def _get(path: str, timeout: float = 5.0) -> dict | None:
    try:
        with urllib.request.urlopen(base_url() + path, timeout=timeout) as r:
            return json.load(r)
    except (urllib.error.URLError, TimeoutError, json.JSONDecodeError, ConnectionError):
        return None


def status() -> dict:
    """Is the server up, which LLMs are loaded, and with what context length?"""
    native = _get("/api/v0/models")  # LM Studio's own API: has load state and context lengths
    if native and "data" in native:
        llms = [m for m in native["data"] if m.get("type") in ("llm", "vlm")]
        loaded = [m for m in llms if m.get("state") == "loaded"]
        return {"reachable": True,
                "loaded": [{"id": m["id"], "context": m.get("loaded_context_length") or m.get("max_context_length")}
                           for m in loaded],
                "available": [m["id"] for m in llms]}
    openai = _get("/v1/models")  # fallback: OpenAI-compatible list (no load state)
    if openai and "data" in openai:
        ids = [m["id"] for m in openai["data"] if "embed" not in m["id"]]
        return {"reachable": True, "loaded": [{"id": i, "context": None} for i in ids], "available": ids}
    return {"reachable": False, "loaded": [], "available": []}


def pick_model(st: dict) -> dict | None:
    want = os.environ.get("LMSTUDIO_MODEL")
    if want:
        for m in st["loaded"]:
            if m["id"] == want:
                return m
        return {"id": want, "context": None}  # LM Studio can load it on demand (JIT), context unknown
    return st["loaded"][0] if st["loaded"] else None


def fits(model: dict, n_chars: int) -> tuple[bool, int]:
    """Does a prompt of n_chars (plus room for the reply) fit the model's loaded context?"""
    need = int(n_chars / CHARS_PER_TOKEN) + OUTPUT_RESERVE
    return (model.get("context") is None or need <= model["context"]), need


def complete(model_id: str, system: str, user: str, schema: dict, timeout: float = 3600) -> tuple[str, dict]:
    """One chat completion constrained to `schema`. Returns (text, info). Raises RuntimeError on failure."""
    body = {
        "model": model_id,
        "messages": [{"role": "system", "content": system}, {"role": "user", "content": user}],
        "response_format": {"type": "json_schema",
                            "json_schema": {"name": "defect_draft", "strict": True, "schema": schema}},
        "temperature": 0.1,
        "max_tokens": int(os.environ.get("LMSTUDIO_MAX_TOKENS", "16000")),
        "stream": False,
    }
    req = urllib.request.Request(base_url() + "/v1/chat/completions", data=json.dumps(body).encode(),
                                 headers={"Content-Type": "application/json"})
    t0 = time.time()
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            data = json.load(r)
    except urllib.error.HTTPError as e:
        raise RuntimeError(f"LM Studio returned HTTP {e.code}: {e.read()[:300].decode(errors='replace')}")
    except (urllib.error.URLError, ConnectionError) as e:
        raise RuntimeError(f"couldn't reach LM Studio at {base_url()} ({getattr(e, 'reason', e)})")
    except TimeoutError:
        raise RuntimeError(f"LM Studio didn't answer within {timeout / 60:.0f} minutes")
    if "error" in data:
        raise RuntimeError(f"LM Studio error: {data['error']}")
    choice = data["choices"][0]
    if choice.get("finish_reason") == "length":
        m = choice.get("message") or {}
        raise OutputLimit("the reply hit the output limit (usually the model repeating itself); the paper is left "
                          "for Claude", (m.get("content") or m.get("reasoning_content") or ""))
    usage = data.get("usage") or {}
    msg = choice["message"]
    text = (msg.get("content") or "").strip()
    if not text:
        # Reasoning models (e.g. Qwen 3.x): LM Studio's reasoning parser can file the schema-constrained JSON
        # under `reasoning_content` and leave `content` empty. Use it if it is the JSON we asked for.
        reasoning = (msg.get("reasoning_content") or "").strip()
        start, end = reasoning.find("{"), reasoning.rfind("}")
        if start != -1 and end > start:
            candidate = reasoning[start:end + 1]
            try:
                json.loads(candidate)
                text = candidate
            except json.JSONDecodeError:
                pass
    if not text:
        raise RuntimeError("the model returned no answer (empty content); try another model or a larger "
                           "LMSTUDIO_MAX_TOKENS")
    return text, {
        "model": data.get("model", model_id), "seconds": round(time.time() - t0, 1),
        "prompt_tokens": usage.get("prompt_tokens"), "completion_tokens": usage.get("completion_tokens")}


# ---------------------------------------------------------------- choosing which model is loaded

def lms_cli() -> str | None:
    """LM Studio's command-line tool, used to unload and load models."""
    import shutil
    from pathlib import Path
    for p in (shutil.which("lms"), Path.home() / ".cache" / "lm-studio" / "bin" / "lms", Path.home() / ".lmstudio" / "bin" / "lms"):
        if p and Path(p).is_file():
            return str(p)
    return None


def _lms(*args: str, timeout: float = 900) -> tuple[bool, str]:
    import subprocess
    cli = lms_cli()
    if not cli:
        return False, "LM Studio's lms command wasn't found"
    try:
        r = subprocess.run([cli, *args], capture_output=True, text=True, timeout=timeout)
    except (OSError, subprocess.TimeoutExpired) as e:
        return False, str(e)
    return r.returncode == 0, (r.stdout + r.stderr).strip()


def models_on_disk() -> list[dict]:
    """Downloaded LLMs with their size: [{"id", "gb", "loaded"}], biggest last. Falls back to the server's list."""
    ok, out = _lms("ls", "--json", timeout=30)
    loaded = {m["id"] for m in status()["loaded"]}
    if ok:
        try:
            rows = [{"id": m["modelKey"], "gb": round(m.get("sizeBytes", 0) / 1e9, 1), "loaded": m["modelKey"] in loaded}
                    for m in json.loads(out) if m.get("type") in ("llm", "vlm")]
            return sorted(rows, key=lambda m: m["gb"])
        except (json.JSONDecodeError, KeyError, TypeError):
            pass
    return [{"id": i, "gb": None, "loaded": i in loaded} for i in status()["available"]]


def use_model(model_id: str, log=print, context: int | None = None) -> dict | None:
    """Make `model_id` the only loaded LLM and return {"id", "context"}, or None after logging why. Other models are
    unloaded first: two large models at once can run this Mac out of memory (a 30 GB load once crashed it)."""
    st = status()
    if not st["reachable"]:
        log(f"LM Studio isn't answering at {base_url()}. Start its server (Developer tab → Start Server).")
        return None
    others = [m for m in st["loaded"] if m["id"] != model_id]
    here = next((m for m in st["loaded"] if m["id"] == model_id), None)
    want = context or int(os.environ.get("LMSTUDIO_CONTEXT", "0") or 0) or 65536
    if here and here["context"] and here["context"] < want and lms_cli():
        log(f"{model_id} is loaded with only a {here['context']:,}-token context; loading it again with {want:,}…")
        ok, out = _lms("unload", model_id, timeout=120)
        if not ok:
            log(f"Couldn't unload {model_id}: {out[-200:]}"); return None
        here = None
    if here and not others:
        return here
    if not lms_cli():
        log(f"Can't switch models: LM Studio's lms command wasn't found. Load {model_id} in LM Studio yourself "
            "(and unload the others), then run this again.")
        return None
    for m in others:
        log(f"Unloading {m['id']} to make room…")
        ok, out = _lms("unload", m["id"], timeout=120)
        if not ok:
            log(f"Couldn't unload {m['id']}: {out[-200:]}"); return None
    if here:
        return here
    ctx = context or int(os.environ.get("LMSTUDIO_CONTEXT", "0") or 0) or \
        max([m["context"] or 0 for m in others if m["id"] != model_id] + [65536])
    log(f"Loading {model_id} with a {ctx:,}-token context (this can take a minute)…")
    ok, out = _lms("load", model_id, "--context-length", str(ctx), "-y")
    if not ok:
        log(f"Couldn't load {model_id}: {out[-300:]}"); return None
    here = next((m for m in status()["loaded"] if m["id"] == model_id), None)
    if not here:
        log(f"LM Studio says {model_id} loaded, but it isn't listed as loaded."); return None
    return here


def restore(previous: list[dict], log=print) -> None:
    """Put back the model(s) that were loaded before a switch (one at a time, unloading the current ones first)."""
    if not previous:
        return
    now = {m["id"] for m in status()["loaded"]}
    if now == {m["id"] for m in previous}:
        return
    first = previous[0]
    log(f"Putting {first['id']} back, as it was before…")
    use_model(first["id"], log, first.get("context"))
