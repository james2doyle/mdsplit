"""Headless tests for plugin manifest discovery and enablement."""

import email.message
import importlib.util
import io
import json
import os
import runpy
import subprocess
import sys
import tempfile
import urllib.error
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

SOURCE_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, SOURCE_ROOT)

import gi

gi.require_version("Gio", "2.0")
from gi.repository import Gio

from src import APP_ID
from src.plugins import (
    PluginRegistry,
    discover_plugins,
    load_plugin,
    plugin_root,
)


def write_plugin(root, name="example", **overrides):
    directory = root / name
    directory.mkdir(parents=True)
    manifest = {
        "api": 1,
        "id": name,
        "name": name.replace("-", " ").title(),
        "version": "1.0",
        "commands": [
            {
                "id": "summarize",
                "title": "Summarize Selection",
                "argv": [sys.executable, "plugin.py"],
                "input": "selection",
                "output": "replace-selection",
                "when": "selection",
            }
        ],
    }
    manifest.update(overrides)
    (directory / "plugin.json").write_text(
        json.dumps(manifest), encoding="utf-8"
    )
    (directory / "plugin.py").write_text(
        "raise SystemExit('must not run during discovery')\n",
        encoding="utf-8",
    )
    return directory


root = Path(tempfile.mkdtemp(prefix="md-split-plugins-", dir="/tmp/opencode"))
plugin_dir = write_plugin(root)
plugin = load_plugin(plugin_dir, root=root)
assert plugin.id == "example"
assert plugin.commands[0].qualified_id == "example/summarize"
assert plugin.commands[0].timeout == 60
assert plugin.commands[0].env == ()

# Discovery is data-only: the script is never executed.
assert not (plugin_dir / "ran").exists()

# Scripts that open their own result can declare new-instance output.
external_dir = write_plugin(root, "external")
external_manifest = json.loads(
    (external_dir / "plugin.json").read_text(encoding="utf-8")
)
external_manifest["commands"][0]["output"] = "new-instance"
(external_dir / "plugin.json").write_text(
    json.dumps(external_manifest), encoding="utf-8"
)
assert load_plugin(external_dir, root=root).commands[0].output == "new-instance"

# Invalid manifests are reported and skipped.
invalid = write_plugin(root, "bad-api", api=2)
try:
    load_plugin(invalid, root=root)
except ValueError as error:
    assert "api" in str(error)
else:
    raise AssertionError("unsupported api version was accepted")

duplicate = write_plugin(root, "duplicate")
manifest = json.loads((duplicate / "plugin.json").read_text(encoding="utf-8"))
manifest["commands"].append(dict(manifest["commands"][0]))
(duplicate / "plugin.json").write_text(json.dumps(manifest), encoding="utf-8")
try:
    load_plugin(duplicate, root=root)
except ValueError as error:
    assert "duplicate command" in str(error)
else:
    raise AssertionError("duplicate command id was accepted")

traversal = write_plugin(root, "traversal")
manifest = json.loads((traversal / "plugin.json").read_text(encoding="utf-8"))
manifest["commands"][0]["argv"] = ["../outside"]
(traversal / "plugin.json").write_text(json.dumps(manifest), encoding="utf-8")
try:
    load_plugin(traversal, root=root)
except ValueError as error:
    assert "escapes" in str(error) or "not found" in str(error)
else:
    raise AssertionError("escaping executable was accepted")

nonexec = write_plugin(root, "nonexec")
script = nonexec / "run.sh"
script.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
script.chmod(0o644)
manifest = json.loads((nonexec / "plugin.json").read_text(encoding="utf-8"))
manifest["commands"][0]["argv"] = ["./run.sh"]
(nonexec / "plugin.json").write_text(json.dumps(manifest), encoding="utf-8")
try:
    load_plugin(nonexec, root=root)
except ValueError as error:
    assert "not executable" in str(error)
else:
    raise AssertionError("non-executable command was accepted")

