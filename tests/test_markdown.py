"""Headless tests for Markdown parsing and Pango markup generation."""

import os
import sys
import tempfile
import time
from pathlib import Path

SOURCE_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, SOURCE_ROOT)

from details_cases import DETAILS_NEGATIVE, DETAILS_POSITIVE
from gi.repository import Gio

from src.markdown_parser import (
    create_parser,
    parse_front_matter_entries,
    split_front_matter_lines,
)
from src.renderer import MarkdownRenderer

# Collapsible sections are a narrow block-level extension. The parser keeps
# arbitrary raw HTML disabled, and code/escaped/inline forms stay literal.
assert create_parser().options["html"] is False

# Leading YAML front matter is one token; the following Markdown is normal.
front_parser = create_parser()
front_tokens = front_parser.parse(
    "---\ntitle: Hello\ntags: [a, b]\n---\n# Heading\n"
)
assert [token.type for token in front_tokens] == [
    "front_matter",
    "heading_open",
    "inline",
    "heading_close",
], [token.type for token in front_tokens]
assert front_tokens[0].content == "title: Hello\ntags: [a, b]"
assert front_tokens[0].map == [0, 4]
assert front_tokens[3].tag == "h1"

# A `...` YAML end marker closes the same leading block.
dots_tokens = front_parser.parse("---\ntitle: Hello\n...\n\nBody\n")
assert dots_tokens[0].type == "front_matter"
assert dots_tokens[0].content == "title: Hello"

# Unclosed, indented, mid-document and non-delimiter leading lines stay normal
# Markdown, as does anything inside fenced or indented code.
for name, source in {
    "unclosed": "---\ntitle: Hello\n# Heading\n",
    "indented-opener": "  ---\ntitle: Hello\n---\n# Heading\n",
    "mid-document": "# Heading\n\n---\ntitle: Hello\n---\n",
    "opening-text": "--- note\ntitle: Hello\n---\n# Heading\n",
    "long-opening": "----\ntitle: Hello\n----\n# Heading\n",
    "indented-closer": "---\ntitle: Hello\n  ---\n# Heading\n",
}.items():
    tokens = front_parser.parse(source)
    assert "front_matter" not in [token.type for token in tokens], name

fenced_tokens = front_parser.parse("```\n---\ntitle: Hello\n---\n```\n")
assert [token.type for token in fenced_tokens] == ["fence"]
indented_tokens = front_parser.parse(
    "    ---\n    title: Hello\n    ---\n"
)
assert [token.type for token in indented_tokens] == ["code_block"]

# Simple key/value metadata is recognized without a YAML dependency; complex
# shapes fall back to verbatim display.
assert parse_front_matter_entries(
    "title: Hello\ntags: [a, b]\n"
) == [("title", "Hello"), ("tags", "[a, b]")]
assert parse_front_matter_entries("title: <b>safe & sound</b>") == [
    ("title", "<b>safe & sound</b>")
]
assert parse_front_matter_entries("tags:\n  - a\n  - b\n") is None
assert parse_front_matter_entries("title: Hello # comment\n") == [
    ("title", "Hello # comment")
]
assert split_front_matter_lines(["---", "title: x", "...", "# Body"])[0] == [
    "---",
    "title: x",
    "...",
]
for opener in ("<details>", "<details   >"):
    tokens = create_parser().parse(
        f"{opener}\n<summary>More</summary>\n\nbody\n\n</details>\n"
    )
    assert tokens[0].type == "details_open"
    assert "open" not in tokens[0].attrs, (opener, tokens[0].attrs)

for name, source in DETAILS_POSITIVE.items():
    tokens = create_parser().parse(source)
    types = [token.type for token in tokens]
    assert "details_open" in types, (name, types)
    assert "details_close" in types, (name, types)
    assert "summary_open" in types, (name, types)
    details = next(token for token in tokens if token.type == "details_open")
    assert bool(details.attrs.get("open") == "") is (name == "open"), name
    if name in {"closed", "open", "blank-before-summary", "formatted-summary"}:
        assert any(
            child.type == "strong_open"
            for token in tokens
            if token.type == "inline"
            for child in token.children or []
        ), name
    if name == "nested":
        assert types.count("details_open") == 2, types
    if name == "closer-inside-code":
        assert any(
            token.type == "fence" and "</details>" in token.content
            for token in tokens
        ), types
    if name == "raw-wrapper-in-body":
        assert types.count("details_open") == 1, types

for name, source in DETAILS_NEGATIVE.items():
    tokens = create_parser().parse(source)
    types = {token.type for token in tokens}
    assert not {
        "details_open",
        "details_close",
        "summary_open",
        "summary_close",
        "html_block",
        "html_inline",
    } & types, (name, types)
    if name in {"fenced-code", "closer-inside-code"}:
        assert "fence" in types, (name, types)
    if name == "indented-code":
        assert "code_block" in types, (name, types)
    if name == "inline-code":
        assert any(
            child.type == "code_inline"
            for token in tokens
            for child in token.children or []
        ), (name, tokens)
    if name == "inline-code-tag":
        assert any(
            child.type == "text" and "<code>" in child.content
            for token in tokens
            for child in token.children or []
        ), (name, tokens)

renderer = MarkdownRenderer()

