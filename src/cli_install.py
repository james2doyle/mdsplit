# SPDX-License-Identifier: MIT

"""Pure helpers + atomic install for a friendly `md_split` terminal command.

Used to create `~/.local/bin/md_split` (a pass-through `flatpak run` wrapper)
from Preferences in Flatpak. No shell escaping of user content; app id is the
app constant. Headless-testable with an injectable filesystem root.
"""

from __future__ import annotations

import os
import shlex
import tempfile
from pathlib import Path

from . import APP_ID

COMMAND_NAME = "md_split"
LOCAL_BIN = ".local/bin"
WRAPPER_MARKER = "exec flatpak run"


class CliInstallError(Exception):
    """Base error for command installation."""


class ForeignCommandError(CliInstallError):
    """An unrelated `md_split` already exists; refuse to overwrite it."""


def command_path(home: Path | str, name: str = COMMAND_NAME) -> Path:
    """Path to the friendly command under a supplied home directory."""
    return Path(home) / LOCAL_BIN / name


def local_bin_path(home: Path | str) -> Path:
    """`~/.local/bin` under a supplied home directory."""
    return Path(home) / LOCAL_BIN


def wrapper_text(app_id: str = APP_ID) -> str:
    """Executable shell wrapper text; no user-controlled content.

    `exec` preserves arguments, environment (e.g. MD_SPLIT_AGENT_READ_ONLY),
    working directory, exit status and D-Bus identity; `md_split --dbus-help`,
    `md_split --help`, `md_split --gapplication-service`, file args all pass
    through unchanged. Bus name stays `app_id`. `--socket=session-bus` is
    packaged in Flatpak; it is not injected here. Use direct
    `flatpak run --socket=session-bus app --gapplication-service` as fallback.
    """
    return f"#!/bin/sh\n{WRAPPER_MARKER} {shlex.quote(app_id)} \"$@\"\n"


def is_our_wrapper(content: str, app_id: str = APP_ID) -> bool:
    """Whether `content` is our generated wrapper (safe to update idempotently)."""
    if not content:
        return False
    normalized = "\n".join(line.rstrip() for line in content.strip().splitlines())
    return normalized == wrapper_text(app_id).strip()


def local_bin_on_path(
    home: Path | str,
    path_env: str | None = None,
    *,
    path_separator: str | None = None,
) -> bool:
    """Whether `~/.local/bin` is on `PATH`."""
    if path_env is None:
        path_env = os.environ.get("PATH", "")
    sep = os.pathsep if path_separator is None else path_separator
    target = local_bin_path(home)
    target_str = os.fspath(target)
    expanded = os.path.expanduser(target_str)
    for entry in path_env.split(sep):
        if not entry:
            continue
        if os.path.expanduser(entry) == expanded:
            return True
        try:
            if Path(os.path.expanduser(entry)).resolve() == target.resolve():
                return True
        except OSError:
            continue
    return False


def _atomic_write_executable(target: Path, content: str) -> None:
    """Write `content` to `target` atomically (temp + replace), mode 0755."""
    target.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=f".{target.name}.", dir=target.parent)
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as handle:
            handle.write(content)
            handle.flush()
            os.fsync(handle.fileno())
        os.chmod(tmp_path, 0o755)
        os.replace(tmp_path, target)
    except BaseException:
        try:
            tmp_path.unlink()
        except OSError:
            pass
        raise


def install_command(
    home: Path | str,
    app_id: str = APP_ID,
    *,
    fs_root: Path | str | None = None,
) -> Path:
    """Install `md_split` wrapper under `~/.local/bin`, atomically, mode 0755.

    `fs_root` is an injectable filesystem root for headless testing; when set
    it is used in place of `home`. Never silently overwrites an unrelated
    existing `md_split`; updates our wrapper idempotently.
    """
    base = Path(fs_root) if fs_root is not None else Path(home)
    target = command_path(base, COMMAND_NAME)
    if target.exists():
        try:
            existing = target.read_text(encoding="utf-8")
        except OSError as error:
            raise CliInstallError(f"cannot read existing {target}: {error}") from error
        if not is_our_wrapper(existing, app_id):
            raise ForeignCommandError(
                f"refusing to overwrite unrelated existing {target}"
            )
    content = wrapper_text(app_id)
    try:
        _atomic_write_executable(target, content)
    except OSError as error:
        raise CliInstallError(f"cannot install {target}: {error}") from error
    return target
