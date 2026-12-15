# D-Bus agent control

MD Split is a **native GTK 4 + libadwaita** application. It has no WebKit, no
embedded browser, no web runtime and no compiled WASM assets. Agent control is
over the **session D-Bus** only; there is no network D-Bus transport, no shell,
no arbitrary D-Bus forwarding, no secrets, no hidden dialogs and no GUI
automation. There are no runtime pip dependencies (PyGObject + system GI;
Markdown is vendored under `src/vendor`).

Print the live, generated API any time with `md_split --dbus-help`
(cross-references `md_split --help`). **Single source of truth:**
[`src/agent_dbus.xml`](../src/agent_dbus.xml); `md_split --dbus-help` renders
from that packaged XML and embeds it. No duplicated drift. The keys of every
payload live in the `org.freedesktop.DBus.Description` annotation of its method
or signal in that XML, so `--dbus-help` and plain introspection both show them.

## Application

- **Application id / bus name:** `io.github.james2doyle.MdSplit`
- **Application object path:** `/io/github/james2doyle/MdSplit`
- **Agent1 object path:** `/io/github/james2doyle/MdSplit/agent`
- **Custom interface:** `io.github.james2doyle.MdSplit.Agent1`, version `1`
  (`Version` property = `1`)
- **Registered before bus acquisition:** `MdSplitApplication.do_dbus_register`
  registers the custom object then `Gio.Application` acquires the name;
  `do_dbus_unregister` unregisters. See [`src/main.py`](../src/main.py).
- **Service mode:** `md_split --gapplication-service`;
  `data/io.github.james2doyle.MdSplit.service.in` installs a session D-Bus
  service; desktop `DBusActivatable=true`. Flatpak service mode needs the
  packaged `--socket=session-bus` permission.

### Reused GTK/GApplication interfaces (application object path)

- `org.gtk.Actions`: `List`, `Describe`, `DescribeAll`, `Activate`, `SetState`;
  `Changed`. `Activate` / `SetState` are mutations; read-only agent mode does
  not sandbox separately-invoked GTK actions (see [security](security.md)).
- `org.gtk.Application`: `Activate`, `Open`, `CommandLine`; property `Busy`.
- `org.freedesktop.Application`: `Activate`, `Open`, `ActivateAction`.
- `org.freedesktop.DBus.Properties`, `org.freedesktop.DBus.Introspectable`,
  `org.freedesktop.DBus.Peer`.

`org.gtk.Actions.Activate` and `org.freedesktop.Application.Open` are the
existing GApplication mechanisms; the `Agent1` custom object does not re-expose
them. No agent method quits the app; no hidden dialogs.

## Plugin1 context-menu API

Context-menu plugins use a separate, narrower interface:

- **Interface:** `io.github.james2doyle.MdSplit.Plugin1`, version `1`
- **Object path:** `/io/github/james2doyle/MdSplit/plugins`
- **Canonical XML:** `src/plugin_dbus.xml`
- **Methods:** `OpenEditor`, `BeginInvocation`, `GetContext`, `ApplyResult`

`OpenEditor` creates or presents an editor without session-restore side
effects and without changing view mode. `BeginInvocation` creates a standalone
invocation; `GetContext` returns its pinned document/selection snapshot;
`ApplyResult` applies one atomic result with `expected_revision` and consumes
the invocation for `replace-selection` and `insert-after-selection` outputs.
`new-instance` outputs are opened by the script itself and reject
`ApplyResult`. Plugin calls reuse Agent1's snapshot/edit internals with
`auto_preview=False`, so they do **not** trigger Agent1's preview-only switch.
Stale revisions return `Plugin1.Error.Conflict`; Agent1 read-only mode also
rejects `ApplyResult` with `Plugin1.Error.ReadOnly`.

No new CLI flags or Flatpak permissions are needed. Standalone callers can use
`OpenEditor` or the existing `org.freedesktop.Application.Activate`/`Open`
methods. See [plugins.md](plugins.md) for the manifest, invocation fields,
limits, security model, and examples.

## GVariant types

Explicit typed `GVariant`, no `maybe`. Common: `s` string, `u` uint32, `b`
bool, `a{sv}` string→variant dict, `aa{sv}` array of dicts, `(…)` tuple.
Full per-argument types are in `src/agent_dbus.xml`.