# argv[0] in the user bin directory validates even when the app PATH omits
# it (Flatpak sandbox PATH), matching the runner's appended PATH (issue #4).
user_bin_root = Path(
    tempfile.mkdtemp(prefix="md-split-plugins-userbin-", dir="/tmp/opencode")
)
fake_home_env_root = user_bin_root / "home"
user_bin = fake_home_env_root / ".local" / "bin"
user_bin.mkdir(parents=True)
fake_tool = user_bin / "md-split-fake-tool"
fake_tool.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
fake_tool.chmod(0o755)
saved_user_bin_env = {
    name: os.environ.get(name) for name in ("HOME", "PATH", "XDG_BIN_HOME")
}
os.environ["HOME"] = str(fake_home_env_root)
os.environ["PATH"] = "/usr/bin:/bin"
os.environ.pop("XDG_BIN_HOME", None)
try:
    user_bin_plugin_dir = write_plugin(user_bin_root, "user-bin-tool")
    manifest = json.loads(
        (user_bin_plugin_dir / "plugin.json").read_text(encoding="utf-8")
    )
    manifest["commands"][0]["argv"] = ["md-split-fake-tool", "plugin.py"]
    (user_bin_plugin_dir / "plugin.json").write_text(
        json.dumps(manifest), encoding="utf-8"
    )
    loaded = load_plugin(user_bin_plugin_dir, root=user_bin_root)
    assert loaded.commands[0].argv[0] == "md-split-fake-tool"
finally:
    for name, value in saved_user_bin_env.items():
        if value is None:
            os.environ.pop(name, None)
        else:
            os.environ[name] = value

# Duplicate plugin IDs across roots are rejected deterministically.
other_root = Path(tempfile.mkdtemp(prefix="md-split-plugins-other-", dir="/tmp/opencode"))
write_plugin(other_root, "example")
plugins, issues = discover_plugins([root, other_root])
assert [item.id for item in plugins] == ["example", "external"]
assert any("duplicate plugin id" in issue.message for issue in issues)

# Symlinked plugin directories are not followed.
link_root = Path(tempfile.mkdtemp(prefix="md-split-plugins-link-", dir="/tmp/opencode"))
real = write_plugin(link_root, "real")
(link_root / "linked").symlink_to(real, target_is_directory=True)
plugins, issues = discover_plugins([link_root])
assert [item.id for item in plugins] == ["real"]
assert any("symlink" in issue.message for issue in issues)

# Registry enablement is explicit and GSettings-backed.
settings = Gio.Settings.new(APP_ID)
settings.set_boolean("plugins-enabled", True)
settings.set_strv("enabled-plugins", [])
registry = PluginRegistry(settings, roots=[root])
registry.reload()
assert registry.plugins
assert not registry.plugins[0].enabled
assert registry.commands() == ()
registry.set_plugin_enabled("example", True)
assert registry.plugins[0].enabled
assert [command.id for command in registry.commands()] == ["summarize"]
registry.set_global_enabled(False)
assert not registry.plugins[0].enabled
assert registry.commands() == ()
registry.set_global_enabled(True)
assert registry.plugins[0].enabled

# Reload notices new plugins and notifies listeners.
notifications = []
remove_listener = registry.add_listener(lambda: notifications.append(True))
write_plugin(root, "second")
registry.reload()
assert notifications
assert {plugin.id for plugin in registry.plugins} >= {"example", "second"}
remove_listener()
registry.close()

assert plugin_root().name == "plugins"

