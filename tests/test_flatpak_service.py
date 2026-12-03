"""Headless checks for Flatpak D-Bus service mode (issue #3)."""

from __future__ import annotations

import json
import sys
from pathlib import Path

SOURCE_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(SOURCE_ROOT))

from src import APP_ID  # noqa: E402
from src.cli_install import wrapper_text  # noqa: E402

manifest = json.loads((SOURCE_ROOT / "io.github.james2doyle.MdSplit.json").read_text(encoding="utf-8"))
finish_args = manifest["finish-args"]

# Service mode needs a session-D-Bus connection inside Flatpak. The workaround
# in issue #3 uses `flatpak run --socket=session-bus`; bake in the narrow
# session-bus permission, not system bus or wildcard D-Bus names.
assert "--socket=session-bus" in finish_args, finish_args
assert "--socket=system-bus" not in finish_args, finish_args
assert "--system-bus" not in finish_args, finish_args
assert not any(arg == "--own-name=*" for arg in finish_args), finish_args
assert not any(arg == "--talk-name=*" for arg in finish_args), finish_args
assert not any(arg.startswith("--system-own-name=") for arg in finish_args), finish_args
assert not any(arg.startswith("--system-talk-name=") for arg in finish_args), finish_args
# Still no extra filesystem permissions.
assert "--filesystem=host" not in finish_args, finish_args
assert "--filesystem=host-root" not in finish_args, finish_args
assert "--filesystem=/" not in finish_args, finish_args

service = (SOURCE_ROOT / "data" / f"{APP_ID}.service.in").read_text(encoding="utf-8")
assert f"Name={APP_ID}" in service, service
assert "Exec=@bindir@/md_split --gapplication-service" in service, service
assert "flatpak run" not in service, service

desktop = (SOURCE_ROOT / "data" / f"{APP_ID}.desktop.in").read_text(encoding="utf-8")
assert "DBusActivatable=true" in desktop, desktop

meson = (SOURCE_ROOT / "src" / "meson.build").read_text(encoding="utf-8")
data_meson = (SOURCE_ROOT / "data" / "meson.build").read_text(encoding="utf-8")
assert f"'{APP_ID}.service.in'" in data_meson, data_meson
assert "'dbus-1' / 'services'" in data_meson, data_meson

# `md_split` passes service mode through unchanged; Flatpak permissions come
# from the packaged manifest, not from extra `flatpak run` options injected by
# the wrapper. Direct `flatpak run --socket=session-bus ...` remains a fallback.
wrapped = wrapper_text(APP_ID)
assert wrapped == f"#!/bin/sh\nexec flatpak run {APP_ID} \"$@\"\n", wrapped
assert "md_split --gapplication-service" not in wrapped  # pass-through via `"$@"`

# Docs and service-mode help must match the packaged permission.
docs_dbus = (SOURCE_ROOT / "docs" / "dbus.md").read_text(encoding="utf-8")
readme = (SOURCE_ROOT / "README.md").read_text(encoding="utf-8")
flathub = (SOURCE_ROOT / "docs" / "flathub.md").read_text(encoding="utf-8")
agent_help = (SOURCE_ROOT / "src" / "agent_dbus.py").read_text(encoding="utf-8")
for text in (docs_dbus, readme, flathub, agent_help):
    assert "md_split --gapplication-service" in text or "`md_split --gapplication-service`" in text, text[:200]
assert "flatpak run --socket=session-bus io.github.james2doyle.MdSplit --gapplication-service" in docs_dbus
assert "--socket=session-bus" in docs_dbus
assert "--socket=session-bus" in flathub or "--socket=session-bus" in readme
assert "--socket=session-bus" in agent_help
assert "No extra `finish-args`" in flathub and "filesystem" in flathub

# Release CI must smoke-test the real packaged Flatpak service, not only lint
# the manifest. `Publish Flatpak` and `CI` consume the same manifest; release
# uses the same packaged permissions. No separate permission list exists there.
release = (SOURCE_ROOT / ".github" / "workflows" / "release.yml").read_text(encoding="utf-8")
publish = (SOURCE_ROOT / ".github" / "workflows" / "publish.yml").read_text(encoding="utf-8")
ci = (SOURCE_ROOT / ".github" / "workflows" / "ci.yml").read_text(encoding="utf-8")
assert "Smoke-test service mode" in release, release
for marker in (
    "gdbus wait",
    "Agent1.GetStatus",
    "Agent1.ListWindows",
    "org.freedesktop.Application.Open",
    "Agent1.GetDocument",
):
    assert marker in release, marker
assert "io.github.james2doyle.MdSplit.json" in publish, publish
assert "io.github.james2doyle.MdSplit.json" in ci, ci
# `Publish Flatpak` uses AetherPak's reusable workflow, which does not forward
# user lint exceptions; `CI flatpak-lint` applies `.flatpak-exceptions.json`.
assert "run-linter: false" in publish, publish
assert "flatpak-builder-lint" in ci, ci
assert "--user-exceptions .flatpak-exceptions.json" in ci, ci

print("ok: Flatpak service mode", flush=True)
