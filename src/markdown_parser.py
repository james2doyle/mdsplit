# SPDX-License-Identifier: MIT

"""Shared Markdown parser configuration for preview and export."""

from __future__ import annotations

import re
import sys
from collections.abc import Callable, Sequence
from pathlib import Path

_VENDOR = Path(__file__).resolve().parent / "vendor"
if str(_VENDOR) not in sys.path:
    sys.path.insert(0, str(_VENDOR))

from markdown_it import MarkdownIt
from markdown_it.rules_block.state_block import StateBlock
from markdown_it.token import Token
from mdit_py_plugins.gfm import gfm_plugin

_UNDERLINE_TAG = re.compile(r"<(/?)u>")
_FRONT_MATTER_CLOSE = frozenset({"---", "..."})
_SIMPLE_FRONT_MATTER_ENTRY = re.compile(
    r"^([A-Za-z0-9_.-]+)[ \t]*:(?:[ \t]+(.*))?$"
)

# Deliberately narrow: only block-level details/summary constructs are
# promoted. Arbitrary raw HTML stays disabled in the parser.
_DETAILS_OPEN = re.compile(
    r"<details(?:[ \t]+(?P<open>open))?[ \t]*>"
)
_DETAILS_CLOSE = re.compile(r"</details[ \t]*>")
_SUMMARY = re.compile(r"<summary>(.*?)</summary>[ \t]*")
_FENCE_OPEN = re.compile(r"(`{3,}|~{3,})(.*)")
_RAW_HTML_OPEN = re.compile(r"<([A-Za-z][^<>]*)>")
_RAW_HTML_CLOSE = re.compile(r"</([A-Za-z][^<>]*)>")
_NON_WRAPPER_TAGS = frozenset({"details", "summary", "u"})


def split_front_matter_lines(
    lines: Sequence[str],
) -> tuple[list[str], list[str]]:
    """Split leading YAML front matter from Markdown body lines.

    Shared by the parser rule and the formatter so both recognize exactly the
    same block: a column-zero ``---`` opener on the first line (trailing spaces
    allowed) closed by a column-zero ``---`` or ``...`` line. Unclosed blocks
    are not front matter.
    """
    if not lines or lines[0].rstrip(" \t\r") != "---":
        return [], list(lines)
    for index in range(1, len(lines)):
        if lines[index].rstrip(" \t\r") in _FRONT_MATTER_CLOSE:
            return list(lines[: index + 1]), list(lines[index + 1 :])
    return [], list(lines)


def parse_front_matter_entries(
    content: str,
) -> list[tuple[str, str]] | None:
    """Return simple top-level ``key: value`` pairs, or ``None`` when complex.

    This is intentionally not a YAML parser: nested mappings/lists, comments,
    indented continuation lines and other non-simple shapes fall back to a
    verbatim monospace block in the preview and exporters.
    """
    entries: list[tuple[str, str]] = []
    for line in content.splitlines():
        if not line.strip():
            continue
        match = _SIMPLE_FRONT_MATTER_ENTRY.fullmatch(line)
        if match is None:
            return None
        entries.append((match.group(1), (match.group(2) or "").strip()))
    return entries


def _line_text(state: StateBlock, line: int) -> str:
    """Return one source line without its leading indentation or newline."""
    start = state.bMarks[line] + state.tShift[line]
    return state.src[start : state.eMarks[line]]


def _raw_tag_name(tag: str) -> str:
    tag = tag.strip()
    if not tag or tag.endswith("/"):
        return ""
    return tag.split(maxsplit=1)[0].lower()


def _fence_start(text: str) -> tuple[str, int] | None:
    match = _FENCE_OPEN.match(text)
    if match is None:
        return None
    marker = match.group(1)
    if marker[0] == "`" and "`" in match.group(2):
        return None
    return marker[0], len(marker)


def _fence_end(text: str, marker: str, length: int) -> bool:
    stripped = text.strip()
    return len(stripped) >= length and set(stripped) == {marker}


