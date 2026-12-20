"""Check the Azure OpenAI deployment the LLM assist stage uses: does a call work, what quota is left,
and when do 429s start (2026-12-08, user: every LLM assist call got HTTP 429 / 400).

Reads core-pipeline/.env exactly as the pipeline does (AZURE_OPENAI_ENDPOINT / _KEY / _DEPLOYMENT /
_API_VERSION). Never prints the key.

    cd core-pipeline                       (activate its venv first)
    python ../utilities/llm_quota_check.py                          # 1 tiny call + the limit headers
    python ../utilities/llm_quota_check.py --image ../path/19.png   # 1 call with a page image (the 400 test)
    python ../utilities/llm_quota_check.py --burst 12 --workers 2   # 12 calls, 2 at a time, like a chart run
    python ../utilities/llm_quota_check.py --burst 12 --workers 2 --image ../path/19.png
    python ../utilities/llm_quota_check.py --list                                    # the resource's deployments
    python ../utilities/llm_quota_check.py --deployment gpt-4.1-mini               # another model, same resource
    python ../utilities/llm_quota_check.py --deployment gpt-4o --api-version 2024-10-21
    export OTHER_KEY=...; python ../utilities/llm_quota_check.py --endpoint https://other.openai.azure.com --key-env OTHER_KEY --deployment gpt-5-mini

The --deployment / --endpoint / --api-version / --key-env / --effort options change this run only; to switch
the pipeline, set the same values in core-pipeline/.env and restart. --deployment is the DEPLOYMENT name in
Azure AI Foundry (Deployments), which may differ from the model name.

Windows (cmd):  cd core-pipeline  &  .venv\\Scripts\\activate.bat  &  python ..\\utilities\\llm_quota_check.py

Each call prints: HTTP status, seconds taken, tokens used, Azure's remaining requests / tokens for this
minute, and Retry-After on a 429. A 400 prints Azure's own error code (content_filter etc.).
"""
from __future__ import annotations

import argparse
import base64
import io
import json
import sys
import time
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

CORE = Path(__file__).resolve().parents[1] / "core-pipeline"
sys.path.insert(0, str(CORE))
try:  # the .env the API reads (config reads the environment when imported, so this comes first)
    from dotenv import load_dotenv

    load_dotenv(CORE / ".env", override=True)
except ImportError:
    print("python-dotenv is not installed: activate core-pipeline's venv first")

from modules.blank_junk import llm_judge  # noqa: E402

HEADERS = ("x-ratelimit-limit-requests", "x-ratelimit-remaining-requests",
           "x-ratelimit-limit-tokens", "x-ratelimit-remaining-tokens", "retry-after", "retry-after-ms")


def image_part(path: str, side: int) -> dict:
    raw = Path(path).read_bytes()
    mime = "image/png"
    try:
        from PIL import Image

        img = Image.open(io.BytesIO(raw)).convert("RGB")
        img.thumbnail((side, side))
        buf = io.BytesIO()
        img.save(buf, "JPEG", quality=85)
        raw, mime = buf.getvalue(), "image/jpeg"
        print(f"image: {path} -> {img.size[0]}x{img.size[1]} JPEG, {len(raw) // 1024} KB")
    except ImportError:
        print(f"image: {path} sent as is ({len(raw) // 1024} KB; Pillow not installed)")
    return {"type": "image_url", "image_url": {"url": f"data:{mime};base64,{base64.b64encode(raw).decode()}"}}


def one_call(n: int, url: str, key: str, body: dict) -> dict:
    data = json.dumps(body).encode("utf-8")
    req = urllib.request.Request(url, data=data, method="POST", headers={"Content-Type": "application/json", "api-key": key})
    start = time.time()
    out: dict = {"n": n}
    try:
        with urllib.request.urlopen(req, timeout=120) as resp:  # noqa: S310 - our endpoint
            payload = json.loads(resp.read().decode("utf-8"))
            out.update(status=resp.status, headers={h: resp.headers.get(h) for h in HEADERS if resp.headers.get(h)})
            usage = payload.get("usage") or {}
            out["tokens"] = f"in {usage.get('prompt_tokens')} / out {usage.get('completion_tokens')}"
    except urllib.error.HTTPError as exc:
        out.update(status=exc.code, headers={h: exc.headers.get(h) for h in HEADERS if exc.headers and exc.headers.get(h)})
        try:
            err = (json.loads(exc.read().decode("utf-8", "replace")) or {}).get("error") or {}
            inner = err.get("innererror") or {}
            out["error"] = f"{inner.get('code') or err.get('code')}: {' '.join(str(err.get('message') or '').split())[:200]}"
        except Exception:  # noqa: BLE001
            out["error"] = "(no JSON body)"
    except (urllib.error.URLError, TimeoutError, OSError) as exc:
        out.update(status=type(exc).__name__, error=str(exc)[:200])
    out["seconds"] = round(time.time() - start, 1)
    return out


