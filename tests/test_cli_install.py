"""Headless tests for `md_split` command install helpers (`src/cli_install.py`)."""

import os
import shlex
import subprocess
import sys
import tempfile
import time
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
    legacy_wrapper_texts,
    local_bin_on_path,
    local_bin_path,
    wrapper_text,
)

tmp = Path(tempfile.mkdtemp(prefix="md-split-cli-install-"))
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
assert f"setsid flatpak run {APP_ID} \"$@\"" in wrapped
assert wrapped.endswith("\n")
# no user-controlled content; app id is shell-quoted
assert wrapper_text("a b;c").count("a b;c") == 0 or "'a b;c'" in wrapper_text("a b;c")

# -- detecting/updating our wrapper -------------------------------------
assert is_our_wrapper(wrapped, APP_ID)
assert is_our_wrapper(wrapped + "\n", APP_ID)  # trailing newline tolerated
legacy = legacy_wrapper_texts(APP_ID)
assert len(legacy) == 1
assert legacy[0] == f"#!/bin/sh\nexec flatpak run {APP_ID} \"$@\"\n"
assert is_our_wrapper(legacy[0], APP_ID)
assert is_our_wrapper(legacy[0] + "\n", APP_ID)
assert not is_our_wrapper("#!/bin/sh\nexec something-else \"$@\"\n", APP_ID)
assert not is_our_wrapper("", APP_ID)
assert not is_our_wrapper(wrapper_text("io.other.App"), APP_ID)
assert not is_our_wrapper(legacy[0].replace(APP_ID, "io.other.App"), APP_ID)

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

# A previously generated wrapper is recognized and upgraded in place.
target.write_text(legacy[0], encoding="utf-8")
upgraded = install_command(home, APP_ID)
assert upgraded == target
assert upgraded.read_text(encoding="utf-8") == wrapped
assert os.stat(upgraded).st_mode & 0o777 == 0o755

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

# -- generated wrapper detach/foreground decisions ----------------------
wrapper = tmp / "md_split-wrapper"
wrapper.write_text(wrapped, encoding="utf-8")
wrapper.chmod(0o755)
fake_bin = tmp / "fake-bin"
fake_bin.mkdir()
log = tmp / "wrapper.log"
log_q = shlex.quote(str(log))
for name in ("flatpak", "setsid"):
    script = fake_bin / name
    script.write_text(
        "#!/bin/sh\n"
        f"line={shlex.quote(name)}\n"
        'for arg in "$@"; do line="$line [$arg]"; done\n'
        f"printf '%s\\n' \"$line\" >> {log_q}\n",
        encoding="utf-8",
    )
    script.chmod(0o755)

base_env = {
    key: value
    for key, value in os.environ.items()
    if key not in ("MD_SPLIT_DETACHED", "FLATPAK_ID")
}
base_env["PATH"] = f"{fake_bin}:/usr/bin:/bin"


def run_wrapper(arguments, **extra_env):
    log.unlink(missing_ok=True)
    env = dict(base_env)
    env.update(extra_env)
    completed = subprocess.run(
        [str(wrapper), *arguments],
        env=env,
        capture_output=True,
        text=True,
        timeout=10,
    )
    deadline = time.monotonic() + 2
    while time.monotonic() < deadline:
        if log.exists() and log.read_text(encoding="utf-8").endswith("\n"):
            break
        time.sleep(0.01)
    assert log.exists(), (arguments, completed)
    return completed, log.read_text(encoding="utf-8").splitlines()


def assert_detached(arguments, expected_args):
    completed, lines = run_wrapper(arguments)
    assert completed.returncode == 0, (arguments, completed)
    assert len(lines) == 1, (arguments, lines)
    assert lines[0].startswith(
        f"setsid [flatpak] [run] [{APP_ID}]"
    ), (arguments, lines)
    for expected in expected_args:
        assert f"[{expected}]" in lines[0], (arguments, lines)


def assert_foreground(arguments, expected_args, **extra_env):
    completed, lines = run_wrapper(arguments, **extra_env)
    assert completed.returncode == 0, (arguments, completed)
    assert len(lines) == 1, (arguments, lines)
    assert lines[0].startswith(f"flatpak [run] [{APP_ID}]"), (
        arguments,
        lines,
    )
    for expected in expected_args:
        assert f"[{expected}]" in lines[0], (arguments, lines)
    return completed


assert_detached(["notes.md"], ["notes.md"])
assert_detached(["my notes.md"], ["my notes.md"])
tricky = "my notes; $(touch /tmp/not-run) 'quoted' *.md"
assert_detached([tricky], [tricky])
assert_detached(["--preview-only", "--dark", "notes.md"], [
    "--preview-only",
    "--dark",
    "notes.md",
])
assert_detached([], [])
assert_detached(["--new-instance", "notes.md"], [
    "--new-instance",
    "notes.md",
])
assert_detached(["--", "--help"], ["--", "--help"])
assert_detached(["--dark", "--", "--light"], ["--dark", "--", "--light"])

assert_foreground(["--help"], ["--help"])
assert_foreground(["-h"], ["-h"])
assert_foreground(["--dbus-help"], ["--dbus-help"])
assert_foreground(["--gapplication-service"], ["--gapplication-service"])
assert_foreground(["--unknown", "notes.md"], ["--unknown", "notes.md"])
assert_foreground(["--light", "--dark", "notes.md"], [
    "--light",
    "--dark",
    "notes.md",
])
assert_foreground(["--source-only", "--preview-only", "notes.md"], [
    "--source-only",
    "--preview-only",
    "notes.md",
])
assert_foreground(["notes.md"], ["notes.md"], MD_SPLIT_DETACHED="1")

# A missing flatpak executable reports an immediate failure synchronously.
empty_bin = tmp / "empty-bin"
empty_bin.mkdir()
completed = subprocess.run(
    [str(wrapper), "notes.md"],
    env={**base_env, "PATH": str(empty_bin)},
    capture_output=True,
    text=True,
    timeout=10,
)
assert completed.returncode != 0, completed
assert "flatpak" in completed.stderr, completed

# Shell syntax is valid.
subprocess.run(["sh", "-n", str(wrapper)], check=True, timeout=10)

print("ok: cli_install helpers", flush=True)
