# Security model

MD Split treats Markdown files, remote images, links, and export destinations as
untrusted input. The app is a native GTK application: it does not embed a
browser, execute JavaScript, or run shell commands from document content.

## Document parsing

- Raw HTML is disabled in the parser (`html: False`).
- The only promoted inline HTML is a balanced, correctly nested `<u>`/`</u>`
  pair. Code spans, unbalanced tags and pairs that cross emphasis or link
  boundaries remain literal text.
- Block-level `<details>` and `<details open>` with an optional leading
  `<summary>` are the only block-level exception. The parser emits dedicated
  tokens; it never passes raw HTML through. Other attributes, malformed or
  unclosed markup, raw-HTML wrappers, and details inside fenced, indented, or
  inline code remain literal.
- All text placed into `Gtk.Label` Pango markup is escaped with
  `GLib.markup_escape_text`. Pango markup is not HTML.
- Markdown parsing uses the vendored markdown-it-py + GFM parser. No runtime
  parser package is downloaded or imported from the network.

## Links

Link handling rejects the `javascript`, `vbscript`, and `data` schemes. The
preview opens `http`, `https`, and `mailto` links through `Gtk.UriLauncher`.
Relative links resolve against the document's directory or `Gio.File` parent.
Internal `#anchors` stay inside the preview.

Relative and absolute local paths in links, preview images and export images
are confined to the document's directory. `..` segments, percent-encoded
segments (`%2E%2E`) and symlinks are resolved first, and a target outside that
directory is rejected (rendered as a plain link or image placeholder instead of
being opened, loaded or embedded).

HTML and PDF export reject the same unsafe schemes (`javascript`, `vbscript`,
and `data`). Export does not fetch remote images; remote image URLs are
preserved in standalone HTML, and only local images are embedded.

## Remote images

Remote images are disabled by default. The **Load Remote Images** menu item and
preferences switch enable them for the current document. When enabled:

- only `http` and `https` URLs are accepted;
- redirects are checked again and must remain HTTP(S);
- every HTTP(S) host is allowed, including loopback, private and link-local
  addresses such as `127.0.0.1`, `10.0.0.0/8` or the metadata endpoint
  `169.254.169.254`; there is no local-network block list, so only enable
  remote images for documents you trust;
- 10 MiB per image and 20 megapixels;
- at most 32 remote images per render;
- a 15 second request timeout;
- images are cached with a bounded count and pixel budget;
- decoding happens off the UI thread, with cancellation on rerender or window
  shutdown.

There is no telemetry, analytics, or background network access. If remote
images are disabled, nothing in the preview is fetched.

## File input

`src/fileio.py` bounds document reads at 64 MiB and reads in 64 KiB chunks.
Files are decoded as UTF-8; invalid input produces an error dialog instead of a
partial document. Joining and decoding the chunks runs on a worker thread and
delivers the result back on the main loop. Loads query the ETag so stale async
callbacks can be discarded.

Saving uses `Gio.File.replace_contents_async()` for atomic replacement. The
window serializes saves and invalidates pending callbacks when the document
changes, so a late write cannot be applied to the wrong file.

## Resource limits

| Limit | Value |
| --- | --- |
| Document read | 64 MiB |
| Preview | 250,000 characters or 10,000 lines |
| Word count | paused above 2,000,000 characters |
| Local images per render | 64 |
| Remote images per render | 32 |
| Remote image size | 10 MiB / 20 megapixels |
| Remote image timeout | 15 seconds |
| HTML export image embedding | 8 MiB per image, 32 MiB total |
| PDF image pixels | 20 megapixels |

The preview shows a paused state rather than attempting to render an
oversized document. Large-document word counting is also paused.

## Local state

- Recovery drafts and timestamped backups live under
  `$XDG_STATE_HOME/md-split` with mode `0600`. Drafts contain unsaved document
  text and are removed after a successful save or explicit discard.
- Session and recent-file settings store paths only. They contain no document
  text and are not sent anywhere.
- File monitoring uses `Gio.FileMonitor` locally. External changes prompt the
  user; the app never reloads over unsaved text without confirmation.
- Spell checking uses the system libspelling and dictionary provider. Personal
  dictionary entries are managed by that provider.
- The LLM example writes new-instance responses under the per-user cache
  directory with mode `0600`, falling back to `~/.cache/md-split/llm` when
  `XDG_CACHE_HOME` is outside home (for example, `/tmp`). They are not deleted
  automatically; the new instance keeps them available for Save As.

## Flatpak sandbox

The Flatpak manifest shares the user's home directory (`--filesystem=home`) so
command-line file arguments, recent and session paths, and dictionaries under
`~/.local/share/hunspell` work directly. It does not share the rest of the host
filesystem; files outside home are opened through the document portal.

