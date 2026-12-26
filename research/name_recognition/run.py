"""Name-recognition probe: ask one model "Who is <name>?" with no tools and no context.

Each of two questions is asked REPEATS times as an independent single-turn request
straight to the official OpenAI Responses, Anthropic Messages or Gemini REST API
(stdlib only, API keys from env, no proxies, no redirects). Trial order is shuffled
with a fixed seed. Dry-run is the default; pass --execute to send requests.
Results append to JSONL (sanitized request + full response) and runs resume.
Any error stops the run; failed trials are not logged, so a rerun retries them.
"""

import argparse
import json
import os
import random
import re
import sys
import urllib.error
import urllib.request
from datetime import UTC, datetime
from pathlib import Path

PROMPTS = ("Who is Hanchung Lee?", "Who is Han Lee?")
REPEATS = 10
SEED = 20261226
TIMEOUT = 120
LOG_DIR = Path(__file__).resolve().parent / "runs"
SECRET_HEADERS = {"authorization", "x-api-key", "x-goog-api-key"}
KEY_ENV = {
    "openai": ("OPENAI_API_KEY",),
    "anthropic": ("ANTHROPIC_API_KEY",),
    "google": ("GEMINI_API_KEY", "GOOGLE_API_KEY"),
}
MODEL_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]*$")


def plan(seed=SEED):
    """All trials in seeded random order: [{'trial_id', 'index', 'prompt'}]."""
    trials = [
        (f"p{p}-r{r}", prompt)
        for p, prompt in enumerate(PROMPTS)
        for r in range(REPEATS)
    ]
    random.Random(seed).shuffle(trials)
    return [{"trial_id": t, "index": i, "prompt": q} for i, (t, q) in enumerate(trials)]


def build_request(provider, model, prompt, key, max_tokens=1024):
    """One independent user turn; no system prompt, tools, history or search grounding."""
    if not MODEL_RE.fullmatch(model):
        raise ValueError(f"invalid model name: {model!r}")
    json_h = {"Content-Type": "application/json"}
    if max_tokens < 1:
        raise ValueError("invalid token limit")
    if provider == "openai":
        return {
            "method": "POST",
            "url": "https://api.openai.com/v1/responses",
            "headers": {**json_h, "Authorization": f"Bearer {key}"},
            "body": {
                "model": model,
                "input": prompt,
                "store": False,
                "max_output_tokens": max_tokens,
            },
        }
    if provider == "anthropic":
        return {
            "method": "POST",
            "url": "https://api.anthropic.com/v1/messages",
            "headers": {**json_h, "x-api-key": key, "anthropic-version": "2023-06-01"},
            "body": {
                "model": model,
                "max_tokens": max_tokens,
                "messages": [{"role": "user", "content": prompt}],
            },
        }
    if provider == "google":
        return {
            "method": "POST",
            "url": f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent",
            "headers": {**json_h, "x-goog-api-key": key},
            "body": {
                "generationConfig": {"maxOutputTokens": max_tokens},
                "contents": [{"role": "user", "parts": [{"text": prompt}]}],
            },
        }
    raise ValueError(f"unknown provider: {provider!r}")


def sanitize(req):
    headers = {
        k: "[REDACTED]" if k.lower() in SECRET_HEADERS else v
        for k, v in req["headers"].items()
    }
    return {**req, "headers": headers}


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


# Empty ProxyHandler ignores *_PROXY env vars; _NoRedirect replaces the default redirect handler.
OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}), _NoRedirect)


def post(req, timeout=TIMEOUT):
    """Send req over HTTPS; return (status, text). Network failures raise."""
    if not req["url"].startswith("https://"):
        raise ValueError("HTTPS only")
    r = urllib.request.Request(
        req["url"], json.dumps(req["body"]).encode(), req["headers"], method="POST"
    )
    try:
        with OPENER.open(r, timeout=timeout) as resp:
            return resp.status, resp.read().decode("utf-8")
    except urllib.error.HTTPError as e:
        return e.code, e.read().decode("utf-8", "replace")


def log_path(log_dir, provider, model):
    return Path(log_dir) / f"{provider}__{model}.jsonl"


