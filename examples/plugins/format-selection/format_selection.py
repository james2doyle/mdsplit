#!/usr/bin/env python3
"""Example MD Split plugin: normalize a selected Markdown fragment."""

import os
import re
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


def format_markdown(text):
    lines = []
    fence_char = ""
    fence_len = 0
    for raw_line in text.splitlines():
        if fence_char:
            # Inside a fenced code block: preserve the line verbatim.
            lines.append(raw_line)
            close = re.match(r"^ {0,3}(`{3,}|~{3,})[ \t]*$", raw_line)
            if (
                close
                and close.group(1)[0] == fence_char
                and len(close.group(1)) >= fence_len
            ):
                fence_char = ""
                fence_len = 0
            continue
        fence = re.match(r"^ {0,3}(`{3,}|~{3,})(.*)$", raw_line)
        if fence and not (fence.group(1).startswith("`") and "`" in fence.group(2)):
            fence_char = fence.group(1)[0]
            fence_len = len(fence.group(1))
            lines.append(raw_line)
            continue
        line = raw_line.rstrip()
        # A closing hash run is only a closing sequence when preceded by
        # whitespace, so titles such as "C#" or "#hashtag" survive.
        match = re.match(
            r"^( {0,3})(#{1,6})[ \t]+(.*?)(?:[ \t]+#+)?[ \t]*$", line
        )
        if match:
            indent, marker, title = match.groups()
            line = f"{indent}{marker} {title}" if title else f"{indent}{marker}"
        lines.append(line)
    formatted = "\n".join(lines)
    if text.endswith("\n"):
        formatted += "\n"
    return formatted


def main():
    invocation_id = os.environ["MD_SPLIT_INVOCATION_ID"]
    context = call("GetContext", GLib.Variant("(s)", (invocation_id,)))
    replacement = format_markdown(context["target_text"])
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
        print(f"format-selection: {error}", file=sys.stderr)
        raise SystemExit(1)