## Agent1 methods

Read-only (work in read-only mode): `GetStatus`, `ListWindows`, `GetDocument`,
`GetSelection`, `GetRendered`, `FormatPreview`.

Mutation (rejected with `ReadOnly` in read-only mode; require `window_id`, no
focus dependency, no hidden dialogs, dispatched on the GTK main loop):
`ReplaceRange`, `SetText`, `ApplyEdit`, `Undo`, `Redo`, `FormatApply`, `Save`,
`SaveAs`, `ExportHtml`, `ExportPdf`, `SetViewMode`.

See `md_split --dbus-help` / `src/agent_dbus.xml` for exact signatures. Every
mutation returns completion; **no false "done"**; async save/export completes
before returning; `format-on-save` honored for `Save`/`SaveAs`; saves
serialized; atomic replacement; `Gio.FileMonitor` + `filechanges` preserved.

`window_id` values are per run and per window. Re-read them from `ListWindows`
after a restart, a new window, or an `UnknownObject`; a stale id is never
guessed. `Save` and `SaveAs` run the normal save path, so `format-on-save`
reformats the buffer without prompting and `backup-files` writes a recovery
backup of the previous text. A save that a document change drops is answered
with `Conflict` instead of leaving the call waiting.

The first window-scoped `Agent1` call switches that window to **preview-only**,
because the source pane is not relevant to an agent. It happens once per window,
does not change the `view-mode` setting, and an explicit `SetViewMode` is never
overridden. Read-only mode never changes the view.

Enumerated arguments; anything else is `InvalidArgs`:

- `GetRendered` `format`: `html`, `markdown`, `tokens`. An empty string is
  accepted and behaves like `html`. Collapsible sections use real
  `<details>`/`<summary>` elements in `html`; `tokens` exposes the dedicated
  `details_open`, `summary_open`, `summary_close`, and `details_close` token
  types alongside ordinary body tokens.
- `FormatPreview` / `FormatApply` `scope`: `document`, `selection`. With no
  selection, `selection` falls back to the whole document.
- `SetViewMode` `mode`: `both`, `source`, `preview`.

`FormatPreview` returns `changed`, `changed_lines`, `diff`, `start`, `end` and
`requires_confirmation`. `requires_confirmation` is advisory: `FormatApply`
applies the formatted text without prompting, so gate large rewrites yourself.
`GetRendered` also returns `native_widget_tree` (always `true`: the preview is a
native GTK widget tree) and `screenshot` (always `false`).

### Mutation results

Every mutation returns `a{sv}` with `changed`, `kind`, `revision`,
`before_revision`, `dirty` and the current selection fields. `match_count` is
non-zero for `replace_all`, `changed_lines` for `FormatApply`, and `view_mode`
is added by `SetViewMode`. Pass the returned `revision` back as
`expected_revision`. `SetViewMode` applies to that window only; it does not
rewrite the `view-mode` setting.

Signals per method:

- `ReplaceRange`, `SetText`, `ApplyEdit`, `Undo`, `Redo`, `FormatApply`:
  `DocumentChanged`, then `OperationFinished`.
- `Save`, `SaveAs`: `SaveFinished`, then `OperationFinished`, after the write
  completes.
- `ExportHtml`, `ExportPdf`, `SetViewMode`: `OperationFinished`.

`SaveAs`/`ExportHtml`/`ExportPdf`: **local `file://` output only**; explicit
`overwrite`; atomic replace; parent directories created; `PathDenied`; no
silent overwrite; reuse `fileio`, `exporting.render_html`, `exporting.write_pdf`
(optional pycairo lazily; `GLib.idle_add`; no GTK off-thread).

`PathDenied` also covers `Save` on a document with no file (use `SaveAs`), a
non-local `output_uri`, and an existing target with `overwrite` false. The
required extension is appended unless the path already ends with it (`.md`,
`.html`, `.pdf`). `Save`/`SaveAs` results add `saved`, `etag`, `saved_text`,
`before_revision`, `format_on_save`, `formatted_on_save` and `file_exists`;
exports add `exported`, `format`, `output_uri`, `output_path` and
`render_revision`.

