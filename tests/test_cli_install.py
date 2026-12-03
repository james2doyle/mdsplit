"""Headless tests for `md_split` command install helpers (`src/cli_install.py`)."""

import os
import sys
import tempfile
from pathlib import Path

SOURCE_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, SOURCE_ROOT)

from src import APP_ID
from src.cli_install import (
    COMMAND_NAME,
    CliInstallError,
    ForeignCommandError,
    command_path,
    install_command,
    is_our_wrapper,
    local_bin_on_path,
    local_bin_path,
    wrapper_text,
)

tmp = Path(tempfile.mkdtemp(prefix="md-split-cli-install-", dir="/tmp/opencode"))
home = tmp / "home"
home.mkdir()

# -- pure path helpers --------------------------------------------------
assert command_path(home) == home / ".local" / "bin" / "md_split"
assert command_path(home, "x") == home / ".local" / "bin" / "x"
assert local_bin_path(home) == home / ".local" / "bin"

# -- wrapper text -------------------------------------------------------
wrapped = wrapper_text(APP_ID)
assert wrapped.startswith("#!/bin/sh\n")
assert f"exec flatpak run {APP_ID} \"$@\"" in wrapped
assert wrapped.endswith("\n")
# no user-controlled content; app id is shell-quoted
assert wrapper_text("a b;c").count("a b;c") == 0 or "'a b;c'" in wrapper_text("a b;c")

# -- detecting/updating our wrapper -------------------------------------
assert is_our_wrapper(wrapped, APP_ID)
assert is_our_wrapper(wrapped + "\n", APP_ID)  # trailing newline tolerated
assert not is_our_wrapper("#!/bin/sh\nexec something-else \"$@\"\n", APP_ID)
assert not is_our_wrapper("", APP_ID)
assert not is_our_wrapper(wrapper_text("io.other.App"), APP_ID)

# -- PATH detection -----------------------------------------------------
bin_dir = local_bin_path(home)
os.makedirs(bin_dir, exist_ok=True)
assert local_bin_on_path(home, f"{bin_dir}:/usr/bin")
assert local_bin_on_path(home, f"/usr/bin:{bin_dir}:")
assert not local_bin_on_path(home, "/usr/bin:/bin")
assert local_bin_on_path(home, str(bin_dir) + os.pathsep + "/x", path_separator=os.pathsep)
assert not local_bin_on_path(home, "/x" + os.pathsep + "/y", path_separator=os.pathsep)

# -- atomic install, mode 0755, idempotent, injectable fs root ----------
target = install_command(home, APP_ID)
assert target == command_path(home)
assert target.exists()
assert target.read_text(encoding="utf-8") == wrapped
assert os.stat(target).st_mode & 0o777 == 0o755
# no temp files left
assert not list(target.parent.glob(".*.md_split.*"))
# idempotent re-install/update of our wrapper
again = install_command(home, APP_ID)
assert again.read_text(encoding="utf-8") == wrapped
assert os.stat(again).st_mode & 0o777 == 0o755

# injectable filesystem root
root2 = tmp / "root2"
installed = install_command(tmp, APP_ID, fs_root=root2)
assert installed == command_path(root2)
assert installed.exists() and not command_path(home).samefile(installed)

# -- foreign file refusal -----------------------------------------------
foreign = home / ".local" / "bin" / COMMAND_NAME
foreign.write_text("#!/bin/sh\necho unrelated\n", encoding="utf-8")
before = foreign.read_text(encoding="utf-8")
try:
    install_command(home, APP_ID)
    raise AssertionError("expected ForeignCommandError")
except ForeignCommandError:
    pass
assert foreign.read_text(encoding="utf-8") == before

# -- permission / write failure -> CliInstallError ----------------------
bad_root = tmp / "bad"
bad_root.mkdir()
os.chmod(bad_root, 0o500)
try:
    install_command(tmp, APP_ID, fs_root=bad_root / "nope" / "deep")
except CliInstallError:
    pass
finally:
    os.chmod(bad_root, 0o700)

print("ok: cli_install helpers", flush=True)