markup = renderer.inline_markup(
    "A **bold**, *italic*, ~~strike~~ and `code` paragraph."
)
assert "<b>bold</b>" in markup
assert "<i>italic</i>" in markup
assert "<s>strike</s>" in markup
assert 'font_family="monospace"' in markup
assert ">code</span>" in markup

markup = renderer.inline_markup(
    "Bare https://gnome.org and www.example.org and me@example.com."
)
assert '<a href="https://gnome.org">https://gnome.org</a>' in markup
assert '<a href="http://www.example.org">www.example.org</a>' in markup
assert '<a href="mailto:me@example.com">me@example.com</a>' in markup

markup = renderer.inline_markup(
    "[link](https://example.com) and [bad](javascript:alert(1))"
)
assert '<a href="https://example.com">link</a>' in markup
assert '<a href="javascript:' not in markup

markup = renderer.inline_markup("![alt text](image.png)")
assert "[alt text]" in markup
assert "<img" not in markup

markup = renderer.inline_markup("A <u>native underline</u>.")
assert "<u>native underline</u>" in markup
markup = renderer.inline_markup("An <u>unclosed tag")
assert "&lt;u&gt;unclosed tag" in markup
markup = renderer.inline_markup("`<u>code</u>`")
assert "&lt;u&gt;code&lt;/u&gt;" in markup

# Duplicate heading anchors follow GitHub's -1, -2 numbering.
renderer._heading_slugs = {}
assert [renderer._unique_slug("Foo") for _ in range(3)] == [
    "foo",
    "foo-1",
    "foo-2",
]

# Underline tags are promoted only when they nest with the surrounding markup.
markup = renderer.inline_markup("**<u>bold</u>**")
assert "<b><u>bold</u></b>" in markup, markup
markup = renderer.inline_markup("<u>**bold**</u>")
assert "<u><b>bold</b></u>" in markup, markup

# A pair that crosses emphasis or link boundaries is not promoted.
crossed = "[<u>link](https://example.com) outside</u>"
markup = renderer.inline_markup(crossed)
assert '<a href="https://example.com">' in markup, markup
assert "&lt;u&gt;link" in markup, markup
assert "<u>" not in markup, markup
markup = renderer.inline_markup("**<u>bold**</u>")
assert "<b>&lt;u&gt;bold</b>&lt;/u&gt;" in markup, markup

dark_markup = renderer.inline_markup("`code`", dark=True)
assert 'background="#3d3f42"' in dark_markup

# A soft line break flows like HTML; two trailing spaces force a newline.
soft = renderer.inline_markup("first line\nsecond line")
assert "\n" not in soft, soft
assert "first line second line" in soft, soft
hard = renderer.inline_markup("first line  \nsecond line")
assert "first line\nsecond line" in hard, hard

# Pathological autolink inputs must stay fast enough for the UI thread. The
# generous ceiling still catches the former multi-second quadratic behavior.
adversarial = {
    "colon-heavy": ":" * 16_000,
    "protocol-heavy": "a:" * 8_000,
    "email-heavy": "a@" * 8_000,
    "unmatched-parens": "http://a" + ")" * 64_000,
    "entities": "&" * 256_000,
}
for label, source in adversarial.items():
    started = time.process_time()
    renderer.inline_markup(source)
    elapsed = time.process_time() - started
    assert elapsed < 1.5, f"{label} took {elapsed:.3f}s"

renderer._base_dir = Path("/tmp/docs")
assert (
    renderer._resolve_link("guide.md?plain=1#L2")
    == "file:///tmp/docs/guide.md?plain=1#L2"
)
assert renderer._resolve_link("//example.com/path") is None
assert renderer._resolve_link("http://[") is None
assert renderer._resolve_image("http://[") is None

# Relative paths may not escape the document directory.
with tempfile.TemporaryDirectory() as docs, tempfile.TemporaryDirectory() as outside:
    docs_path = Path(docs)
    outside_path = Path(outside)
    (docs_path / "guide.md").write_text("# Guide", encoding="utf-8")
    (docs_path / "dot.png").write_bytes(b"png")
    (outside_path / "secret.png").write_bytes(b"png")
    escape = str(outside_path / "secret.png")

    renderer._base_dir = docs_path
    renderer._base_file = None
    assert renderer._resolve_link("guide.md") == (
        (docs_path / "guide.md").as_uri()
    )
    assert renderer._resolve_link("sub/../guide.md") == (
        (docs_path / "guide.md").as_uri()
    )
    for href in ("../outside.md", "%2E%2E/outside.md", "/etc/passwd"):
        assert renderer._resolve_link(href) is None, href
    for src in (
        "../secret.png",
        "%2E%2E/secret.png",
        escape,
        "%2Fetc%2Fpasswd",
    ):
        assert renderer._resolve_image(src) is None, src
    assert renderer._resolve_image("dot.png") == ("file", docs_path / "dot.png")

    # The same containment applies when resolution starts from Gio.File.
    renderer._base_dir = None
    renderer._base_file = Gio.File.new_for_path(str(docs_path / "doc.md"))
    assert renderer._resolve_link("guide.md") == (
        (docs_path / "guide.md").as_uri()
    )
    assert renderer._resolve_link("../outside.md") is None
    assert renderer._resolve_image("dot.png") == (
        "file",
        docs_path / "dot.png",
    )
    assert renderer._resolve_image("../secret.png") is None
    renderer._base_file = None

print("ok: headless Markdown markup")