# The shipped Cloudflare example validates, its dry run needs no token or
# network, and failures must neither leak the token nor mask the cause.
cloudflare_dir = Path(SOURCE_ROOT) / "examples" / "plugins" / "llm-cloudflare"
cloudflare_plugin = load_plugin(cloudflare_dir)
assert "CLOUDFLARE_API_TOKEN" in cloudflare_plugin.commands[0].env
cloudflare_script = cloudflare_dir / "llm_cloudflare.py"
cloudflare_names = {
    "CLOUDFLARE_API_TOKEN",
    "CLOUDFLARE_AIG_TOKEN",
    "CLOUDFLARE_ACCOUNT_ID",
    "CLOUDFLARE_MODEL",
    "MD_SPLIT_INVOCATION_ID",
}
cloudflare_env = {
    key: value
    for key, value in os.environ.items()
    if key not in cloudflare_names
}
dry_run = subprocess.run(
    [sys.executable, str(cloudflare_script), "--dry-run"],
    capture_output=True,
    text=True,
    timeout=10,
    env=cloudflare_env,
)
assert dry_run.returncode == 0, dry_run.stderr
dry_payload = json.loads(dry_run.stdout)
assert dry_payload["model"]
assert dry_payload["messages"][1]["content"] == "<selected text>"

dummy_token = "dummy-token-must-not-leak"
for account_id in ("fake-account", None):
    failed_env = dict(cloudflare_env)
    failed_env["CLOUDFLARE_API_TOKEN"] = dummy_token
    if account_id is not None:
        failed_env["CLOUDFLARE_ACCOUNT_ID"] = account_id
    failed = subprocess.run(
        [sys.executable, str(cloudflare_script)],
        capture_output=True,
        text=True,
        timeout=10,
        env=failed_env,
    )
    assert failed.returncode != 0
    assert dummy_token not in failed.stderr
    assert dummy_token not in failed.stdout
    assert "MD_SPLIT_INVOCATION_ID" in failed.stderr

# HTTP error bodies surface their message (secret scrubbed); a null content
# response is a clean error instead of an AttributeError.
spec = importlib.util.spec_from_file_location(
    "llm_cloudflare_example", cloudflare_script
)
assert spec is not None and spec.loader is not None
cloudflare_module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(cloudflare_module)
saved_env = {name: os.environ.get(name) for name in cloudflare_names}


class FakeOpener:
    def __init__(self, behavior):
        self._behavior = behavior

    def open(self, request, timeout=None):
        return self._behavior(request)


os.environ["CLOUDFLARE_API_TOKEN"] = dummy_token
os.environ["CLOUDFLARE_ACCOUNT_ID"] = "fake-account"
try:
    detail = cloudflare_module._error_detail(
        b'{"error": {"message": "bad credentials ' + dummy_token.encode()
        + b'"}}',
        dummy_token,
    )
    assert "bad credentials" in detail
    assert dummy_token not in detail

    def fake_empty_response(request):
        body = {"choices": [{"message": {"content": None}}]}
        return io.BytesIO(json.dumps(body).encode("utf-8"))

    with mock.patch.object(
        cloudflare_module.urllib.request,
        "build_opener",
        lambda *handlers: FakeOpener(fake_empty_response),
    ):
        try:
            cloudflare_module.summarize("hello")
        except RuntimeError as error:
            assert "empty response" in str(error)
        else:
            raise AssertionError("null content was accepted")

    def fake_http_error_response(request):
        raise urllib.error.HTTPError(
            request.full_url,
            401,
            "Unauthorized",
            hdrs=email.message.Message(),
            fp=io.BytesIO(b'{"error": {"message": "invalid token"}}'),
        )

    with mock.patch.object(
        cloudflare_module.urllib.request,
        "build_opener",
        lambda *handlers: FakeOpener(fake_http_error_response),
    ):
        try:
            cloudflare_module.summarize("hello")
        except RuntimeError as error:
            assert "HTTP 401" in str(error)
            assert "invalid token" in str(error)
            assert dummy_token not in str(error)
        else:
            raise AssertionError("HTTP 401 was accepted")
finally:
    for name, value in saved_env.items():
        if value is None:
            os.environ.pop(name, None)
        else:
            os.environ[name] = value

