#!/usr/bin/env python3
"""Example MD Split plugin: summarize a selection with the Cloudflare API.

The response opens in a new MD Split instance. Set CLOUDFLARE_ACCOUNT_ID and
CLOUDFLARE_API_TOKEN (a Cloudflare API token with the Account > Workers AI >
Read permission; the legacy CLOUDFLARE_AIG_TOKEN name is also accepted) in the
environment before starting MD Split. The default model requires paid access
(Workers Paid or prepaid AI Gateway credits); set CLOUDFLARE_MODEL to use a
different model. The manifest passes only those variables to the plugin.
Use --dry-run to inspect the request without D-Bus, a key, or network.
"""

import json
import os
import shutil
import subprocess
import sys
import tempfile
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

import gi

gi.require_version("Gio", "2.0")
gi.require_version("GLib", "2.0")
from gi.repository import Gio, GLib

BUS_NAME = os.environ.get(
    "MD_SPLIT_BUS_NAME", "io.github.james2doyle.MdSplit"
)
OBJECT_PATH = os.environ.get(
    "MD_SPLIT_OBJECT_PATH", "/io/github/james2doyle/MdSplit/plugins"
)
INTERFACE = "io.github.james2doyle.MdSplit.Plugin1"
DEFAULT_MODEL = "@cf/thinkingmachines/inkling-2-small"


def call(method, parameters):
    bus = Gio.bus_get_sync(Gio.BusType.SESSION, None)
    return bus.call_sync(
        BUS_NAME,
        OBJECT_PATH,
        INTERFACE,
        method,
        parameters,
        None,
        Gio.DBusCallFlags.NONE,
        -1,
        None,
    )[0]


def request_payload(text):
    model = (os.environ.get("CLOUDFLARE_MODEL") or "").strip()
    return {
        "model": model or DEFAULT_MODEL,
        "messages": [
            {
                "role": "system",
                "content": "Summarize the user's Markdown concisely.",
            },
            {"role": "user", "content": text},
        ],
    }


def endpoint():
    account_id = (os.environ.get("CLOUDFLARE_ACCOUNT_ID") or "").strip()
    if not account_id:
        raise RuntimeError("CLOUDFLARE_ACCOUNT_ID is not set")
    account_id = urllib.parse.quote(account_id, safe="")
    return f"https://api.cloudflare.com/client/v4/accounts/{account_id}/ai/v1/chat/completions"


def api_token():
    for name in ("CLOUDFLARE_API_TOKEN", "CLOUDFLARE_AIG_TOKEN"):
        token = (os.environ.get(name) or "").strip()
        if token:
            return token
    raise RuntimeError("CLOUDFLARE_API_TOKEN is not set")


def _error_detail(body, secret):
    """Extract a short, secret-free message from a Cloudflare error body."""
    text = body.decode("utf-8", errors="replace").strip()
    detail = ""
    try:
        payload = json.loads(text)
    except ValueError:
        payload = None
    if isinstance(payload, dict):
        error = payload.get("error")
        if isinstance(error, dict):
            detail = str(error.get("message") or "")
        elif error:
            detail = str(error)
        if not detail and isinstance(payload.get("errors"), list):
            parts = []
            for item in payload["errors"]:
                if isinstance(item, dict) and item.get("message"):
                    parts.append(str(item["message"]))
                elif item:
                    parts.append(str(item))
            detail = "; ".join(parts)
    detail = " ".join((detail or text).split())
    if secret:
        detail = detail.replace(secret, "[redacted]")
    return detail[:500]


class _StripRedirectAuth(urllib.request.HTTPRedirectHandler):
    """Drop Authorization when a redirect leaves the original origin."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        new = super().redirect_request(req, fp, code, msg, headers, newurl)
        if new is None:
            return None
        old = urllib.parse.urlparse(req.full_url)
        target = urllib.parse.urlparse(new.full_url)
        if (target.scheme, target.netloc) != (old.scheme, old.netloc):
            for store in (new.headers, new.unredirected_hdrs):
                for key in [
                    name for name in store if name.lower() == "authorization"
                ]:
                    del store[key]
        return new


def summarize(text):
    api_key = api_token()
    request = urllib.request.Request(
        endpoint(),
        data=json.dumps(request_payload(text)).encode("utf-8"),
        headers={
            "Authorization": f"Bearer {api_key}",
            "Content-Type": "application/json",
            "cf-aig-gateway-id": "default",
        },
        method="POST",
    )
    opener = urllib.request.build_opener(_StripRedirectAuth())
    try:
        with opener.open(request, timeout=60) as response:
            payload = json.load(response)
    except urllib.error.HTTPError as error:
        detail = _error_detail(error.read(), api_key)
        suffix = f": {detail}" if detail else ""
        raise RuntimeError(
            f"Cloudflare API HTTP {error.code}{suffix}"
        ) from error
    except urllib.error.URLError as error:
        raise RuntimeError(
            f"Could not reach the Cloudflare API: {error.reason}"
        ) from error
    choices = payload.get("choices") if isinstance(payload, dict) else None
    content = None
    if choices and isinstance(choices[0], dict):
        message = choices[0].get("message") or {}
        if isinstance(message, dict):
            content = message.get("content")
    if isinstance(content, list):
        content = "".join(
            part.get("text", "") if isinstance(part, dict) else str(part)
            for part in content
        )
    if not isinstance(content, str) or not content.strip():
        raise RuntimeError("Cloudflare API returned an empty response")
    return content.strip()


def response_directory():
    """Return a cache directory visible to a newly launched instance.

    XDG_CACHE_HOME may point at /tmp, which is private to a Flatpak instance.
    In that case fall back to ~/.cache, which the Flatpak manifest shares via
    --filesystem=home. A cache already inside the home directory is fine.
    """
    home = Path.home()
    cache = Path(GLib.get_user_cache_dir())
    try:
        cache.resolve().relative_to(home.resolve())
    except (OSError, RuntimeError, ValueError):
        cache = home / ".cache"
    return cache / "md-split" / "llm"


def write_response(markdown):
    """Write the response to a private Markdown file in the app cache."""
    directory = response_directory()
    directory.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(
        mode="w",
        encoding="utf-8",
        prefix="response-",
        suffix=".md",
        dir=directory,
        delete=False,
    ) as handle:
        handle.write(markdown.rstrip() + "\n")
        return handle.name


def open_new_instance(path):
    """Open ``path`` in a detached MD Split instance."""
    launcher = shutil.which("md_split")
    if launcher is None:
        flatpak_launcher = "/app/bin/md_split"
        if os.path.isfile(flatpak_launcher) and os.access(
            flatpak_launcher, os.X_OK
        ):
            launcher = flatpak_launcher
    if launcher is None:
        raise RuntimeError(
            "md_split was not found on PATH; use its absolute path instead"
        )
    subprocess.Popen(
        [launcher, "--new-instance", path],
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        start_new_session=True,
    )


def main():
    if "--dry-run" in sys.argv[1:]:
        print(json.dumps(request_payload("<selected text>"), indent=2))
        return

    invocation_id = os.environ["MD_SPLIT_INVOCATION_ID"]
    context = call("GetContext", GLib.Variant("(s)", (invocation_id,)))
    replacement = summarize(context["target_text"])
    open_new_instance(write_response(replacement))


if __name__ == "__main__":
    try:
        main()
    except Exception as error:
        print(f"llm-cloudflare: {error}", file=sys.stderr)
        raise SystemExit(1)
