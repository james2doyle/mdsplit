# Context-menu plugins

MD Split can run explicitly enabled, out-of-process plugins from the source
editor's right-click menu. A plugin is a directory with a `plugin.json` manifest
and one or more scripts. Plugins are trusted native code: they run with the
same OS or Flatpak sandbox permissions as MD Split. They are not sandboxed
extensions.

Plugins are **off until enabled**. Discovery only reads manifests; it never
imports plugin Python or executes a command. There is no document-relative
plugin discovery, no shell command line, no in-process plugin API, and no
runtime pip dependency.

## Install and enable

1. Open **Preferences → Plugins → Open Folder**. This creates and opens the
   per-user plugin directory.
2. Copy a plugin directory there. Each plugin directory must contain
   `plugin.json`.
3. Click **Reload** in Preferences.
4. Enable the plugin. New plugins are disabled by default.
5. Select text, right-click in the source editor, and choose the command.

The default directory is `$XDG_DATA_HOME/md-split/plugins`. In Flatpak,
`$XDG_DATA_HOME` is the app-private `~/.var/app/io.github.james2doyle.MdSplit/data`
location; use **Open Folder** rather than assuming the host
`~/.local/share` path. The Flatpak manifest already grants the session bus,
network, and home access, so plugin D-Bus calls need no new permission. Host
virtualenvs and host-only executables outside the home directory are not
visible inside the sandbox; executables in `~/.local/bin` are found because
MD Split appends that directory to the plugin `PATH` (see below).

See [examples/plugins](../examples/plugins/README.md) for copyable examples.
The `llm-cloudflare` example does the same against the Cloudflare Workers AI
OpenAI-compatible endpoint. Set `CLOUDFLARE_ACCOUNT_ID` and
`CLOUDFLARE_API_TOKEN` (a Cloudflare API token with the
**Account > Workers AI > Read** permission; the legacy `CLOUDFLARE_AIG_TOKEN`
name is also accepted) before starting MD Split. Its default model requires
paid access (Workers Paid or prepaid AI Gateway credits); set
`CLOUDFLARE_MODEL` to use a different model.