`SaveAs` re-points the open document at the new file: `GetDocument`'s `path`,
the file monitor, the session and recent files all follow it. `ExportHtml` and
`ExportPdf` leave the document alone.

`output_uri` must be a path the app can actually reach. In Flatpak only the
shared filesystems are visible, so an export to a sandbox-private directory
reports success while the file stays inside the sandbox; `output_path` is the
path as the app sees it.

## Signals

On `…/agent`, payload `a{sv}`; the keys of each payload are in the
`src/agent_dbus.xml` annotations:
`DocumentChanged`, `RenderFinished`, `SaveFinished`, `ExternalChange`,
`OperationFinished`. Nothing is hidden. Emitted: `DocumentChanged`
(editing/format mutations), `SaveFinished` + `OperationFinished` (save),
`OperationFinished` (export), `RenderFinished` (preview render result:
`render_status`, `revision`, `render_revision`, `window_id`, `document_id`),
`ExternalChange` (`Gio.FileMonitor` external change after `filechanges`,
not for agent self-saves; `kind`/`action`/`etag`/`dirty`/file).

## Structured errors

`org.freedesktop.DBus.Error.*` (`InvalidArgs`, `UnknownObject`, `UnknownMethod`,
`NotSupported`, `AccessDenied`, `Failed`, `Timeout`) plus
`io.github.james2doyle.MdSplit.Agent1.Error.{Conflict,ReadOnly,PathDenied}`.
No silent no-op.

An undeclared method name is rejected by GDBus itself with
`org.freedesktop.DBus.Error.UnknownMethod`. A read-only method that fails
reports `org.freedesktop.DBus.Error.Failed`, never a capability error. A save
dropped by a document change reports `Conflict`. In read-only mode `ReadOnly`
wins over every other check, including an unknown `window_id`.

## Revision / ETag / conflict

`expected_revision` (`u`) is required by the revision-checked mutations
`ReplaceRange`, `SetText`, `ApplyEdit`, `FormatApply`, `Save` and `SaveAs`;
`Conflict` on mismatch (no silent reload/overwrite). `Undo`, `Redo`,
`SetViewMode`, `ExportHtml` and `ExportPdf` take no `expected_revision`, so read
`GetDocument` first if you need to gate them yourself. `Save` `expected_etag`
(`s`, empty = no caller check) against current document ETag; `Conflict` on
mismatch. `Gio.IOErrorEnum.WRONG_ETAG` (file changed on disk) maps to `Conflict`.
`Undo`/`Redo` advance revision.
Read `GetDocument` first; re-read after `Conflict`. Editing reuses
`MdSplitWindow._apply_text_edit`, `_apply_format`, `editing.TextEdit`,
`formatting.format_markdown`, `summarize_changes`.

## Read-only mode + safety

`MD_SPLIT_AGENT_READ_ONLY=1` (per-run; `1/true/yes/on`) rejects **every**
mutation with `…Agent1.Error.ReadOnly` **before any change**; no side effects
(no revision/text/ETag/file/view change; no files created; the preview-only
switch is skipped); read-only methods
unaffected; `ReadOnly` property reflects state. No shell; no arbitrary D-Bus;
no secrets; no remote images by default; no quit; no hidden dialogs; explicit
overwrite; no external link auto-open; path denial (`PathDenied`, document-root
containment); per-run user permission; no GUI automation. See
[security.md](security.md).

## Flatpak / session bus

Session D-Bus name + D-Bus service + `DBusActivatable`; custom object registered
before bus acquisition; `md_split --gapplication-service`; `flatpak run
io.github.james2doyle.MdSplit --dbus-help`. The packaged Flatpak manifest
includes `--socket=session-bus` so `Gio.Application` can connect and register
`io.github.james2doyle.MdSplit` inside the sandbox; `--own-name` alone is not
enough. No extra filesystem; document portal preserved; no new runtime pip; no
network D-Bus; no WebKit/wasm. No arbitrary D-Bus forwarding is added; only
session D-Bus access. See [flathub.md](flathub.md).

