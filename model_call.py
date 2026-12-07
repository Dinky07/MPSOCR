"""model_call.py: the one place the pipeline talks to Ollama.

Every reader used to build its own urllib request to /api/chat (or /api/generate, /api/ps) and parse the reply.
They now call these helpers. The helpers only do the HTTP part: they send exactly the body the caller builds and
hand back Ollama's reply, so prompts, schemas, timeouts and each reader's own answer parsing stay where they were.

Errors are not swallowed or retried here: urllib.error.HTTPError / URLError / socket timeouts reach the caller as
before (worker.py, for example, retries an HTTP 400 at lower resolution and turns a dead Ollama into OllamaDown).

    chat(url, body, timeout)          -> Ollama's whole /api/chat reply (dict)
    chat_content(url, body, timeout)  -> just reply["message"]["content"] (KeyError if missing, as before)
    generate(url, body, timeout)      -> Ollama's whole /api/generate reply (dict)
    loaded(url, timeout)              -> the "models" list of /api/ps (raises if Ollama is down)
    is_up(url, timeout)               -> True when /api/tags answers
    version(url, timeout)             -> /api/version's "version"
    unload(url, model, timeout)       -> asks Ollama to drop a model from the GPU (keep_alive 0)
    image_b64(path)                   -> a page image as the base64 text Ollama wants in "images"
    check_length(resp, num_predict)   -> raises when the answer stopped at the token cap (684)

Thinking models (7 Dec 2026): Qwen3.5 / 3.6 / 3.8 / Qwen4 "think" before they answer by default, which costs minutes a
page and can run into num_predict. chat() and generate() add "think": false for those models when the caller did not
set "think" itself. The model-name prefixes are in THINK_OFF (env MPS_OCR_THINK_OFF, comma separated, "" = never).
Other models (qwen2.5vl, qwen3-vl:*-instruct) get the body exactly as before.

llama.cpp models (7 Dec 2026, for testing models Ollama can't fit, e.g. Qwen4-35B-A3B at 3-bit on the 16 GB card): a
model named "llamacpp/<anything>" is sent by chat() to a llama.cpp server's OpenAI-style /v1/chat/completions at
MPS_OCR_LLAMACPP_URL (default http://127.0.0.1:8081) instead of Ollama. The Ollama body is translated (images ->
data URLs, format -> response_format, temperature / num_predict, thinking off) and the reply comes back in Ollama's
shape (message.content, done_reason, prompt_eval_count, eval_count), so the readers need no change.
"""
import base64
import json
import os
import urllib.request

_HEADERS = {"Content-Type": "application/json"}
THINK_OFF = tuple(p.strip() for p in os.environ.get("MPS_OCR_THINK_OFF", "qwen3.5,qwen3.6,qwen3.8,qwen4").split(",")
                  if p.strip())


def _no_think(body):
    """body with "think": false added for a thinking model (see THINK_OFF); the caller's body is not changed."""
    m = str((body or {}).get("model") or "") if isinstance(body, dict) else ""
    if not m or "think" in body or not m.lower().startswith(THINK_OFF):
        return body
    return dict(body, think=False)


def _base(url):
    return url.rstrip("/")


def _post(url, path, body, timeout):
    req = urllib.request.Request(_base(url) + path, data=json.dumps(body).encode(), headers=_HEADERS)
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read())


def _get(url, path, timeout):
    with urllib.request.urlopen(_base(url) + path, timeout=timeout) as r:
        return json.loads(r.read())


LLAMACPP = "llamacpp/"


def is_llamacpp(model):
    return str(model or "").startswith(LLAMACPP)


def _data_url(b64):
    mime = "image/jpeg" if b64.startswith("/9j/") else "image/png"
    return f"data:{mime};base64,{b64}"


def _to_openai(body):
    """An Ollama /api/chat body as an OpenAI-style chat body for llama.cpp's server."""
    msgs = []
    for m in body.get("messages") or []:
        imgs = m.get("images") or []
        if imgs:
            content = [{"type": "text", "text": m.get("content") or ""}] + \
                      [{"type": "image_url", "image_url": {"url": _data_url(b)}} for b in imgs]
        else:
            content = m.get("content") or ""
        msgs.append({"role": m.get("role", "user"), "content": content})
    o = body.get("options") or {}
    out = {"model": body["model"][len(LLAMACPP):], "messages": msgs, "stream": False,
           "temperature": o.get("temperature", 0), "chat_template_kwargs": {"enable_thinking": bool(body.get("think", False))}}
    if o.get("num_predict"):
        out["max_tokens"] = o["num_predict"]
    f = body.get("format")
    if f == "json":
        out["response_format"] = {"type": "json_object"}
    elif isinstance(f, dict):
        out["response_format"] = {"type": "json_schema", "json_schema": {"name": "answer", "schema": f}}
    return out


def _from_openai(r):
    """llama.cpp's OpenAI-style reply in the shape the readers read from Ollama."""
    ch = (r.get("choices") or [{}])[0]
    u = r.get("usage") or {}
    return {"model": r.get("model"), "message": {"role": "assistant", "content": (ch.get("message") or {}).get("content") or ""},
            "done": True, "done_reason": "length" if ch.get("finish_reason") == "length" else "stop",
            "prompt_eval_count": u.get("prompt_tokens"), "eval_count": u.get("completion_tokens")}


def chat(url, body, timeout):
    """POST body to /api/chat and return the parsed reply (a "llamacpp/..." model goes to the llama.cpp server)."""
    if isinstance(body, dict) and is_llamacpp(body.get("model")):
        lurl = os.environ.get("MPS_OCR_LLAMACPP_URL", "http://127.0.0.1:8081")
        return _from_openai(_post(lurl, "/v1/chat/completions", _to_openai(body), timeout))
    return _post(url, "/api/chat", _no_think(body), timeout)


def chat_content(url, body, timeout):
    """POST body to /api/chat and return the model's answer text."""
    return chat(url, body, timeout)["message"]["content"]


def generate(url, body, timeout):
    """POST body to /api/generate and return the parsed reply."""
    return _post(url, "/api/generate", _no_think(body), timeout)


def loaded(url, timeout=5):
    """The models Ollama holds in memory right now: the raw /api/ps "models" list. Raises when Ollama is down."""
    return _get(url, "/api/ps", timeout).get("models", [])


def is_up(url, timeout=5):
    try:
        with urllib.request.urlopen(_base(url) + "/api/tags", timeout=timeout):
            return True
    except Exception:
        return False


def version(url, timeout=3):
    return _get(url, "/api/version", timeout).get("version")


def unload(url, model, timeout=60):
    """Ask Ollama to unload `model` now (an empty generate with keep_alive 0). Nothing for a llama.cpp model."""
    if is_llamacpp(model):
        return
    req = urllib.request.Request(_base(url) + "/api/generate", data=json.dumps({"model": model, "keep_alive": 0}).encode(),
                                 headers=_HEADERS)
    urllib.request.urlopen(req, timeout=timeout).read()


def image_b64(path):
    with open(path, "rb") as f:
        return base64.b64encode(f.read()).decode()


def check_length(resp, num_predict):
    """684: the model looped until the num_predict cap. Fail now with the same message every reader used."""
    if resp.get("done_reason") == "length":
        raise RuntimeError(f"answer stopped at the {num_predict}-token cap "
                           f"({round((resp.get('eval_duration') or 0) / 1e9)} s): the model was repeating itself on this page")