def _details_close_line(
    state: StateBlock, start_line: int, end_line: int
) -> int | None:
    """Find the matching close line, ignoring code and nested details."""
    opener_indent = state.sCount[start_line]
    depth = 0
    fence: tuple[str, int] | None = None
    raw_tags: list[str] = []

    for line in range(start_line + 1, end_line):
        if state.is_code_block(line):
            continue
        text = _line_text(state, line).rstrip(" \t")

        if fence is not None:
            if _fence_end(text, *fence):
                fence = None
            continue

        opening_fence = _fence_start(text)
        if opening_fence is not None:
            fence = opening_fence
            continue

        if raw_tags:
            close_match = _RAW_HTML_CLOSE.fullmatch(text)
            if close_match is not None:
                name = _raw_tag_name(close_match.group(1))
                if name in raw_tags:
                    while raw_tags:
                        open_name = raw_tags.pop()
                        if open_name == name:
                            break
                continue
            open_match = _RAW_HTML_OPEN.fullmatch(text)
            if open_match is not None:
                name = _raw_tag_name(open_match.group(1))
                if name and name not in _NON_WRAPPER_TAGS:
                    raw_tags.append(name)
            continue

        open_match = _RAW_HTML_OPEN.fullmatch(text)
        if open_match is not None:
            name = _raw_tag_name(open_match.group(1))
            if name and name not in _NON_WRAPPER_TAGS:
                raw_tags.append(name)
                continue

        if _DETAILS_OPEN.fullmatch(text):
            if not _follows_raw_html_open(state, line):
                depth += 1
            continue
        if _DETAILS_CLOSE.fullmatch(text):
            if depth:
                depth -= 1
                continue
            # A closer indented into a list or other nested block is body
            # content, not the end of this details element.
            if state.sCount[line] == opener_indent:
                return line
    return None


def _follows_raw_html_open(state: StateBlock, line: int) -> bool:
    """Return True when the previous non-empty line opens a raw HTML wrapper."""
    previous_line = line - 1
    while previous_line >= 0:
        previous = _line_text(state, previous_line).rstrip(" \t")
        if previous.strip():
            break
        previous_line -= 1
    if previous_line < 0:
        return False
    match = _RAW_HTML_OPEN.fullmatch(previous)
    if match is None:
        return False
    name = _raw_tag_name(match.group(1))
    return bool(name) and name not in _NON_WRAPPER_TAGS


def _details_block(
    state: StateBlock, start_line: int, end_line: int, silent: bool
) -> bool:
    """Parse a narrow, block-level <details> container.

    The body is tokenized by the normal block parser, so Markdown inside the
    container keeps normal GFM behavior. The summary is an ordinary inline
    token and is filled by markdown-it's core inline pass.
    """
    if state.is_code_block(start_line):
        return False

    opener = _line_text(state, start_line).rstrip(" \t")
    opener_match = _DETAILS_OPEN.fullmatch(opener)
    if opener_match is None:
        return False
    if _follows_raw_html_open(state, start_line):
        return False

    close_line = _details_close_line(state, start_line, end_line)
    if close_line is None:
        return False
    if silent:
        return True

    is_open = opener_match.group("open") is not None
    body_start = start_line + 1
    summary_line: int | None = None
    summary_text = ""

    # GitHub permits blank lines between <details> and <summary>. Treat the
    # first non-empty line as the summary only when it is a complete tag.
    candidate = body_start
    while candidate < close_line and not _line_text(state, candidate).strip():
        candidate += 1
    if candidate < close_line:
        match = _SUMMARY.fullmatch(
            _line_text(state, candidate).rstrip(" \t")
        )
        if match is not None:
            summary_line = candidate
            summary_text = match.group(1).strip()
            body_start = candidate + 1

    open_token = state.push("details_open", "details", 1)
    open_token.map = [start_line, close_line + 1]
    open_token.markup = "<details>"
    if is_open:
        open_token.attrSet("open", "")
        open_token.meta["open"] = True

    body_token_start = len(state.tokens)
    old_line_max = state.lineMax
    old_indent = state.blkIndent
    old_parent_type = state.parentType
    state.lineMax = close_line
    try:
        if body_start < close_line:
            state.md.block.tokenize(state, body_start, close_line)
    finally:
        state.lineMax = old_line_max
        state.blkIndent = old_indent
        state.parentType = old_parent_type
    body_tokens = state.tokens[body_token_start:]
    del state.tokens[body_token_start:]

    summary_tokens: list[Token] = []
    if summary_line is not None:
        summary_open = state.push("summary_open", "summary", 1)
        summary_open.map = [summary_line, summary_line + 1]
        inline = state.push("inline", "", 0)
        inline.map = [summary_line, summary_line + 1]
        inline.content = summary_text
        inline.children = []
        summary_close = state.push("summary_close", "summary", -1)
        summary_close.map = [summary_line, summary_line + 1]
        summary_tokens = [summary_open, inline, summary_close]

    close_token = state.push("details_close", "details", -1)
    close_token.map = [start_line, close_line + 1]
    close_token.markup = "</details>"

    # Body tokens were appended before the summary so reference definitions in
    # the body were available to the inline parser's later core pass. Restore
    # document order now.
    state.tokens[body_token_start:] = (
        summary_tokens + body_tokens + [close_token]
    )
    state.line = close_line + 1
    return True


