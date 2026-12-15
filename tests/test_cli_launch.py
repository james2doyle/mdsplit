"""Headless tests for detached CLI launch decisions (`src/cli_launch.py`)."""

import os
import subprocess
import sys
from unittest import mock

SOURCE_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, SOURCE_ROOT)

from src import APP_ID
from src.cli_launch import (
    DETACHED_ENV,
    detach_self,
    detached_command,
    should_detach,
)

# -- normal launches detach ---------------------------------------------
assert should_detach(["md_split"], {})
assert should_detach(["md_split", "notes.md"], {})
assert should_detach(["md_split", "--preview-only", "--dark", "notes.md"], {})
assert should_detach(["md_split", "--no-preview", "--light", "notes.md"], {})
assert should_detach(["md_split", "--source-only", "notes.md"], {})
assert should_detach(["md_split", "--no-source", "notes.md"], {})
assert should_detach(["md_split", "--new-instance", "notes.md"], {})
assert should_detach(["md_split", "--new-instance"], {})
assert should_detach(["md_split", "a.md", "--dark", "b.md"], {})
assert should_detach(["md_split", "--", "--looks-like-an-option.md"], {})
assert should_detach(["md_split", "-"], {})
# Relative paths are untouched; the detached child inherits the caller's cwd.
assert should_detach(["md_split", "./notes.md"], {})

# -- foreground-only paths and errors stay attached ----------------------
for argv in (
    ["md_split", "--help"],
    ["md_split", "-h"],
    ["md_split", "--help-all"],
    ["md_split", "--dbus-help"],
    ["md_split", "--help", "notes.md"],
    ["md_split", "--dbus-help", "notes.md"],
    ["md_split", "--gapplication-service"],
    ["md_split", "--gapplication-service", "notes.md"],
    ["md_split", "--unknown", "notes.md"],
    ["md_split", "-x", "notes.md"],
    ["md_split", "--dark=yes", "notes.md"],
    ["md_split", "--source-only", "--preview-only", "notes.md"],
    ["md_split", "--no-source", "--no-preview", "notes.md"],
    ["md_split", "--light", "--dark", "notes.md"],
):
    assert not should_detach(argv, {}), argv

# Conflicting options after `--` are file names, not options.
assert should_detach(["md_split", "--", "--light", "--dark"], {})

# -- guards --------------------------------------------------------------
assert not should_detach(["md_split", "notes.md"], {DETACHED_ENV: "1"})
assert not should_detach(["md_split", "notes.md"], {"FLATPAK_ID": APP_ID})
assert should_detach(["md_split", "notes.md"], {"FLATPAK_ID": "org.other.App"})
assert should_detach(["md_split", "notes.md"], {DETACHED_ENV: "0"})

# -- detached re-exec uses the same launcher and marks the child ---------
argv = ["md_split", "--dark", "notes.md"]
command = detached_command(argv, "/opt/md_split")
assert command == [sys.executable, "/opt/md_split", "--dark", "notes.md"], (
    command
)

with mock.patch.object(subprocess, "Popen", autospec=True) as popen:
    assert detach_self(argv, "/opt/md_split", env={"PATH": "/usr/bin"})
    popen.assert_called_once()
    call = popen.call_args
    assert call.args[0] == command
    assert call.kwargs["start_new_session"] is True
    assert call.kwargs["stdin"] == subprocess.DEVNULL
    assert call.kwargs["stdout"] == subprocess.DEVNULL
    assert call.kwargs["stderr"] == subprocess.DEVNULL
    assert call.kwargs["env"][DETACHED_ENV] == "1"
    assert call.kwargs["env"]["PATH"] == "/usr/bin"

with mock.patch.object(subprocess, "Popen", autospec=True) as popen:
    assert (
        detach_self(
            ["md_split", "--gapplication-service"], "/opt/md_split", env={}
        )
        is False
    )
    popen.assert_not_called()

print("ok: CLI detach decision", flush=True)