def list_deployments(endpoint: str, key: str) -> int:
    """The resource's deployments through the data-plane list (api-version 2022-12-01, the last that has
    it). Some resources no longer answer it: then use the portal or `az cognitiveservices account
    deployment list`."""
    url = f"{endpoint}/openai/deployments?api-version=2022-12-01"
    req = urllib.request.Request(url, headers={"api-key": key})
    try:
        with urllib.request.urlopen(req, timeout=60) as resp:  # noqa: S310 - our endpoint
            rows = (json.loads(resp.read().decode("utf-8")) or {}).get("data") or []
    except urllib.error.HTTPError as exc:
        print(f"listing not available here (HTTP {exc.code}). Use Azure AI Foundry -> Deployments, or:\n"
              f"  az cognitiveservices account deployment list -g <resource group> -n <resource name> -o table")
        return 2
    except (urllib.error.URLError, TimeoutError, OSError) as exc:
        print(f"could not reach {endpoint}: {exc}")
        return 2
    print(f"endpoint: {endpoint}\n{len(rows)} deployment(s):\n")
    print(f"  {'deployment name':<30} {'model':<22} {'version':<14} status")
    for r in rows:
        print(f"  {str(r.get('id') or ''):<30} {str(r.get('model') or ''):<22} "
              f"{str(r.get('model_version') or ''):<14} {r.get('status') or ''}")
    print("\nTry one:  python ../utilities/llm_quota_check.py --deployment <deployment name>")
    return 0


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--burst", type=int, default=1, help="number of calls (default 1)")
    ap.add_argument("--workers", type=int, default=1, help="calls at the same time (the pipeline uses 2)")
    ap.add_argument("--image", help="a page image to send, as the LLM assist stage does")
    ap.add_argument("--side", type=int, default=2048, help="longest image side (llm_canon.json image_side)")
    ap.add_argument("--deployment", help="try another deployment (model) instead of AZURE_OPENAI_DEPLOYMENT")
    ap.add_argument("--endpoint", help="another endpoint instead of AZURE_OPENAI_ENDPOINT (same key unless --key-env)")
    ap.add_argument("--api-version", help="another api-version instead of AZURE_OPENAI_API_VERSION")
    ap.add_argument("--key-env", help="name of an environment variable holding another resource's key")
    ap.add_argument("--effort", help="reasoning effort for reasoning models (GPT-5: minimal / low / medium / high; GPT-6: none / low / medium / high / xhigh)")
    ap.add_argument("--list", action="store_true", help="list the resource's deployments (name, model, version) and stop")
    args = ap.parse_args()

    s = dict(llm_judge.settings())
    if args.deployment:
        s["deployment"] = args.deployment
    if args.endpoint:
        s["endpoint"] = args.endpoint.rstrip("/")
    if args.api_version:
        s["api_version"] = args.api_version
    if args.effort:
        s["reasoning_effort"] = args.effort
    if args.key_env:
        import os

        s["key"] = os.environ.get(args.key_env, "")
        if not s["key"]:
            print(f"environment variable {args.key_env} is empty")
            return 1
    missing = [k for k in ("endpoint", "key", "deployment") if not s.get(k)]
    if missing:
        print("missing in core-pipeline/.env: " + ", ".join(f"AZURE_OPENAI_{k.upper()}" for k in missing))
        return 1
    if args.list:
        return list_deployments(s["endpoint"], s["key"])
    url = f"{s['endpoint']}/openai/deployments/{s['deployment']}/chat/completions?api-version={s['api_version']}"
    print(f"endpoint: {s['endpoint']}\ndeployment: {s['deployment']}   api-version: {s['api_version']}"
          f"   reasoning model: {'yes, effort ' + llm_judge.effort_for(s['deployment'], s.get('reasoning_effort') or 'minimal') if llm_judge.reasoning_model(s['deployment']) else 'no'}")
    if any((args.deployment, args.endpoint, args.api_version, args.key_env)):
        print("(overridden for this run only; core-pipeline/.env is not changed)")

    content: list = [{"type": "text", "text": 'Reply with the JSON {"ok": true}.'}]
    if args.image:
        content.append(image_part(args.image, args.side))
    body = llm_judge.request_body([{"role": "user", "content": content}], s["deployment"],
                                  s.get("reasoning_effort") or "minimal")

    print(f"\n{args.burst} call(s), {args.workers} at a time\n")
    started = time.time()
    with ThreadPoolExecutor(max_workers=max(1, args.workers)) as pool:
        results = list(pool.map(lambda n: one_call(n, url, s["key"], body), range(1, args.burst + 1)))
    for r in results:
        line = f"#{r['n']:>3}  {r['status']}  {r['seconds']:>5}s"
        if r.get("tokens"):
            line += f"  tokens {r['tokens']}"
        h = r.get("headers") or {}
        if h.get("x-ratelimit-remaining-requests") or h.get("x-ratelimit-remaining-tokens"):
            line += f"  left: {h.get('x-ratelimit-remaining-requests', '?')} req, {h.get('x-ratelimit-remaining-tokens', '?')} tokens"
        if h.get("retry-after") or h.get("retry-after-ms"):
            line += f"  retry-after {h.get('retry-after') or ''}{' (' + h['retry-after-ms'] + ' ms)' if h.get('retry-after-ms') else ''}"
        if r.get("error"):
            line += f"  ERROR {r['error']}"
        print(line)

    codes: dict = {}
    for r in results:
        codes[r["status"]] = codes.get(r["status"], 0) + 1
    print(f"\nsummary: {codes}  in {round(time.time() - started, 1)}s")
    if any(r["status"] == 429 for r in results):
        print("429 = the deployment's per-minute quota is used up: raise its tokens-per-minute in Azure AI Foundry "
              "(Deployments -> the deployment -> Edit), or lower llm_canon.json workers.")
    if any(r["status"] == 400 for r in results):
        print("400 = Azure refused the request; the ERROR above names why (content_filter, image, api-version, ...).")
    return 0 if all(r["status"] == 200 for r in results) else 2


if __name__ == "__main__":
    sys.exit(main())
