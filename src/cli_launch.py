# SPDX-License-Identifier: MIT

"""Detach normal command-line launches from the terminal.

The decision is pure so it can be tested without GI or a display. The installed
launcher and the Flatpak shell wrapper (which mirrors the same rule) keep help,
argument errors and D-Bus service mode attached; normal GUI launches return the
shell prompt immediately while the app runs in the background.
"""

from __future__ import annotations

import os
import subprocess
import sys
from collections.abc import Mapping, Sequence
from gettext import gettext as _

from . import APP_ID

DETACHED_ENV = "MD_SPLIT_DETACHED"

# Options that only configure the GUI and are safe to forward to a detached
# process. Anything else (help, --dbus-help, --gapplication-service, unknown
# options) must stay attached so output and exit status are synchronous.
_DETACHABLE_OPTIONS = frozenset(
    {
        "--no-source",
        "--no-preview",
        "--source-only",
        "--preview-only",
        "--light",
        "--dark",
        "--new-instance",
    }
)
_SOURCE_OPTIONS = frozenset({"--no-preview", "--source-only"})
_PREVIEW_OPTIONS = frozenset({"--no-source", "--preview-only"})


def _is_option(arg: str) -> bool:
    return arg.startswith("-") and arg != "-"


def should_detach(
    argv: Sequence[str],
    env: Mapping[str, str] | None = None,
) -> bool:
    """Return whether a normal GUI launch should detach from the terminal.

    ``argv`` follows ``sys.argv`` (program name first). Normal launches,
    including no-file launches and ``--new-instance``, detach. Help, D-Bus
    help, service mode, unknown options and conflicting option pairs stay in
    the foreground so their output and exit status are synchronous.
    """
    if env is None:
        env = os.environ
    if env.get(DETACHED_ENV) == "1":
        return False
    # Inside the Flatpak sandbox the host wrapper owns detachment; forking here
    # would let `flatpak run` tear down the sandbox when the parent exits.
    if env.get("FLATPAK_ID") == APP_ID:
        return False

    source_only = False
    preview_only = False
    light = False
    dark = False
    options_done = False
    for arg in argv[1:]:
        if options_done:
            continue
        if arg == "--":
            options_done = True
            continue
        if arg in _DETACHABLE_OPTIONS:
            if arg in _SOURCE_OPTIONS:
                source_only = True
            elif arg in _PREVIEW_OPTIONS:
                preview_only = True
            elif arg == "--light":
                light = True
            elif arg == "--dark":
                dark = True
            continue
        if _is_option(arg):
            return False
    if source_only and preview_only:
        return False
    if light and dark:
        return False
    return True


def detached_command(argv: Sequence[str], script_path: str) -> list[str]:
    """Build the argv re-executing the installed launcher in the background."""
    return [sys.executable, script_path, *argv[1:]]


def detach_error_message(error: OSError) -> str:
    """User-facing synchronous launch error when detachment cannot start."""
    return _(
        "error: could not launch MD Split in the background: {error}"
    ).format(error=error)


def detach_self(
    argv: Sequence[str],
    script_path: str,
    *,
    env: Mapping[str, str] | None = None,
) -> bool:
    """Re-exec ``argv`` in a new session with detached stdio, if appropriate.

    Returns ``True`` when the child was started and the caller should exit.
    """
    if not should_detach(argv, env):
        return False
    child_env = dict(os.environ if env is None else env)
    child_env[DETACHED_ENV] = "1"
    subprocess.Popen(
        detached_command(argv, script_path),
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        start_new_session=True,
        close_fds=True,
        env=child_env,
    )
    return True