The `llm-claude-code` example instead runs the local Claude Code CLI in
print mode (`claude -p`) with the selection on stdin and
`--output-format json`, extracts the `result` field, and opens it the same
way. It locates `claude` via `CLAUDE_BIN`, `PATH`, then the per-user
install locations `~/.local/bin/claude` and `~/.claude/local/claude`, and
requires an existing Claude Code login (or `ANTHROPIC_API_KEY`);
`CLAUDE_MODEL` optionally passes `--model`. All Claude tools are disabled
for the run and `--no-session-persistence` keeps the prompt out of Claude
Code transcripts. Under Flatpak the sandbox `PATH` omits `~/.local/bin`,
but MD Split appends that directory (see [Invocation
context](#invocation-context)) and the example checks it directly, so a
native per-user install works; a host install outside the home directory
is not visible and needs a `CLAUDE_BIN` Flatpak override (see
[examples/plugins](../examples/plugins/README.md)).

The `llm-openai` example writes its response to a private `.md` file under
your per-user cache directory and launches `md_split --new-instance` instead of
modifying the source document. If `XDG_CACHE_HOME` points outside your home
(for example, `/tmp`), it falls back to `~/.cache/md-split/llm`; a separately
launched Flatpak instance may not share `/tmp`. It declares
`"output": "new-instance"`; `md_split` must be on `PATH` (the script also checks
`/app/bin/md_split` in Flatpak).

## Manifest

`plugin.json` is a UTF-8 JSON object, at most 256 KiB:

```json
{
  "api": 1,
  "id": "example.text-tools",
  "name": "Text Tools",
  "version": "1.0",
  "commands": [
    {
      "id": "summarize",
      "title": "Summarize Selection",
      "argv": ["python3", "summarize.py"],
      "input": "selection",
      "output": "insert-after-selection",
      "when": "selection",
      "timeout": 60,
      "env": ["OPENAI_API_KEY"]
    }
  ]
}
```

### Top-level fields

| Field | Required | Meaning |
| --- | --- | --- |
| `api` | yes | Manifest API version. Must be `1`. |
| `id` | yes | Stable plugin ID: lowercase letters, digits, dots, underscores, hyphens; max 64 characters. |
| `name` | yes | Human-readable name shown in Preferences and the menu. |
| `version` | yes | Plugin version string. |
| `commands` | yes | Non-empty array, at most 64 commands. |

### Command fields

| Field | Required | Meaning |
| --- | --- | --- |
| `id` | yes | Command ID, unique within the plugin, using the same character rules as the plugin ID. |
| `title` | yes | Menu label. |
| `argv` | yes | Non-empty array of strings passed directly to `Gio.SubprocessLauncher.spawnv()`. No shell is involved. |
| `input` | yes | `selection` or `document`. `selection` uses the current selection, or an empty range at the cursor when there is no selection. `document` targets the whole document. |
| `output` | yes | `replace-selection` replaces the pinned target range; `insert-after-selection` inserts at its end; `new-instance` means the script opens the result itself and must not call `ApplyResult`. |
| `when` | yes | `selection` enables the menu item only with a non-empty selection; `always` leaves it enabled. |
| `timeout` | no | Seconds before the process is killed. Default `60`, range `1`–`600`. |
| `env` | no | Array of environment variable names to pass through from MD Split. Use this for provider credentials; values are never logged. |

`argv[0]` may be:

- a command name resolved through the launcher's `PATH`, such as `python3`;
- a relative path containing `/`, resolved against the plugin directory and
  required to stay inside it; or
- an absolute executable path, such as a system interpreter.

Relative executable paths must exist and be executable. Other `argv` entries
are passed unchanged. Because the working directory is the plugin directory,
`["python3", "plugin.py"]` runs the script beside the manifest.

Plugin IDs must be unique across the plugin directory. Invalid manifests are
shown in Preferences and are never executed.

## Invocation context

MD Split sets these environment variables for the child process:

| Variable | Meaning |
| --- | --- |
| `MD_SPLIT_BUS_NAME` | `io.github.james2doyle.MdSplit` |
| `MD_SPLIT_OBJECT_PATH` | `/io/github/james2doyle/MdSplit/plugins` |
| `MD_SPLIT_WINDOW_ID` | Per-run window ID |
| `MD_SPLIT_DOCUMENT_ID` | Per-run document ID |
| `MD_SPLIT_REVISION` | Document revision pinned for this invocation |
| `MD_SPLIT_INVOCATION_ID` | One-shot invocation ID |
| `MD_SPLIT_PLUGIN_ID` | Manifest plugin ID |
| `MD_SPLIT_COMMAND_ID` | Manifest command ID |
| `MD_SPLIT_PLUGIN_DIR` | Absolute plugin directory |

The process also receives a minimal environment (`PATH`, locale, display/D-Bus
variables, and runtime library paths) plus names listed in the command's `env`
array. It does not inherit the whole shell environment. If it exists, the
per-user bin directory (`$XDG_BIN_HOME`, default `~/.local/bin`) is appended
to the child's `PATH`: the Flatpak sandbox `PATH` (`/app/bin:/usr/bin`) omits
it, which would otherwise hide per-user installs that are runnable via
`--filesystem=home`. Appending keeps runtime and system entries first, and
`argv[0]` validation uses the same search path.

## Plugin1 D-Bus API

The canonical interface is `src/plugin_dbus.xml`:

- **Bus name:** `io.github.james2doyle.MdSplit`
- **Object path:** `/io/github/james2doyle/MdSplit/plugins`
- **Interface:** `io.github.james2doyle.MdSplit.Plugin1`
- **Version:** `1`
- **Transport:** session bus only

Plugin1 is narrower than Agent1 and never switches a window to preview-only.
It reuses the same revision-checked editing path.

### `OpenEditor(window_id) → a{sv}`

Open or present an editor without changing view mode.

- Empty `window_id` uses the active window, another existing window, or creates
  a fresh window without session restore, demo, or recovery side effects.
- A non-empty `window_id` presents that window.
- Returns `window_id`, `document_id`, `revision`, `view_mode`, `path`, and
  `created`.

Standalone scripts do not need new MD Split command-line flags. They can call
this method, or the existing `org.freedesktop.Application.Activate` /
`org.freedesktop.Application.Open` methods. D-Bus activation starts the
service if needed.

### `BeginInvocation(window_id, input, output) → a{sv}`

Create a standalone invocation for an existing window. `input` is `selection`
or `document`; `output` is `replace-selection`, `insert-after-selection`, or
`new-instance`. Returns the invocation context. `new-instance` is for scripts
that open the result themselves; it does not accept `ApplyResult`.

Scripts launched from the context menu already have an invocation ID and can
skip this call.

### `GetContext(invocation_id) → a{sv}`

Return the pinned invocation snapshot:

- `invocation_id`, `plugin_id`, `command_id`
- `window_id`, `document_id`, `revision`, `document_revision`
- `path`, `directory`
- `input`, `output`
- `target_start`, `target_end`, `target_text`
- `text` (the full pinned document text)
- `has_selection`, `selection_start`, `selection_end`, `selected_text`

Offsets are zero-based character offsets, not byte offsets.

### `ApplyResult(invocation_id, expected_revision, replacement) → a{sv}`

Apply one atomic result for `replace-selection` and `insert-after-selection`
outputs:

- `replace-selection` replaces `[target_start, target_end)`.
- `insert-after-selection` inserts at `target_end`.
- `new-instance` returns `InvalidArgs`; the script opens the result itself.
- `expected_revision` must equal both the invocation revision and the current
  document revision.
- Success consumes the invocation. A second call returns `UnknownInvocation`.
- The edit is one undo step.

Returns `changed`, `kind`, `window_id`, `document_id`, `revision`,
`before_revision`, `dirty`, `invocation_id`, `plugin_id`, `command_id`,
`output`, and `applied`.

### Errors

- `org.freedesktop.DBus.Error.InvalidArgs`
- `org.freedesktop.DBus.Error.UnknownObject` (unknown window)
- `org.freedesktop.DBus.Error.Failed`
- `io.github.james2doyle.MdSplit.Plugin1.Error.Conflict`
- `io.github.james2doyle.MdSplit.Plugin1.Error.ReadOnly`
- `io.github.james2doyle.MdSplit.Plugin1.Error.UnknownInvocation`

`Conflict` means the document changed or the invocation's document is no
longer open. Do not retry by overwriting the whole document. Re-read the
document and ask the user to rerun the command if appropriate.

Agent1 read-only mode (`MD_SPLIT_AGENT_READ_ONLY=1`) also rejects
`ApplyResult` with `ReadOnly`.

## Limits and lifecycle

| Limit | Value |
| --- | --- |
| Manifest size | 256 KiB |
| Commands per plugin | 64 |
| `argv` entries | 32 |
| Passed-through environment names | 32 |
| Default / maximum timeout | 60 / 600 seconds |
| stdout / stderr capture | 1 MiB each |
| `ApplyResult` replacement | 4,000,000 characters |

The runner kills the process on timeout, cancellation, or excessive output.
Closing the window or quitting MD Split cancels its running plugins. An edit
that a plugin already committed is not rolled back if the process later fails
or is cancelled; this is why the API permits one result per invocation.

## Security and privacy

- Install only plugins you trust. A plugin can read and write anything the app
  can access, including the shared home directory and network in Flatpak.
- Plugins are never loaded from the document's directory.
- Menu construction and Preferences only read manifests; they do not execute
  plugin code.
- The app does not log prompts, document text, script output, or environment
  values. Plugin stderr is shown only when a command fails.
- The LLM example's response files are created with mode `0600` under the
  per-user cache directory (or `~/.cache/md-split/llm` when
  `XDG_CACHE_HOME` is outside home). They are not deleted automatically, so
  the new instance can offer Save As; remove them when no longer needed.
- LLM plugins should keep provider credentials in their own environment or
  configuration. Use the manifest `env` allowlist for variables the script
  needs. Do not put API keys in `plugin.json`.
- D-Bus is not an authorization boundary. A malicious plugin can call Agent1
  directly; the narrow Plugin1 interface is for supported plugin behavior, not
  containment.
- `flatpak-spawn --host` is not used and no broad host D-Bus permission is
  added.

## Troubleshooting

- **Plugin does not appear:** check **Preferences → Plugins** for validation
  errors, confirm the plugin is enabled, and click **Reload**.
- **Command is disabled:** `when: selection` requires a non-empty selection.
- **`executable not found`:** `argv[0]` must be on `PATH` (including the
  appended `~/.local/bin`, see above) or be an executable path inside the
  plugin directory.
- **`Conflict`:** the document changed while the script ran. Rerun the command.
- **`UnknownInvocation`:** the invocation was already consumed, cancelled, or
  its window closed.
- **Flatpak cannot find a host tool:** plugins run inside the sandbox. Tools
  installed under the home directory in `~/.local/bin` are found; other host
  locations (for example `/usr/local/bin`) are not on the sandbox `PATH`. Use
  a script that only needs the runtime's `python3` and standard library, put
  the tool under the home directory, or pass its absolute path (for example
  via a `flatpak override --env=...`).
- **No LLM request:** confirm the provider variables were set before MD Split
  started; the manifest only passes names listed in `env`.
- **LLM response did not open:** the example launches `md_split --new-instance`;
  confirm `md_split` is on `PATH` or edit the script to use its absolute path.