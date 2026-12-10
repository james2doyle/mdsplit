#!/usr/bin/env python3
"""Example MD Split plugin: summarize a selection with an OpenAI-compatible API.

The response opens in a new MD Split instance. Set OPENAI_API_KEY in the
environment before starting MD Split. Optional: OPENAI_BASE_URL (default
https://api.openai.com/v1) and OPENAI_MODEL (default gpt-6-luna). The manifest
passes only those three variables to the plugin. Use an https:// base URL for
remote endpoints; an http:// URL sends the API key and the selected text
unencrypted (sensible only for a local server). Use --dry-run to inspect the
request without D-Bus, a key, or network.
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
DEFAULT_BASE_URL = "https://api.openai.com/v1"
DEFAULT_MODEL = "gpt-6-luna"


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
    model = (os.environ.get("OPENAI_MODEL") or "").strip()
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
    base = (os.environ.get("OPENAI_BASE_URL") or "").strip() or DEFAULT_BASE_URL
    base = base.rstrip("/")
    if base.endswith("/chat/completions"):
        return base
    return f"{base}/chat/completions"


def api_key_value():
    key = (os.environ.get("OPENAI_API_KEY") or "").strip()
    if not key:
        raise RuntimeError("OPENAI_API_KEY is not set")
    return key


def _error_detail(body, secret):
    """Extract a short, secret-free message from an API error body."""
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
    api_key = api_key_value()
    request = urllib.request.Request(
        endpoint(),
        data=json.dumps(request_payload(text)).encode("utf-8"),
        headers={
            "Authorization": f"Bearer {api_key}",
            "Content-Type": "application/json",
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
            f"OpenAI-compatible API HTTP {error.code}{suffix}"
        ) from error
    except urllib.error.URLError as error:
        raise RuntimeError(
            f"Could not reach the OpenAI-compatible API: {error.reason}"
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
        raise RuntimeError("API returned an empty response")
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
        print(f"llm-openai: {error}", file=sys.stderr)
        raise SystemExit(1)