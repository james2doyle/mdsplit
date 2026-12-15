"""Smoke-test the native GTK Markdown renderer.

Run via `meson test`; skips when no display is available.
"""

import os
import struct
import sys
import tempfile
import zlib
from pathlib import Path

SOURCE_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, SOURCE_ROOT)

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Gdk", "4.0")
gi.require_version("Adw", "1")
gi.require_version("GLib", "2.0")
from gi.repository import Adw, Gdk, GLib, Gtk

if not Gtk.init_check() or Gdk.Display.get_default() is None:
    print("SKIP: no display available")
    sys.exit(77)

Adw.init()

from details_cases import DETAILS_NEGATIVE, DETAILS_POSITIVE

from src.markdown_view import MarkdownView
from src.renderer import MarkdownRenderer


def walk(widget):
    yield widget
    child = widget.get_first_child()
    while child is not None:
        yield from walk(child)
        child = child.get_next_sibling()


def walk_with_expanders(widget, seen=None):
    if seen is None:
        seen = set()
    if id(widget) in seen:
        return
    seen.add(id(widget))
    yield widget
    if isinstance(widget, Gtk.Expander):
        child = widget.get_child()
        if child is not None:
            yield from walk_with_expanders(child, seen)
    child = widget.get_first_child()
    while child is not None:
        yield from walk_with_expanders(child, seen)
        child = child.get_next_sibling()


def labels(root):
    return [widget for widget in walk(root) if isinstance(widget, Gtk.Label)]


def all_text(root):
    values = []
    for label in labels(root):
        for getter in ("get_text", "get_label"):
            try:
                value = getattr(label, getter)()
            except Exception:
                continue
            if value:
                values.append(value)
    return "\n".join(values)


def all_text_with_expanders(root):
    values = []
    for widget in walk_with_expanders(root):
        if not isinstance(widget, Gtk.Label):
            continue
        for getter in ("get_text", "get_label"):
            try:
                value = getattr(widget, getter)()
            except Exception:
                continue
            if value:
                values.append(value)
    return "\n".join(values)


def wait_for(condition, timeout_ms=4000):
    loop = GLib.MainLoop()
    state = {"timed_out": False}

    def poll():
        if condition():
            loop.quit()
            return False
        return True

    def timeout():
        state["timed_out"] = True
        loop.quit()
        return False

    GLib.timeout_add(10, poll)
    timeout_id = GLib.timeout_add(timeout_ms, timeout)
    loop.run()
    if not state["timed_out"]:
        GLib.source_remove(timeout_id)
    assert not state["timed_out"], "timed out waiting for local image"


def make_png(width: int, height: int) -> bytes:
    def chunk(kind: bytes, data: bytes) -> bytes:
        return (
            struct.pack(">I", len(data))
            + kind
            + data
            + struct.pack(">I", zlib.crc32(kind + data) & 0xFFFFFFFF)
        )

    header = struct.pack(">IIBBBBB", width, height, 8, 6, 0, 0, 0)
    raw = b"".join(b"\x00" + b"\xff\x00\x00\xff" * width for _ in range(height))
    return (
        b"\x89PNG\r\n\x1a\n"
        + chunk(b"IHDR", header)
        + chunk(b"IDAT", zlib.compress(raw))
        + chunk(b"IEND", b"")
    )


SAMPLE = """# Native Markdown

A paragraph with **bold**, *italic*, ~~strike~~, `inline code`, a
[link](https://example.com) and a bare https://gnome.org autolink.

> A quoted paragraph with *emphasis*.

- [x] Completed task
- [ ] Open task
- Nested list
  - Child item

1. First
2. Second

| Name | Value |
|:-----|------:|
| Alpha | 1 |
| Beta | 2 |

```python
print("native")
```

---

> [!NOTE]
> GitHub alerts render as native boxes.

Footnote reference[^note].

[^note]: Footnote text.

![Tiny dot](dot.png)

![Remote dot](https://127.0.0.1:9/not-fetched.png)
"""

