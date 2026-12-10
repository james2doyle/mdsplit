"""Headless tests for the bounded asynchronous plugin process runner."""

import os
import sys
import tempfile
import textwrap
import time
from pathlib import Path
from types import SimpleNamespace

SOURCE_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, SOURCE_ROOT)

import gi

gi.require_version("Gio", "2.0")
gi.require_version("GLib", "2.0")
from gi.repository import GLib

from src.plugin_runner import MAX_OUTPUT_BYTES, PluginRunner
from src.plugins import PluginCommand


class FakeWindow:
    agent_window_id = "window-1"


class FakeDBus:
    def __init__(self, applied=False):
        self.applied = applied
        self.finished = []

    def create_invocation_for_command(self, window, command):
        return SimpleNamespace(
            id="invocation-1",
            window_id=window.agent_window_id,
            document_id="document-1",
            revision=7,
        )

    def finish_invocation(self, invocation_id):
        self.finished.append(invocation_id)
        return self.applied


class FakeApp:
    def __init__(self, applied=False):
        self.plugin_dbus = FakeDBus(applied)


def make_command(directory, source, **overrides):
    script = directory / "plugin_script.py"
    script.write_text(textwrap.dedent(source), encoding="utf-8")
    values = {
        "plugin_id": "test.plugin",
        "plugin_name": "Test Plugin",
        "id": "run",
        "title": "Run Test",
        "argv": (sys.executable, str(script)),
        "input": "selection",
        "output": "replace-selection",
        "when": "selection",
        "timeout": 5,
        "env": (),
        "plugin_dir": directory,
    }
    values.update(overrides)
    return PluginCommand(**values)


def wait_until(predicate, timeout=8.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        while GLib.MainContext.default().iteration(False):
            pass
        if predicate():
            return True
        time.sleep(0.01)
    return False


root = Path(tempfile.mkdtemp(prefix="md-split-runner-", dir="/tmp/opencode"))
window = FakeWindow()

# Success, environment context, and captured output.
app = FakeApp()
runner = PluginRunner(app)
results = []
command = make_command(
    root,
    """
    import os
    print(os.environ['MD_SPLIT_WINDOW_ID'])
    print(os.environ['MD_SPLIT_INVOCATION_ID'])
    print(os.environ['MD_SPLIT_REVISION'])
    """,
)
job_id = runner.run(window, command, results.append)
assert job_id
assert wait_until(lambda: bool(results)), "success callback did not arrive"
result = results[0]
assert result.success, result.message
assert result.applied is False
assert result.output == "replace-selection"
assert result.stdout.splitlines() == ["window-1", "invocation-1", "7"]
assert app.plugin_dbus.finished == ["invocation-1"]

# Applied results are reported without being rolled back.
app = FakeApp(applied=True)
runner = PluginRunner(app)
results = []
command = make_command(root, "print('done')\n")
runner.run(window, command, results.append)
assert wait_until(lambda: bool(results))
assert results[0].success and results[0].applied

# Nonzero exits include status and bounded stderr.
app = FakeApp()
runner = PluginRunner(app)
results = []
command = make_command(
    root,
    """
    import sys
    print('bad things', file=sys.stderr)
    raise SystemExit(3)
    """,
)
runner.run(window, command, results.append)
assert wait_until(lambda: bool(results))
assert not results[0].success
assert results[0].exit_status == 3
assert "status 3" in results[0].message, results[0].message
assert "bad things" in results[0].message

# Timeout kills the process and reports the timeout.
app = FakeApp()
runner = PluginRunner(app)
results = []
command = make_command(root, "import time; time.sleep(10)\n", timeout=1)
started = time.monotonic()
runner.run(window, command, results.append)
assert wait_until(lambda: bool(results), timeout=4)
assert time.monotonic() - started < 4
assert not results[0].success
assert "timed out" in results[0].message

# Output is capped and the process is killed.
app = FakeApp()
runner = PluginRunner(app)
results = []
command = make_command(
    root,
    f"import sys; sys.stdout.write('x' * {MAX_OUTPUT_BYTES + 1000})\n",
)
runner.run(window, command, results.append)
assert wait_until(lambda: bool(results), timeout=5)
assert not results[0].success
assert "1 MiB" in results[0].message
assert len(results[0].stdout.encode("utf-8")) <= MAX_OUTPUT_BYTES

# Explicit cancellation is distinct from a timeout.
app = FakeApp()
runner = PluginRunner(app)
results = []
command = make_command(root, "import time; time.sleep(10)\n", timeout=30)
job_id = runner.run(window, command, results.append)
assert job_id is not None
job_id_value = job_id
GLib.timeout_add(100, lambda: (runner.cancel(job_id_value), False)[1])
assert wait_until(lambda: bool(results), timeout=4)
assert not results[0].success
assert "cancelled" in results[0].message

# Spawn failures are delivered asynchronously.
app = FakeApp()
runner = PluginRunner(app)
results = []
command = make_command(
    root,
    "print('unused')\n",
    argv=("./does-not-exist",),
)
runner.run(window, command, results.append)
assert wait_until(lambda: bool(results))
assert not results[0].success
assert "Could not start" in results[0].message

# PATH gets the user bin directory appended (issue #4): the Flatpak sandbox
# PATH omits ~/.local/bin, hiding per-user installs runnable via home access.
fake_home = root / "fake-home"
user_bin = fake_home / ".local" / "bin"
user_bin.mkdir(parents=True)
saved_path_env = {
    name: os.environ.get(name) for name in ("HOME", "PATH", "XDG_BIN_HOME")
}
os.environ["HOME"] = str(fake_home)
os.environ["PATH"] = "/usr/bin:/bin"
os.environ.pop("XDG_BIN_HOME", None)
try:
    app = FakeApp()
    runner = PluginRunner(app)
    results = []
    command = make_command(
        root, "import os; print(os.environ['PATH'])\n"
    )
    runner.run(window, command, results.append)
    assert wait_until(lambda: bool(results)), "PATH callback did not arrive"
    assert results[0].success, results[0].message
    assert (
        results[0].stdout.strip() == f"/usr/bin:/bin:{user_bin}"
    ), results[0].stdout

    # Already present: appended PATH is not duplicated.
    os.environ["PATH"] = f"/usr/bin:{user_bin}:/bin"
    results.clear()
    runner.run(window, command, results.append)
    assert wait_until(lambda: bool(results)), "PATH callback did not arrive"
    assert results[0].success, results[0].message
    assert (
        results[0].stdout.strip() == f"/usr/bin:{user_bin}:/bin"
    ), results[0].stdout
finally:
    for name, value in saved_path_env.items():
        if value is None:
            os.environ.pop(name, None)
        else:
            os.environ[name] = value

print("ok: plugin runner")