# format-selection: fenced code is preserved verbatim, and a closing hash
# run is only stripped when preceded by whitespace.
format_namespace = runpy.run_path(
    str(
        Path(SOURCE_ROOT)
        / "examples"
        / "plugins"
        / "format-selection"
        / "format_selection.py"
    )
)
format_markdown = format_namespace["format_markdown"]
fenced = "```md\n#  code heading  \nline with trailing spaces   \n```"
assert format_markdown(fenced) == fenced
long_fence = "````\n```\n#  still code  \n````\n#  after  "
assert (
    format_markdown(long_fence)
    == "````\n```\n#  still code  \n````\n# after"
)
unclosed = "~~~\n#  code  "
assert format_markdown(unclosed) == unclosed
assert format_markdown("# C#") == "# C#"
assert format_markdown("# Title #hashtag") == "# Title #hashtag"
assert format_markdown("# Title ##  ") == "# Title"
assert format_markdown("#  Hello  ") == "# Hello"

# llm-openai example: empty/padded env values fall back or are stripped,
# HTTP error bodies surface (secret scrubbed), null content is a clean
# error, and Authorization is dropped on cross-origin redirects.
openai_dir = Path(SOURCE_ROOT) / "examples" / "plugins" / "llm-openai"
openai_script = openai_dir / "llm_openai.py"
openai_names = {
    "OPENAI_API_KEY",
    "OPENAI_BASE_URL",
    "OPENAI_MODEL",
    "MD_SPLIT_INVOCATION_ID",
}
openai_env = {
    key: value for key, value in os.environ.items() if key not in openai_names
}
openai_env["OPENAI_MODEL"] = " "
openai_dry = subprocess.run(
    [sys.executable, str(openai_script), "--dry-run"],
    capture_output=True,
    text=True,
    timeout=10,
    env=openai_env,
)
assert openai_dry.returncode == 0, openai_dry.stderr
assert json.loads(openai_dry.stdout)["model"]

openai_spec = importlib.util.spec_from_file_location(
    "llm_openai_example", openai_script
)
assert openai_spec is not None and openai_spec.loader is not None
openai_module = importlib.util.module_from_spec(openai_spec)
openai_spec.loader.exec_module(openai_module)
saved_openai_env = {name: os.environ.get(name) for name in openai_names}
dummy_openai_key = "dummy-openai-key-must-not-leak"
try:
    os.environ["OPENAI_MODEL"] = " "
    assert openai_module.request_payload("x")["model"] == (
        openai_module.DEFAULT_MODEL
    )
    os.environ["OPENAI_BASE_URL"] = ""
    assert (
        openai_module.endpoint()
        == "https://api.openai.com/v1/chat/completions"
    )
    os.environ["OPENAI_BASE_URL"] = "  https://example.com/v1/  "
    assert (
        openai_module.endpoint()
        == "https://example.com/v1/chat/completions"
    )
    os.environ["OPENAI_API_KEY"] = dummy_openai_key

    def openai_empty_response(request):
        body = {"choices": [{"message": {"content": None}}]}
        return io.BytesIO(json.dumps(body).encode("utf-8"))

    with mock.patch.object(
        openai_module.urllib.request,
        "build_opener",
        lambda *handlers: FakeOpener(openai_empty_response),
    ):
        try:
            openai_module.summarize("hello")
        except RuntimeError as error:
            assert "empty response" in str(error)
        else:
            raise AssertionError("null content was accepted")

    def openai_http_error_response(request):
        raise urllib.error.HTTPError(
            request.full_url,
            401,
            "Unauthorized",
            hdrs=email.message.Message(),
            fp=io.BytesIO(
                b'{"error": {"message": "bad key '
                + dummy_openai_key.encode()
                + b'"}}'
            ),
        )

    with mock.patch.object(
        openai_module.urllib.request,
        "build_opener",
        lambda *handlers: FakeOpener(openai_http_error_response),
    ):
        try:
            openai_module.summarize("hello")
        except RuntimeError as error:
            assert "HTTP 401" in str(error)
            assert "bad key" in str(error)
            assert dummy_openai_key not in str(error)
        else:
            raise AssertionError("HTTP 401 was accepted")

    handler = openai_module._StripRedirectAuth()
    original = openai_module.urllib.request.Request(
        "https://api.openai.com/v1/chat/completions",
        data=b"{}",
        method="POST",
        headers={"Authorization": f"Bearer {dummy_openai_key}"},
    )
    cross_host = handler.redirect_request(
        original, None, 302, "", {}, "https://evil.example/steal"
    )
    assert cross_host is not None
    assert all(
        name.lower() != "authorization" for name in cross_host.headers
    )
    same_host = handler.redirect_request(
        original,
        None,
        302,
        "",
        {},
        "https://api.openai.com/v1/chat/completions",
    )
    assert same_host is not None
    assert any(
        name.lower() == "authorization" for name in same_host.headers
    )