with tempfile.TemporaryDirectory() as tmp:
    with open(os.path.join(tmp, "dot.png"), "wb") as image_file:
        image_file.write(make_png(40, 24))

    renderer = MarkdownRenderer()
    root = renderer.render(SAMPLE, base_dir=Path(tmp))
    wait_for(lambda: not renderer._local_pending)

    assert isinstance(root, Gtk.Box)
    assert root.get_first_child() is not None

    text = all_text(root)
    for expected in (
        "Native Markdown",
        "bold",
        "italic",
        "strike",
        "inline code",
        "Completed task",
        "Open task",
        "Child item",
        'print("native")',
        "GitHub alerts render as native boxes.",
        "Footnote text.",
        "Tiny dot",
        "Remote dot",
        "Remote image not loaded",
        "Name",
        "Alpha",
    ):
        assert expected in text, f"missing text: {expected!r}\n---\n{text}"
    assert "Loading image" not in text

    check_buttons = [w for w in walk(root) if isinstance(w, Gtk.CheckButton)]
    assert len(check_buttons) == 2, len(check_buttons)
    assert check_buttons[0].get_active() is True
    assert check_buttons[1].get_active() is False
    for button in check_buttons:
        assert button.get_valign() == Gtk.Align.CENTER
        content = button.get_next_sibling()
        assert isinstance(content, Gtk.Box)
        assert content.get_valign() == Gtk.Align.BASELINE_CENTER
        assert content.get_baseline_child() == 0

    grids = [w for w in walk(root) if isinstance(w, Gtk.Grid)]
    assert grids, "table grid missing"
    assert any("md-table" in grid.get_css_classes() for grid in grids)

    pictures = [w for w in walk(root) if isinstance(w, Gtk.Picture)]
    assert pictures, "image picture missing"
    assert pictures[0].get_size_request()[1] == 24, pictures[0].get_size_request()

    from src import renderer as renderer_module

    original_limit = renderer_module._MAX_IMAGE_PIXELS
    renderer_module._MAX_IMAGE_PIXELS = 100
    try:
        oversized = MarkdownRenderer().render(
            "![Too many pixels](dot.png)", base_dir=Path(tmp)
        )
    finally:
        renderer_module._MAX_IMAGE_PIXELS = original_limit
    assert not [
        widget for widget in walk(oversized) if isinstance(widget, Gtk.Picture)
    ]
    assert "Image is too large" in all_text(oversized)

    # Preview images cannot escape the document directory either.
    escaped_image = Path(tmp).parent / f"md-split-escaped-{os.getpid()}.png"
    escaped_image.write_bytes(make_png(8, 8))
    try:
        escaped_renderer = MarkdownRenderer()
        escaped_root = escaped_renderer.render(
            f"![Escaped](../{escaped_image.name})", base_dir=Path(tmp)
        )
    finally:
        escaped_image.unlink()
    assert not escaped_renderer._local_pending
    assert not [
        widget for widget in walk(escaped_root) if isinstance(widget, Gtk.Picture)
    ]
    assert "[Image: Escaped]" in all_text(escaped_root)

    code_labels = [
        w
        for w in labels(root)
        if "md-code-body" in w.get_css_classes()
    ]
    assert code_labels, "code block missing"
    assert code_labels[0].get_text().strip() == 'print("native")'
    wait_for(lambda: "<span" in (code_labels[0].get_label() or ""))
    light_code_markup = code_labels[0].get_label() or ""
    assert "<span" in light_code_markup

    dark_code_labels = [
        w
        for w in labels(
            MarkdownRenderer().render(
                '```python\nprint("native")\n```', dark=True
            )
        )
        if "md-code-body" in w.get_css_classes()
    ]
    wait_for(lambda: "<span" in (dark_code_labels[0].get_label() or ""))
    assert (dark_code_labels[0].get_label() or "") != light_code_markup

    unknown_labels = [
        w
        for w in labels(
            MarkdownRenderer().render("```not-a-language\n<&>\n```")
        )
        if "md-code-body" in w.get_css_classes()
    ]
    assert unknown_labels[0].get_text() == "<&>"
    assert "<span" not in (unknown_labels[0].get_label() or "")

    markups = "\n".join(
        label.get_label() or "" for label in labels(root)
    )
    assert 'href="https://example.com"' in markups
    assert 'href="https://gnome.org"' in markups
    assert 'href="#fn-0"' in markups
    assert "<s>strike</s>" in markups

    # Inline code keeps its background in prose but not inside table cells.
    table_code = MarkdownRenderer().render(
        "| Code |\n| --- |\n| `x` |"
    )
    cells = [
        label
        for label in labels(table_code)
        if "md-table-cell" in label.get_css_classes()
    ]
    assert cells, "table cells missing"
    cell_markup = "\n".join(label.get_label() or "" for label in cells)
    assert 'font_family="monospace"' in cell_markup, cell_markup
    assert "background=" not in cell_markup, cell_markup

    prose_code = MarkdownRenderer().render("`x`")
    prose_markup = "\n".join(
        label.get_label() or "" for label in labels(prose_code)
    )
    assert 'background="' in prose_markup, prose_markup

    # Wide tables can scroll horizontally instead of forcing the width.
    def table_scrollers(widget_root):
        return [
            widget
            for widget in walk_with_expanders(widget_root)
            if isinstance(widget, Gtk.ScrolledWindow)
            and "md-table-scroller" in widget.get_css_classes()
        ]

    wide_cols = [
        "AlphaAlphaAlpha",
        "BetaBetaBetaBeta",
        "GammaGammaGamma",
        "DeltaDeltaDelta",
        "EpsilonEpsilon",
        "ZetaZetaZetaZeta",
        "EtaEtaEtaEtaEta",
        "ThetaThetaTheta",
    ]
    wide_table = (
        "| " + " | ".join(wide_cols) + " |\n"
        + "|" + " --- |" * len(wide_cols) + "\n"
        + "| " + " | ".join(col.lower() for col in wide_cols) + " |"
    )
    scrolled_table = MarkdownRenderer().render(
        wide_table, scroll_wide_tables=True
    )
    scrollers = table_scrollers(scrolled_table)
    assert len(scrollers) == 1, scrollers
    assert scrollers[0].get_policy() == (
        Gtk.PolicyType.AUTOMATIC,
        Gtk.PolicyType.NEVER,
    ), scrollers[0].get_policy()
    assert scrollers[0].get_propagate_natural_height()
    assert not scrollers[0].get_propagate_natural_width()
    scrolled_grid = next(
        widget
        for widget in walk_with_expanders(scrolled_table)
        if isinstance(widget, Gtk.Grid)
    )
    assert not scrolled_grid.get_column_homogeneous()
    assert scrolled_grid.get_halign() == Gtk.Align.FILL
    assert scrolled_grid.get_hexpand()
    scrolled_cells = [
        label
        for label in labels(scrolled_table)
        if "md-table-cell" in label.get_css_classes()
    ]
    assert scrolled_cells, "scrolled table cells missing"
    assert all(not cell.get_wrap() for cell in scrolled_cells)

    legacy_table = MarkdownRenderer().render(wide_table)
    assert not table_scrollers(legacy_table)
    legacy_cells = [
        label
        for label in labels(legacy_table)
        if "md-table-cell" in label.get_css_classes()
    ]
    assert legacy_cells, "legacy table cells missing"
    assert all(cell.get_wrap() for cell in legacy_cells)

    # Long columns wrap at the configured cap; short columns stay nowrap.
    def table_cells(widget_root):
        return [
            label
            for label in labels(widget_root)
            if "md-table-cell" in label.get_css_classes()
        ]

    mixed_table = (
        "| ID | Note |\n| --- | --- |\n| a | "
        + "word " * 30
        + "|\n| bb | short |"
    )
    mixed_cells = table_cells(
        MarkdownRenderer().render(mixed_table, scroll_wide_tables=True)
    )
    assert not mixed_cells[0].get_wrap()
    assert not mixed_cells[2].get_wrap()
    assert all(
        cell.get_wrap() and cell.get_max_width_chars() == 45
        for cell in (mixed_cells[1], mixed_cells[3], mixed_cells[5])
    )
    uncapped_cells = table_cells(
        MarkdownRenderer().render(
            mixed_table,
            scroll_wide_tables=True,
            table_column_max_chars=0,
        )
    )
    assert all(not cell.get_wrap() for cell in uncapped_cells)
    narrow_cells = table_cells(
        MarkdownRenderer().render(
            mixed_table,
            scroll_wide_tables=True,
            table_column_max_chars=10,
        )
    )
    assert all(
        cell.get_max_width_chars() == 10
        for cell in (narrow_cells[1], narrow_cells[3], narrow_cells[5])
    )

    # Nested tables scroll too, including inside collapsed details.
    quoted_table = "\n".join("> " + line for line in wide_table.splitlines())
    quoted = MarkdownRenderer().render(
        quoted_table, scroll_wide_tables=True
    )
    assert len(table_scrollers(quoted)) == 1, "blockquote table not scrolled"
    details_table = (
        "<details>\n<summary>More</summary>\n\n"
        + wide_table
        + "\n\n</details>\n"
    )
    collapsed = MarkdownRenderer().render(
        details_table, scroll_wide_tables=True
    )
    assert len(table_scrollers(collapsed)) == 1, "details table not scrolled"

    # A scrolled wide table no longer forces the preview minimum width,
    # and its horizontal adjustment extends beyond the allocated page.
    host = Gtk.Window()
    host.set_default_size(480, 360)
    wide_view = MarkdownView()
    wide_view.set_scroll_wide_tables(True)
    wide_view.set_markdown(wide_table)
    host.set_child(wide_view)
    host.present()
    while GLib.MainContext.default().iteration(False):
        pass
    wide_content = wide_view.content_widget()
    assert wide_content is not None
    wide_grid = next(
        widget for widget in walk(wide_content) if isinstance(widget, Gtk.Grid)
    )
    grid_natural = wide_grid.measure(Gtk.Orientation.HORIZONTAL, -1).natural
    view_minimum = wide_view.measure(Gtk.Orientation.HORIZONTAL, -1).minimum
    assert view_minimum < grid_natural, (view_minimum, grid_natural)
    wide_scroller = table_scrollers(wide_content)[0]
    hadjustment = wide_scroller.get_hadjustment()
    wait_for(
        lambda: hadjustment.get_upper() > hadjustment.get_page_size(),
    )
    host.destroy()
    wide_view.shutdown()

    # Scrolled columns size to their own content: a short column beside
    # a long capped cell stays narrow, and a short table fills the
    # viewport width instead of scrolling.
    def allocated_table(markdown):
        sizing_host = Gtk.Window()
        sizing_host.set_default_size(480, 360)
        sizing_view = MarkdownView()
        sizing_view.set_scroll_wide_tables(True)
        sizing_view.set_markdown(markdown)
        sizing_host.set_child(sizing_view)
        sizing_host.present()
        while GLib.MainContext.default().iteration(False):
            pass
        content = sizing_view.content_widget()
        assert content is not None
        grid = next(
            widget
            for widget in walk(content)
            if isinstance(widget, Gtk.Grid)
        )
        wait_for(lambda: grid.compute_bounds(content)[1].get_width() > 0)
        return sizing_host, sizing_view, grid

    def cell_widths(grid, content):
        widths = []
        for label in labels(content):
            if "md-table-cell" not in label.get_css_classes():
                continue
            success, rect = label.compute_bounds(grid)
            assert success, label.get_text()
            widths.append(rect.get_width())
        return widths

    unequal_table = (
        "| ID | Note |\n| --- | --- |\n| a | "
        + "word " * 30
        + "|\n| bb | short |"
    )
    sizing_host, sizing_view, sizing_grid = allocated_table(unequal_table)
    widths = cell_widths(sizing_grid, sizing_view.content_widget())
    assert widths[0] < widths[1] / 3, widths
    sizing_host.destroy()
    sizing_view.shutdown()

    sizing_host, sizing_view, sizing_grid = allocated_table(
        "| Only |\n| --- |\n| x |"
    )
    page_size = table_scrollers(sizing_view.content_widget())[
        0
    ].get_hadjustment().get_page_size()
    success, rect = sizing_grid.compute_bounds(sizing_view.content_widget())
    assert success
    assert abs(rect.get_width() - page_size) < 1, (
        rect.get_width(),
        page_size,
    )
    sizing_host.destroy()
    sizing_view.shutdown()

    # A link whose only content is an image renders the image, clickable.
    opened = []
    linked_renderer = MarkdownRenderer()
    linked = linked_renderer.render(
        "[![Linked dot](dot.png)](https://example.com)",
        base_dir=Path(tmp),
        on_external_link=opened.append,
    )
    wait_for(lambda: not linked_renderer._local_pending)
    linked_pictures = [
        widget for widget in walk(linked) if isinstance(widget, Gtk.Picture)
    ]
    assert len(linked_pictures) == 1, linked_pictures
    assert linked_pictures[0].get_size_request()[1] == 24
    linked_buttons = [
        widget for widget in walk(linked) if isinstance(widget, Gtk.Button)
    ]
    assert len(linked_buttons) == 1, linked_buttons
    assert linked_buttons[0].get_child() is not None
    linked_buttons[0].emit("clicked")
    assert opened == ["https://example.com"], opened

    # GitHub numbers duplicate heading anchors from -1, not -2.
    slugs = MarkdownRenderer()
    slugs_root = slugs.render("## Foo\n\n## Foo\n\n## Foo")
    for name in ("foo", "foo-1", "foo-2"):
        assert slugs.get_anchor(name) is not None, name
    assert slugs.get_anchor("foo-3") is None
    assert slugs_root.get_first_child() is not None

    # Nested list items are indented relative to their parent item.
    nested = MarkdownRenderer().render("- parent\n  - child\n    - grandchild")
    list_boxes = [
        widget
        for widget in walk(nested)
        if "md-list" in widget.get_css_classes()
    ]
    assert len(list_boxes) == 3, list_boxes

    def indent(box):
        total = box.get_margin_start()
        parent = box.get_parent()
        while parent is not None:
            if "md-list" in parent.get_css_classes():
                total += parent.get_margin_start()
            parent = parent.get_parent()
        return total

    indents = [indent(box) for box in list_boxes]
    assert indents[0] == 0, indents
    assert indents[1] > indents[0], indents
    assert indents[2] > indents[1], indents

    # Details elements become native expanders. Code, escaped, inline and
    # malformed forms remain literal and never create an expander.
    for name, source in DETAILS_POSITIVE.items():
        details_renderer = MarkdownRenderer()
        details_root = details_renderer.render(source)
        expanders = [
            widget
            for widget in walk_with_expanders(details_root)
            if isinstance(widget, Gtk.Expander)
        ]
        assert len(expanders) == (2 if name == "nested" else 1), name
        assert expanders[0].get_expanded() is (name == "open"), name
        summary = expanders[0].get_label_widget()
        assert isinstance(summary, Gtk.Label), name
        assert not summary.get_selectable(), name
        expected_summary = "Outer" if name == "nested" else "More"
        assert expected_summary in summary.get_text(), (
            name,
            summary.get_text(),
        )
        assert "md-summary" in summary.get_css_classes(), name
        assert expanders[0].get_child() is not None, name
        assert "md-details" in expanders[0].get_css_classes(), name
        text = all_text_with_expanders(details_root)
        if name == "formatted-summary":
            assert "More bold and emphasis" in text, text
            assert "one" in text and "two" in text, text
        elif name == "nested":
            assert "Inner body." in text, text
        elif name == "closer-inside-code":
            assert "Still body." in text, text
        elif name == "raw-wrapper-in-body":
            assert "After wrapper." in text, text
        else:
            assert "Hidden body." in text, (name, text)

    for name, source in DETAILS_NEGATIVE.items():
        details_root = MarkdownRenderer().render(source)
        assert not [
            widget
            for widget in walk_with_expanders(details_root)
            if isinstance(widget, Gtk.Expander)
        ], name
        assert "<details" in all_text_with_expanders(details_root), name

    # A user toggle survives the renderer's full-tree live-preview rebuild.
    stateful = MarkdownRenderer()
    source = DETAILS_POSITIVE["closed"]
    first = [
        widget
        for widget in walk(stateful.render(source))
        if isinstance(widget, Gtk.Expander)
    ][0]
    assert not first.get_expanded()
    first.set_expanded(True)
    assert stateful._details_expanded == {"details-0": True}
    second = [
        widget
        for widget in walk(stateful.render(source))
        if isinstance(widget, Gtk.Expander)
    ][0]
    assert second.get_expanded(), "expanded state was not restored"

    # Internal anchors reveal collapsed ancestors before scrolling.
    anchor_renderer = MarkdownRenderer()
    anchor_renderer.render(
        "<details>\n"
        "<summary>More</summary>\n\n"
        "## Hidden heading\n\n"
        "</details>\n"
    )
    anchor = anchor_renderer.get_anchor("hidden-heading")
    assert anchor is not None
    anchor_view = MarkdownView()
    anchor_view._renderer = anchor_renderer
    assert anchor_view._expand_ancestors(anchor)
    assert not anchor_view._expand_ancestors(anchor)
    anchor_view.shutdown()

    # Collapsed body labels are detached from normal traversal, so preview
    # search/heading navigation cannot target them. Expanding reveals them.
    visibility_view = MarkdownView()
    visibility_view.set_markdown(
        "<details>\n"
        "<summary>More</summary>\n\n"
        "## Hidden heading\n\n"
        "</details>\n"
    )
    assert "Hidden heading" not in [
        label.get_text() for label in visibility_view.iter_labels()
    ]
    hidden_anchor = visibility_view.renderer.get_anchor("hidden-heading")
    assert hidden_anchor is not None
    assert visibility_view._expand_ancestors(hidden_anchor)
    assert "Hidden heading" in [
        label.get_text() for label in visibility_view.iter_labels()
    ]
    visibility_view.shutdown()

    # The plain-text markup fallback decodes escaped entities.
    fallback = MarkdownRenderer()._make_label("Tom &amp; Jerry < U")
    assert fallback.get_text() == "Tom & Jerry < U", fallback.get_text()

    # Decoration colors from Pango producers may include an alpha byte that
    # Pango itself cannot parse. Keep the label as markup instead of losing
    # its formatting to the plain-text fallback.
    tinted = MarkdownRenderer()._make_label(
        '<span underline_color="#c01c28ff" underline="error">:</span>'
    )
    assert tinted.get_use_markup(), tinted.get_label()
    assert tinted.get_text() == ":", tinted.get_label()

    # YAML front matter renders as a compact metadata card, not an hr/fake
    # heading, and all key/value text stays escaped.
    front_renderer = MarkdownRenderer()
    front_root = front_renderer.render(
        "---\n"
        "title: Hello <world> & more\n"
        "tags: [a, b]\n"
        "---\n"
        "# Heading\n"
    )
    front_text = all_text(front_root)
    assert "title" in front_text and "tags" in front_text, front_text
    assert "Hello <world> & more" in front_text, front_text
    assert "[a, b]" in front_text, front_text
    assert "Heading" in front_text, front_text
    front_labels = labels(front_root)
    assert [
        label
        for label in front_labels
        if "md-frontmatter-key" in label.get_css_classes()
    ], "metadata keys missing"
    front_markups = "\n".join(
        label.get_label() or "" for label in front_labels
    )
    assert "&lt;world&gt; &amp; more" in front_markups, front_markups
    assert not any(
        "md-h2" in label.get_css_classes() for label in front_labels
    )
    assert not any(
        isinstance(widget, Gtk.Separator)
        for widget in walk(front_root)
    ), "front matter rendered a horizontal rule"
    assert any(
        "md-frontmatter" in widget.get_css_classes()
        for widget in walk(front_root)
        if isinstance(widget, Gtk.Box)
    ), "metadata card missing"

    complex_root = MarkdownRenderer().render(
        "---\n"
        "tags:\n"
        "  - one\n"
        "  - two\n"
        "---\n"
        "# Body\n"
    )
    complex_labels = labels(complex_root)
    complex_meta = [
        label
        for label in complex_labels
        if "md-frontmatter-code" in label.get_css_classes()
    ]
    assert complex_meta, "complex front matter fallback missing"
    assert "tags:\n  - one\n  - two" in complex_meta[0].get_text(), (
        complex_meta[0].get_text()
    )
    assert not any(
        "md-frontmatter-key" in label.get_css_classes()
        for label in complex_labels
    )

    # Unclosed and mid-document blocks do not become metadata.
    no_front = MarkdownRenderer().render(
        "---\nkey: value\n# Heading\n"
    )
    assert not any(
        "md-frontmatter" in widget.get_css_classes()
        for widget in walk(no_front)
    ), "unclosed block became metadata"
    assert any(
        isinstance(widget, Gtk.Separator) for widget in walk(no_front)
    ), "unclosed block should keep its horizontal rule"

    assert "WebKit" not in sys.modules, "renderer must not use WebKit"

    view = MarkdownView()
    view.renderer.render = lambda *_args, **_kwargs: (_ for _ in ()).throw(
        AssertionError("oversized documents must not be parsed")
    )
    view.set_markdown("x" * 2_000_001)
    assert view._stack.get_visible_child_name() == "oversized"
    view.shutdown()

    print("ok: native renderer widgets")
