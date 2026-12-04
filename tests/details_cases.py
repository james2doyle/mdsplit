"""Shared positive and negative fixtures for collapsible details support."""

DETAILS_POSITIVE = {
    "closed": (
        "<details>\n"
        "<summary>More</summary>\n\n"
        "Hidden **body**.\n\n"
        "</details>\n"
    ),
    "open": (
        "<details open>\n"
        "<summary>More</summary>\n\n"
        "Hidden **body**.\n\n"
        "</details>\n"
    ),
    "blank-before-summary": (
        "<details>\n\n"
        "<summary>More</summary>\n\n"
        "Hidden **body**.\n\n"
        "</details>\n"
    ),
    "formatted-summary": (
        "<details>\n"
        "<summary>More **bold** and *emphasis*</summary>\n\n"
        "- one\n"
        "- two\n\n"
        "</details>\n"
    ),
    "nested": (
        "<details>\n"
        "<summary>Outer</summary>\n\n"
        "Outer body.\n\n"
        "<details>\n"
        "<summary>Inner</summary>\n\n"
        "Inner body.\n\n"
        "</details>\n\n"
        "After inner.\n\n"
        "</details>\n"
    ),
    "closer-inside-code": (
        "<details>\n"
        "<summary>More</summary>\n\n"
        "```html\n"
        "</details>\n"
        "```\n\n"
        "Still body.\n\n"
        "</details>\n"
    ),
    "list-item": (
        "- item\n\n"
        "  <details>\n"
        "  <summary>More</summary>\n\n"
        "  Hidden **body**.\n\n"
        "  </details>\n\n"
        "- next\n"
    ),
    "blockquote": (
        "> <details>\n"
        "> <summary>More</summary>\n"
        ">\n"
        "> Hidden **body**.\n"
        ">\n"
        "> </details>\n"
    ),
    "raw-wrapper-in-body": (
        "<details>\n"
        "<summary>More</summary>\n\n"
        "<div>\n"
        "<details>\n"
        "<summary>Literal</summary>\n\n"
        "Hidden\n\n"
        "</details>\n"
        "</div>\n\n"
        "After wrapper.\n\n"
        "</details>\n"
    ),
}

DETAILS_NEGATIVE = {
    "fenced-code": (
        "```html\n"
        "<details>\n"
        "<summary>More</summary>\n\n"
        "Hidden\n\n"
        "</details>\n"
        "```\n"
    ),
    "indented-code": (
        "    <details>\n"
        "    <summary>More</summary>\n\n"
        "    Hidden\n\n"
        "    </details>\n"
    ),
    "inline-code": "`<details><summary>More</summary>Hidden</details>`\n",
    "inline-code-tag": (
        "<code><details><summary>More</summary>Hidden</details></code>\n"
    ),
    "code-wrapper": (
        "<code>\n"
        "<details>\n"
        "<summary>More</summary>\n\n"
        "Hidden\n\n"
        "</details>\n"
        "</code>\n"
    ),
    "raw-html-wrapper": (
        "<div>\n"
        "<details>\n"
        "<summary>More</summary>\n\n"
        "Hidden\n\n"
        "</details>\n"
        "</div>\n"
    ),
    "blank-raw-html-wrapper": (
        "<div>\n\n"
        "<details>\n"
        "<summary>More</summary>\n\n"
        "Hidden\n\n"
        "</details>\n"
        "</div>\n"
    ),
    "blank-code-wrapper": (
        "<code>\n\n"
        "<details>\n"
        "<summary>More</summary>\n\n"
        "Hidden\n\n"
        "</details>\n"
        "</code>\n"
    ),
    "escaped": (
        "\\<details>\n"
        "<summary>More</summary>\n\n"
        "Hidden\n\n"
        "\\</details>\n"
    ),
    "entities": (
        "&lt;details&gt;\n"
        "&lt;summary&gt;More&lt;/summary&gt;\n\n"
        "Hidden\n\n"
        "&lt;/details&gt;\n"
    ),
    "inline-prose": (
        "Before <details><summary>More</summary>Hidden</details> after.\n"
    ),
    "unsupported-attributes": (
        '<details open="open" onclick="alert(1)">\n'
        "<summary>More</summary>\n\n"
        "Hidden\n\n"
        "</details>\n"
    ),
    "unclosed": (
        "<details>\n"
        "<summary>More</summary>\n\n"
        "Hidden\n"
    ),
    "crossed": (
        "<details>\n"
        "<summary>More</details>\n"
        "</summary>\n"
    ),
    "hostile-html": (
        "<script>alert('no')</script>\n"
        '<img src=x onerror="alert(1)">\n'
        '<details onclick="alert(1)">\n'
        "<summary>More</summary>\n\n"
        "Hidden\n\n"
        "</details>\n"
    ),
}

DETAILS_LINK_DOCUMENT = (
    "<details>\n"
    "<summary>More</summary>\n\n"
    "Read [the guide](guide.md).\n\n"
    "</details>\n"
)