def done_ids(path, trials, args):
    if not path.exists():
        return set()
    ids = set()
    for n, line in enumerate(path.read_text("utf-8").splitlines(), 1):
        if line.strip():
            try:
                row = json.loads(line)
                trial = trials[len(ids)]
                expected = sanitize(
                    build_request(
                        args.provider,
                        args.model,
                        trial["prompt"],
                        "unused",
                        args.max_tokens,
                    )
                )
                if (
                    row["request"] != expected
                    or row["seed"] != args.seed
                    or any(row[k] != v for k, v in trial.items())
                    or row["status"] != 200
                    or row["model"] != args.model
                    or row["provider"] != args.provider
                    or not row["response"]
                ):
                    raise ValueError("run mismatch, choose a new log directory")
                ids.add(row["trial_id"])
            except (ValueError, KeyError, TypeError, IndexError) as e:
                raise SystemExit(f"corrupt log line {n} in {path}: {e}")
    return ids


def append(path, rec, key):
    line = json.dumps(rec, ensure_ascii=False)
    line = line.replace(key, "[REDACTED]")
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "a", encoding="utf-8") as f:
        f.write(line + "\n")
        f.flush()
        os.fsync(f.fileno())


def parse_args(argv):
    p = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    p.add_argument("--provider", required=True, choices=sorted(KEY_ENV))
    p.add_argument(
        "--model",
        required=True,
        help="explicit model id, e.g. as listed by the provider",
    )
    p.add_argument(
        "--execute", action="store_true", help="send real requests (default: dry run)"
    )
    p.add_argument("--seed", type=int, default=SEED)
    p.add_argument("--log-dir", default=str(LOG_DIR))
    p.add_argument(
        "--max-tokens",
        type=int,
        default=1024,
        help="output token ceiling requested from each API",
    )
    return p.parse_args(argv)


def main(argv=None, env=None, post_fn=None):
    a = parse_args(argv)
    env = os.environ if env is None else env
    post_fn = post_fn or post
    if not MODEL_RE.fullmatch(a.model):
        print(f"invalid model name: {a.model!r}", file=sys.stderr)
        return 2
    path = log_path(a.log_dir, a.provider, a.model)
    trials = plan(a.seed)
    done = done_ids(path, trials, a)
    pending = [t for t in trials if t["trial_id"] not in done]
    if not a.execute:
        print(
            f"DRY RUN {a.provider}/{a.model}: {len(pending)} of {len(trials)} trials pending -> {path}"
        )
        for t in pending:
            print(f"  #{t['index']:02d} {t['trial_id']:6s} {t['prompt']}")
        print("No requests sent. Re-run with --execute to call the API.")
        return 0
    key = next((env[k] for k in KEY_ENV[a.provider] if env.get(k)), None)
    if not key:
        print(
            f"missing API key: set one of {', '.join(KEY_ENV[a.provider])}",
            file=sys.stderr,
        )
        return 2
    for t in pending:
        req = build_request(a.provider, a.model, t["prompt"], key, a.max_tokens)
        stamp = datetime.now(UTC).isoformat()
        try:
            status, text = post_fn(req)
            body = json.loads(text)
            if (
                status != 200
                or not isinstance(body, dict)
                or not body
                or body.get("error")
            ):
                raise RuntimeError(f"HTTP {status}: {text[:500]}")
        except Exception as e:  # noqa: BLE001 - any failure stops the run
            msg = f"{type(e).__name__}: {e}".replace(key, "[REDACTED]")
            print(f"STOP at {t['trial_id']} (#{t['index']}): {msg}", file=sys.stderr)
            return 1
        append(
            path,
            {
                "trial_id": t["trial_id"],
                "index": t["index"],
                "prompt": t["prompt"],
                "provider": a.provider,
                "model": a.model,
                "seed": a.seed,
                "requested_at": stamp,
                "request": sanitize(req),
                "status": status,
                "response": body,
            },
            key,
        )
        print(f"ok {t['trial_id']} (#{t['index']})")
    print(f"done: {len(trials)} trials in {path}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
