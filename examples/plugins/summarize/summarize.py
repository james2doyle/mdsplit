#!/usr/bin/env python3
"""Example MD Split plugin: insert a short local summary after the selection."""

import os
import sys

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


def summarize(text, limit=40):
    words = text.split()
    if not words:
        return ""
    summary = " ".join(words[:limit])
    if len(words) > limit:
        summary += "…"
    return f"\n\n**Summary:** {summary}"


def main():
    invocation_id = os.environ["MD_SPLIT_INVOCATION_ID"]
    context = call("GetContext", GLib.Variant("(s)", (invocation_id,)))
    replacement = summarize(context["target_text"])
    call(
        "ApplyResult",
        GLib.Variant(
            "(sus)",
            (invocation_id, context["revision"], replacement),
        ),
    )


if __name__ == "__main__":
    try:
        main()
    except Exception as error:
        print(f"summarize: {error}", file=sys.stderr)
        raise SystemExit(1)