If `flatpak run` fails before the app starts with `bwrap: Can't find source path
.../doc/by-app/...`, the host document portal's FUSE mount is missing; it is not
a D-Bus permission problem. See [troubleshooting.md](troubleshooting.md).

Service mode under Flatpak:

```sh
md_split --gapplication-service
# `md_split` wrapper keeps service mode attached and passes args unchanged
```

If `md_split` is not installed, call `flatpak run` directly. The `md_split`
wrapper passes app args such as `--gapplication-service` unchanged but does not
inject Flatpak sandbox options; the permission above is packaged. Normal file
launches detach; service mode, `--help`, `--dbus-help` and argument errors stay
in the foreground. Fallback:

```sh
flatpak run --socket=session-bus io.github.james2doyle.MdSplit --gapplication-service
```

## Examples

```sh
# existing GTK actions + app
gdbus call --session -d io.github.james2doyle.MdSplit -o /io/github/james2doyle/MdSplit -m org.gtk.Actions.DescribeAll
gdbus call --session -d io.github.james2doyle.MdSplit -o /io/github/james2doyle/MdSplit -m org.freedesktop.Application.Open "['file:///tmp/note.md']" "{}"
gdbus call --session -d io.github.james2doyle.MdSplit -o /io/github/james2doyle/MdSplit -m org.gtk.Actions.Activate "save" "[]" "{}"

# Agent1
gdbus call --session -d io.github.james2doyle.MdSplit -o /io/github/james2doyle/MdSplit/agent -m io.github.james2doyle.MdSplit.Agent1.GetStatus
gdbus call --session -d io.github.james2doyle.MdSplit -o /io/github/james2doyle/MdSplit/agent -m io.github.james2doyle.MdSplit.Agent1.ListWindows
gdbus call --session -d io.github.james2doyle.MdSplit -o /io/github/james2doyle/MdSplit/agent -m io.github.james2doyle.MdSplit.Agent1.GetDocument "window-id"
gdbus call --session -d io.github.james2doyle.MdSplit -o /io/github/james2doyle/MdSplit/agent -m io.github.james2doyle.MdSplit.Agent1.GetSelection "window-id"
gdbus call --session -d io.github.james2doyle.MdSplit -o /io/github/james2doyle/MdSplit/agent -m io.github.james2doyle.MdSplit.Agent1.GetRendered "window-id" "html"
gdbus call --session -d io.github.james2doyle.MdSplit -o /io/github/james2doyle/MdSplit/agent -m org.freedesktop.DBus.Properties.Get io.github.james2doyle.MdSplit.Agent1 ReadOnly
gdbus call --session -d io.github.james2doyle.MdSplit -o /io/github/james2doyle/MdSplit/agent -m io.github.james2doyle.MdSplit.Agent1.ReplaceRange "window-id" 0 5 "hello" 1
gdbus call --session -d io.github.james2doyle.MdSplit -o /io/github/james2doyle/MdSplit/agent -m io.github.james2doyle.MdSplit.Agent1.FormatPreview "window-id" "document"
gdbus call --session -d io.github.james2doyle.MdSplit -o /io/github/james2doyle/MdSplit/agent -m io.github.james2doyle.MdSplit.Agent1.FormatApply "window-id" "document" 1
gdbus call --session -d io.github.james2doyle.MdSplit -o /io/github/james2doyle/MdSplit/agent -m io.github.james2doyle.MdSplit.Agent1.Save "window-id" 1 ""
gdbus call --session -d io.github.james2doyle.MdSplit -o /io/github/james2doyle/MdSplit/agent -m io.github.james2doyle.MdSplit.Agent1.SaveAs "window-id" "file:///tmp/note.md" false 1
gdbus call --session -d io.github.james2doyle.MdSplit -o /io/github/james2doyle/MdSplit/agent -m io.github.james2doyle.MdSplit.Agent1.ExportPdf "window-id" "file:///tmp/note.pdf" false
gdbus monitor --session -d io.github.james2doyle.MdSplit -o /io/github/james2doyle/MdSplit/agent

# read-only agent
MD_SPLIT_AGENT_READ_ONLY=1 md_split --gapplication-service
```

Replace `window-id` / `1` with values from `ListWindows` / `GetDocument`.
