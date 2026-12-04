# SPDX-License-Identifier: MIT

"""Compatibility helpers for Pango markup produced by GTK libraries."""

from __future__ import annotations

import re

# GtkSourceView serializes colors as #RRGGBBAA. Pango accepts the alpha byte
# for foreground/background, but not for underline/overline/strikethrough.
_DECORATION_ALPHA_COLOR = re.compile(
    r'(?P<prefix>\b(?:underline_color|overline_color|strikethrough_color)="'
    r'#[0-9a-fA-F]{6})[0-9a-fA-F]{2}(?P<suffix>")'
)


def pango_safe_markup(markup: str) -> str:
    """Drop alpha bytes Pango cannot parse from decoration color attributes."""
    return _DECORATION_ALPHA_COLOR.sub(r"\g<prefix>\g<suffix>", markup)