Sandbox access does not loosen the document rules above. Markdown links,
preview images and export images are still resolved against the open document
and cannot escape its directory, even when the Flatpak can read more of the
home directory.

## Export

HTML export produces a standalone document with embedded CSS. Local images are
embedded as bounded data URIs; remote URLs are left as URLs. PDF export uses
Cairo/Pango and writes to a temporary file created in the target directory with
`tempfile.mkstemp`, so the temporary name is unpredictable and cannot be
pre-planted. The finished file is moved over the target with `os.replace`; a
failed PDF write removes the temporary file. Rendering runs on a worker thread
and the result is delivered back on the main loop, so a large export does not
block the window. Export targets get the expected `.html`/`.pdf` extension
appended, and replacing an existing file, including the open source document,
requires an explicit confirmation.

PDF export requires the optional Cairo binding. The app still starts without
it; the export action reports an error instead of failing application startup.

## D-Bus agent control

Agent control (see [docs/dbus.md](dbus.md)) is native D-Bus on the **session
bus only**; no network D-Bus, no shell, no arbitrary D-Bus forwarding, no
secrets, no screenshots, no hidden dialogs, no GUI automation / synthetic
input, no external link auto-open, no agent quit, no remote images by default.
No runtime pip; no WebKit/wasm. Flatpak service mode uses `--socket=session-bus`
for session D-Bus; that sandbox permission does not add app-level arbitrary
D-Bus.

- **Read-only mode** `MD_SPLIT_AGENT_READ_ONLY=1`: every `Agent1` mutation
  method is rejected with `io.github.james2doyle.MdSplit.Agent1.Error.ReadOnly`
  before any change; no side effects (no revision/text/ETag/file/view change;
  no files created); read-only methods unaffected; `ReadOnly` reflects state.
- **Per-run user permission:** read-only mode is opt-in per process; nothing
  persisted; mutations require explicit `window_id` + `expected_revision`
  (+`expected_etag` for `Save`); `Conflict` instead of silent reload/overwrite.
- **Path policy:** local `file://` only; explicit `overwrite`; atomic replace;
  parent dirs created; `PathDenied`; document-relative confinement reused;
  no path escape.
- **Main loop:** no GTK off-thread; main-loop dispatch; saves serialized;
  `format-on-save`; `Gio.IOErrorEnum.WRONG_ETAG` → `Conflict`;
  `Gio.FileMonitor` + `filechanges` preserved; optional pycairo lazily for PDF.
- Existing `org.gtk.Actions` is reused unchanged; Agent1 read-only does not
  re-implement or sandbox ordinary GTK actions.

## Context-menu plugins

Plugins are explicitly installed, trusted native code, not sandboxed
extensions. They are disabled until the user enables their manifest ID. The
security boundary is the user's install/enable action, not the document.

- Discovery reads `plugin.json` under `$XDG_DATA_HOME/md-split/plugins` only.
  It never loads plugins relative to a document, imports plugin Python, or
  executes a command while scanning or building menus.
- Manifests are validated: API version, IDs, duplicate IDs, command count,
  `argv`, environment names, timeout, and executable paths. Symlinked plugin
  directories and manifests are rejected. Relative executables must stay
  inside the plugin directory and be executable.
- The runner uses `Gio.SubprocessLauncher.spawnv()` with an argument vector,
  never `sh -c`. It sets the plugin directory as cwd, passes a minimal
  environment plus manifest-declared names, caps stdout/stderr at 1 MiB each,
  and kills on timeout, cancellation, or excess output.
- Plugin1 D-Bus (`src/plugin_dbus.xml`) is narrower than Agent1. It does not
  switch the view to preview-only. Each invocation pins `document_id`,
  revision, input/output mode, and target range. For edit outputs, `ApplyResult` requires the
  expected revision, consumes the invocation, and applies one undoable edit.
  `new-instance` outputs are opened by the script and reject `ApplyResult`.
  Stale calls return `Conflict` rather than overwriting newer text.
- Agent1 read-only mode also rejects plugin results. Closing a window or
  quitting cancels its running plugins. An edit already committed by a plugin
  is not rolled back if the process later fails.
- Plugins inherit the app's OS/sandbox privileges. In Flatpak that includes
  the shared home directory, network, and session bus. `flatpak-spawn --host`
  is not used, and no broad host D-Bus permission is added. D-Bus is not an
  authorization boundary against a malicious plugin.
- The app does not log prompts, document text, script output, or environment
  values. Provider credentials belong to the plugin; the manifest `env`
  allowlist passes selected variables without storing them in GSettings.

See [plugins.md](plugins.md) for the manifest, API, limits, and examples.

## Reporting

Please do not publish exploit details in a public issue. Contact the
maintainer through the repository profile with a reproduction and affected
version. There is no bug bounty program.
