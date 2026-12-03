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
from that packaged XML and embeds it. No duplicated drift.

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

`SaveAs`/`ExportHtml`/`ExportPdf`: **local `file://` output only**; explicit
`overwrite`; atomic replace; parent directories created; `PathDenied`; no
silent overwrite; reuse `fileio`, `exporting.render_html`, `exporting.write_pdf`
(optional pycairo lazily; `GLib.idle_add`; no GTK off-thread).

## Signals

On `…/agent`, payload `a{sv}` documented in `src/agent_dbus.xml`:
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
`io.github.james2doyle.MdSplit.Agent1.Error.{NotImplemented,Conflict,ReadOnly,PathDenied,Dirty}`.
No silent no-op.

## Revision / ETag / conflict

`expected_revision` (`u`) required for mutation; `Conflict` on mismatch (no
silent reload/overwrite). `Save` `expected_etag` (`s`, empty = no caller check)
against current document ETag; `Conflict` on mismatch. `Gio.IOErrorEnum.WRONG_ETAG`
(file changed on disk) maps to `Conflict`. `Undo`/`Redo` advance revision.
Read `GetDocument` first; re-read after `Conflict`. Editing reuses
`MdSplitWindow._apply_text_edit`, `_apply_format`, `editing.TextEdit`,
`formatting.format_markdown`, `summarize_changes`.

## Read-only mode + safety

`MD_SPLIT_AGENT_READ_ONLY=1` (per-run; `1/true/yes/on`) rejects **every**
mutation with `…Agent1.Error.ReadOnly` **before any change**; no side effects
(no revision/text/ETag/file/view change; no files created); read-only methods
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
# equivalent `md_split` wrapper: exec flatpak run io.github.james2doyle.MdSplit "$@"
```

If `md_split` is not installed, call `flatpak run` directly. The `md_split`
wrapper passes app args such as `--gapplication-service` unchanged but does not
inject Flatpak sandbox options; the permission above is packaged. Fallback:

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