finally:
    for name, value in saved_openai_env.items():
        if value is None:
            os.environ.pop(name, None)
        else:
            os.environ[name] = value

# llm-claude-code example: dry-run needs no binary or login; summarize()
# pipes the selection on stdin to `claude -p` with tools disabled and
# extracts the JSON result; failures surface a scrubbed message.
claude_code_dir = (
    Path(SOURCE_ROOT) / "examples" / "plugins" / "llm-claude-code"
)
claude_code_plugin = load_plugin(claude_code_dir)
assert claude_code_plugin.commands[0].timeout == 180
assert "ANTHROPIC_API_KEY" in claude_code_plugin.commands[0].env
claude_code_script = claude_code_dir / "llm_claude_code.py"
claude_code_names = {
    "ANTHROPIC_API_KEY",
    "CLAUDE_BIN",
    "CLAUDE_MODEL",
    "MD_SPLIT_INVOCATION_ID",
}
claude_code_env = {
    key: value
    for key, value in os.environ.items()
    if key not in claude_code_names
}
claude_dry = subprocess.run(
    [sys.executable, str(claude_code_script), "--dry-run"],
    capture_output=True,
    text=True,
    timeout=10,
    env=claude_code_env,
)
assert claude_dry.returncode == 0, claude_dry.stderr
dry_payload = json.loads(claude_dry.stdout)
assert dry_payload["argv"][0] == "claude"
assert "-p" in dry_payload["argv"]
assert dry_payload["argv"][
    dry_payload["argv"].index("--output-format") + 1
] == "json"
assert dry_payload["stdin"] == "<selected text>"

dummy_claude_key = "dummy-anthropic-key-must-not-leak"
failed_env = dict(claude_code_env)
failed_env["ANTHROPIC_API_KEY"] = dummy_claude_key
failed = subprocess.run(
    [sys.executable, str(claude_code_script)],
    capture_output=True,
    text=True,
    timeout=10,
    env=failed_env,
)
assert failed.returncode != 0
assert dummy_claude_key not in failed.stderr
assert dummy_claude_key not in failed.stdout
assert "MD_SPLIT_INVOCATION_ID" in failed.stderr

