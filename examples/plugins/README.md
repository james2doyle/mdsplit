# Example context-menu plugins

These are standalone, stdlib-only examples for MD Split's plugin API. Each
plugin directory contains a `plugin.json` manifest and a Python script. They
use the session-bus `io.github.james2doyle.MdSplit.Plugin1` interface; they do
not import MD Split's Python modules.

## Install

1. Open **Preferences → Plugins → Open Folder** in MD Split.
2. Copy one of these directories into that folder.
3. Click **Reload** and enable the plugin.
4. Select text, right-click in the source editor, and choose the command.

The examples use `python3` from `PATH`. In a Flatpak, that is the runtime's
Python; host virtualenvs and host-only tools are not visible unless you arrange
that yourself. One exception: MD Split appends the per-user bin directory
(`$XDG_BIN_HOME`, default `~/.local/bin`) to the plugin `PATH` when it exists,
so per-user installs under the home directory are found inside the sandbox too.
MD Split does not run plugins through a shell.

## Examples

- `format-selection/` normalizes trailing whitespace and ATX heading spacing in
  the selected Markdown (fenced code blocks are left unchanged), then replaces
  the selection.
- `summarize/` inserts a short local summary after the selection. It is a
  deliberately simple word-based example, not an LLM.
- `llm-openai/` calls an OpenAI-compatible chat-completions endpoint and opens
  the response in a new MD Split instance.
- `llm-cloudflare/` calls the Cloudflare Workers AI OpenAI-compatible
  chat-completions endpoint and opens the response in a new MD Split instance.
- `llm-claude-code/` runs the local Claude Code CLI in print mode
  (`claude -p`) and opens the response in a new MD Split instance.

For the LLM example, set these environment variables **before starting MD
Split**:

```sh
export OPENAI_API_KEY="..."                 # required for real requests
export OPENAI_BASE_URL="https://api.openai.com/v1"  # optional
export OPENAI_MODEL="gpt-6-luna"              # optional
```

Use an `https://` `OPENAI_BASE_URL` for remote endpoints; an `http://` URL
sends the API key and the selected text unencrypted (sensible only for a local
server). The manifest passes only those three variables to the plugin. The
script does not print the key, prompt, or response. To inspect the request
without D-Bus, a key, or network access:

```sh
python3 llm-openai/llm_openai.py --dry-run
```

For the Cloudflare example, set these environment variables **before starting
MD Split**:

```sh
export CLOUDFLARE_ACCOUNT_ID="..."   # required
export CLOUDFLARE_API_TOKEN="..."    # required; Account > Workers AI > Read
                                     # permission (legacy CLOUDFLARE_AIG_TOKEN
                                     # is also accepted)
export CLOUDFLARE_MODEL="@cf/..."    # optional; the default model requires
                                     # paid access (Workers Paid or prepaid
                                     # AI Gateway credits)
```

The manifest passes only those variables to the plugin. To inspect the
Cloudflare request without D-Bus, a token, or network access:

```sh
python3 llm-cloudflare/llm_cloudflare.py --dry-run
```

For the Claude Code example, the `claude` CLI must be installed and
authenticated (a stored `claude` login works; no variable below is required
for that). The script locates it via `CLAUDE_BIN`, then `PATH` (MD Split
appends `~/.local/bin` for plugins), then `~/.local/bin/claude` and the
legacy `~/.claude/local/claude`. Set these environment variables **before
starting MD Split** only if you need them:

```sh
export ANTHROPIC_API_KEY="..."   # optional; API key instead of a stored login
export CLAUDE_BIN="/path/to/claude"  # optional; if claude is not on PATH
export CLAUDE_MODEL="sonnet"     # optional; passed as --model
```

The script runs `claude -p` in print mode with the selection on stdin and
`--output-format json`, extracts the `result` field, and opens it in a new
instance. All Claude tools are disabled (`--tools ""`, MCP tools disallowed)
and `--no-session-persistence` keeps the prompt out of Claude Code
transcripts, so the run can only return text. The manifest passes only the
three variables above. To inspect the invocation without D-Bus, a Claude
login, or network access:

```sh
python3 llm-claude-code/llm_claude_code.py --dry-run
```

Plugins run inside MD Split's sandbox. In a Flatpak, a `claude` installed
under the home directory (the native installer uses `~/.local/bin`) is found
automatically; a host install outside the home directory (for example
`/usr/local/bin/claude`) is not visible. For the latter, point `CLAUDE_BIN`
at the host binary with a Flatpak override, then restart MD Split:

```sh
flatpak override --user \
  --env=CLAUDE_BIN="/usr/local/bin/claude" \
  io.github.james2doyle.MdSplit
```

The LLM examples write the response to a private `.md` file under your per-user
cache directory and launches `md_split --new-instance`. If `XDG_CACHE_HOME`
points outside your home (for example, `/tmp`), it falls back to
`~/.cache/md-split/llm`; a separately launched Flatpak instance may not share
`/tmp`. It therefore needs `md_split` on `PATH` (Flatpak also checks
`/app/bin/md_split`). The manifest declares `"output": "new-instance"`; the
script does not call `ApplyResult`, so the source document is never changed.
The response file remains available in the new instance for Save As.

## Plugin API in one minute

MD Split launches the manifest's `argv` with these environment variables:

- `MD_SPLIT_BUS_NAME`
- `MD_SPLIT_OBJECT_PATH`
- `MD_SPLIT_WINDOW_ID`
- `MD_SPLIT_DOCUMENT_ID`
- `MD_SPLIT_REVISION`
- `MD_SPLIT_INVOCATION_ID`
- `MD_SPLIT_PLUGIN_ID`
- `MD_SPLIT_COMMAND_ID`
- `MD_SPLIT_PLUGIN_DIR`

Call `GetContext(invocation_id)` on
`io.github.james2doyle.MdSplit.Plugin1` to read the pinned snapshot. For
`replace-selection` and `insert-after-selection` outputs, submit one
`ApplyResult(invocation_id, expected_revision, replacement)` call. The
invocation is consumed on success. A stale revision returns `Conflict` and
leaves the document unchanged; do not retry by overwriting the whole document.
`new-instance` outputs are opened by the script itself and must not call
`ApplyResult`.

See `docs/plugins.md` for the full manifest and D-Bus reference.