def _details_plugin(md: MarkdownIt) -> None:
    md.block.ruler.before(
        "paragraph",
        "details",
        _details_block,
        {"alt": ["paragraph", "reference", "blockquote", "list"]},
    )


def _front_matter_block(
    state: StateBlock, start_line: int, end_line: int, silent: bool
) -> bool:
    """Recognize one leading YAML front matter block at the document start."""
    if (
        start_line != 0
        or state.blkIndent != 0
        or state.sCount[0] != 0
        or not state.src.startswith("---")
    ):
        return False
    front_matter, _body = split_front_matter_lines(state.src.split("\n"))
    if not front_matter:
        return False
    if silent:
        return True

    close_line = len(front_matter) - 1
    old_parent = state.parentType
    old_line_max = state.lineMax
    state.parentType = "container"
    state.lineMax = close_line
    token = state.push("front_matter", "", 0)
    token.hidden = True
    token.markup = "---"
    token.content = "\n".join(front_matter[1:-1])
    token.block = True
    token.map = [0, len(front_matter)]
    state.parentType = old_parent
    state.lineMax = old_line_max
    state.line = len(front_matter)
    return True


def _front_matter_plugin(md: MarkdownIt) -> None:
    md.block.ruler.before(
        "table",
        "front_matter",
        _front_matter_block,
        {"alt": ["paragraph", "reference", "blockquote", "list"]},
    )

# Markup that the preview and export emit for inline constructs. `<u>` tags are
# only promoted when they interleave with these without crossing them.
_STRUCTURAL_TAGS = {
    "em_open": "i",
    "em_close": "/i",
    "strong_open": "b",
    "strong_close": "/b",
    "s_open": "s",
    "s_close": "/s",
}


def has_valid_underline_inline(
    token: Token,
    *,
    link_allowed: Callable[[str], bool] | None = None,
) -> bool:
    """Return True when an inline token can promote its <u> tags safely.

    Balanced pairs are promoted only when they nest correctly with emphasis,
    strikethrough and links. A pair that opens inside a link or strong span and
    closes outside it would produce misnested Pango markup, so it is left as
    literal text instead.
    """
    stack: list[str] = []
    links: list[bool] = []
    saw_tag = False
    for child in token.children or []:
        kind = child.type
        if kind == "text":
            for match in _UNDERLINE_TAG.finditer(child.content):
                saw_tag = True
                if match.group(1):
                    if not stack or stack[-1] != "u":
                        return False
                    stack.pop()
                else:
                    stack.append("u")
            continue
        if kind == "link_open":
            opens = link_allowed is None or link_allowed(
                child.attrs.get("href", "")
            )
            links.append(opens)
            if opens:
                stack.append("a")
            continue
        if kind == "link_close":
            opens = links.pop() if links else True
            if opens:
                if not stack or stack[-1] != "a":
                    return False
                stack.pop()
            continue
        tag = _STRUCTURAL_TAGS.get(kind)
        if tag is None:
            continue
        if tag.startswith("/"):
            name = tag[1:]
            if not stack or stack[-1] != name:
                return False
            stack.pop()
        else:
            stack.append(tag)
    return saw_tag and not stack


def create_parser() -> MarkdownIt:
    """Create the GFM parser used by the preview and both exporters."""
    parser = MarkdownIt(
        "commonmark",
        {
            "html": False,
            "linkify": False,
            "typographer": False,
            "breaks": False,
        },
    )
    gfm_plugin(parser, tasklists_editable=False)
    _front_matter_plugin(parser)
    _details_plugin(parser)
    return parser