claude_spec = importlib.util.spec_from_file_location(
    "llm_claude_code_example", claude_code_script
)
assert claude_spec is not None and claude_spec.loader is not None
claude_module = importlib.util.module_from_spec(claude_spec)
claude_spec.loader.exec_module(claude_module)
saved_claude_env = {
    name: os.environ.get(name) for name in claude_code_names
}
os.environ["ANTHROPIC_API_KEY"] = dummy_claude_key
os.environ["CLAUDE_BIN"] = "/fake/claude"
os.environ.pop("CLAUDE_MODEL", None)
try:
    captured = {}

    def fake_claude_success(argv, **kwargs):
        captured["argv"] = argv
        captured["input"] = kwargs.get("input")
        return SimpleNamespace(
            returncode=0,
            stdout=json.dumps(
                {
                    "type": "result",
                    "subtype": "success",
                    "result": "# Summary\n\nbody text",
                }
            ),
            stderr="",
        )

    with mock.patch.object(
        claude_module.subprocess, "run", fake_claude_success
    ):
        assert (
            claude_module.summarize("selected *text*")
            == "# Summary\n\nbody text"
        )
    assert captured["input"] == "selected *text*"
    assert captured["argv"][0] == "/fake/claude"
    assert "-p" in captured["argv"]
    assert captured["argv"][
        captured["argv"].index("--tools") + 1
    ] == ""

    def fake_claude_error(argv, **kwargs):
        return SimpleNamespace(
            returncode=1,
            stdout=json.dumps(
                {
                    "type": "result",
                    "subtype": "error_during_execution",
                    "is_error": True,
                    "errors": [f"bad key {dummy_claude_key}"],
                }
            ),
            stderr="",
        )

    with mock.patch.object(
        claude_module.subprocess, "run", fake_claude_error
    ):
        try:
            claude_module.summarize("hello")
        except RuntimeError as error:
            assert "bad key" in str(error)
            assert dummy_claude_key not in str(error)
        else:
            raise AssertionError("Claude Code error was accepted")

    def fake_claude_timeout(argv, **kwargs):
        timeout = kwargs.get("timeout")
        raise subprocess.TimeoutExpired(
            argv,
            float(timeout) if isinstance(timeout, (int, float)) else 30.0,
        )

    with mock.patch.object(
        claude_module.subprocess, "run", fake_claude_timeout
    ):
        try:
            claude_module.summarize("hello")
        except RuntimeError as error:
            assert "timed out" in str(error)
        else:
            raise AssertionError("Claude Code timeout was accepted")

    # Fallback: per-user install locations are found when PATH (the Flatpak
    # sandbox PATH) does not search them and CLAUDE_BIN is unset (issue #4),
    # and the not-found error carries a Flatpak-aware hint under Flatpak.
    claude_home = Path(
        tempfile.mkdtemp(prefix="md-split-claude-home-", dir="/tmp/opencode")
    )
    claude_user_bin = claude_home / ".local" / "bin"
    claude_user_bin.mkdir(parents=True)
    fake_claude_home_bin = claude_user_bin / "claude"
    fake_claude_home_bin.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
    fake_claude_home_bin.chmod(0o755)
    empty_bin = claude_home / "empty-bin"
    empty_bin.mkdir()
    saved_home_env = {
        name: os.environ.get(name)
        for name in ("HOME", "PATH", "XDG_BIN_HOME", "FLATPAK_ID")
    }
    os.environ["HOME"] = str(claude_home)
    os.environ["PATH"] = str(empty_bin)
    os.environ.pop("XDG_BIN_HOME", None)
    os.environ.pop("FLATPAK_ID", None)
    os.environ.pop("CLAUDE_BIN", None)
    try:
        assert claude_module.claude_binary() == str(fake_claude_home_bin)
        # Legacy installer location.
        fake_claude_home_bin.unlink()
        legacy_bin = claude_home / ".claude" / "local"
        legacy_bin.mkdir(parents=True)
        legacy_claude = legacy_bin / "claude"
        legacy_claude.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
        legacy_claude.chmod(0o755)
        assert claude_module.claude_binary() == str(legacy_claude)
        legacy_claude.unlink()
        os.environ["FLATPAK_ID"] = "io.github.james2doyle.MdSplit"
        try:
            claude_module.claude_binary()
        except RuntimeError as error:
            assert "flatpak override" in str(error)
            assert "CLAUDE_BIN" in str(error)
        else:
            raise AssertionError("missing Claude CLI was accepted")
    finally:
        for name, value in saved_home_env.items():
            if value is None:
                os.environ.pop(name, None)
            else:
                os.environ[name] = value

    os.environ["CLAUDE_BIN"] = "/nonexistent/claude-md-split-test"
    try:
        claude_module.summarize("hello")
    except RuntimeError as error:
        assert "not found" in str(error)
    else:
        raise AssertionError("missing Claude CLI was accepted")
finally:
    for name, value in saved_claude_env.items():
        if value is None:
            os.environ.pop(name, None)
        else:
            os.environ[name] = value

print("ok: plugin manifest and registry")