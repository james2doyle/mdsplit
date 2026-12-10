"""Two-process tests for the shipped example plugins (no API key/network)."""

import json
import os
import runpy
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path

SOURCE_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
RESOURCE = os.environ.get("APP_RESOURCE")

if not RESOURCE or not os.path.exists(RESOURCE):
    print("SKIP: APP_RESOURCE is not set")
    sys.exit(77)

sys.path.insert(0, SOURCE_ROOT)

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Gdk", "4.0")
gi.require_version("Adw", "1")
gi.require_version("Gio", "2.0")
gi.require_version("GLib", "2.0")
from gi.repository import Adw, Gdk, Gio, GLib, Gtk

if not Gtk.init_check() or Gdk.Display.get_default() is None:
    print("SKIP: no display available")
    sys.exit(77)

Adw.init()
resource = Gio.Resource.load(RESOURCE)
resource._register()
os.environ.setdefault(
    "MD_SPLIT_STATE_DIR",
    os.path.join(tempfile.gettempdir(), f"md-split-plugin-examples-{os.getpid()}"),
)

from src import APP_ID
from src.main import MdSplitApplication
from src.plugin_dbus import PLUGIN_INTERFACE_NAME, PLUGIN_OBJECT_PATH

EXAMPLES = Path(SOURCE_ROOT) / "examples" / "plugins"
app = MdSplitApplication("test")
app_connection = None
errors: list[BaseException] = []


def call(method, parameters=None):
    assert app_connection is not None
    return app_connection.call_sync(
        APP_ID,
        PLUGIN_OBJECT_PATH,
        PLUGIN_INTERFACE_NAME,
        method,
        parameters,
        None,
        Gio.DBusCallFlags.NONE,
        -1,
        None,
    )[0]


def on_main(callback, *args):
    done = threading.Event()
    result = []

    def run():
        result.append(callback(*args))
        done.set()
        return False

    GLib.idle_add(run)
    assert done.wait(timeout=5)
    return result[0]


def run_script(script, invocation_id):
    env = os.environ.copy()
    env.update(
        {
            "MD_SPLIT_BUS_NAME": APP_ID,
            "MD_SPLIT_OBJECT_PATH": PLUGIN_OBJECT_PATH,
            "MD_SPLIT_INVOCATION_ID": invocation_id,
        }
    )
    return subprocess.run(
        [sys.executable, str(script)],
        env=env,
        capture_output=True,
        text=True,
        timeout=30,
    )


def run_checks():
    try:
        _run_checks()
    except BaseException as error:  # noqa: BLE001 - propagate from app thread
        errors.append(error)
        app.quit()


def _run_checks():
    window = app.props.active_window
    assert window is not None
    window_id = window.agent_window_id

    def setup_format():
        window.set_text("#  Hello  \n\nworld")
        window.set_view_mode("source", persist=False)
        window._buffer.select_range(
            window._buffer.get_start_iter(),
            window._buffer.get_end_iter(),
        )

    def wait_for_text(expected):
        for _attempt in range(60):
            if on_main(window.get_text) == expected:
                return True
            time.sleep(0.05)
        return False

    def run_example(setup, output, script, expected):
        # Deferred first-frame work (language/spell attach, plugin load)
        # can still land on the main loop while a script subprocess runs
        # and disturb the pinned revision or selection. Re-pin from a
        # fresh setup instead of asserting on the first disturbed attempt.
        last = None
        for _attempt in range(5):
            on_main(setup)
            begun = call(
                "BeginInvocation",
                GLib.Variant("(sss)", (window_id, "selection", output)),
            )
            result = run_script(EXAMPLES / script, begun["invocation_id"])
            if result.returncode == 0 and wait_for_text(expected):
                return
            last = (result.returncode, result.stderr, on_main(window.get_text))
        assert False, f"{script} did not produce expected text: {last!r} != {expected!r}"

    run_example(
        setup_format,
        "replace-selection",
        "format-selection/format_selection.py",
        "# Hello\n\nworld",
    )
    assert window.view_mode == "source"

    def setup_summary():
        window.set_text("hello one two three")
        start = window._buffer.get_iter_at_offset(6)
        end = window._buffer.get_iter_at_offset(19)
        window._buffer.select_range(start, end)

    run_example(
        setup_summary,
        "insert-after-selection",
        "summarize/summarize.py",
        "hello one two three\n\n**Summary:** one two three",
    )

    # A script using its invocation's old revision cannot overwrite newer text.
    def setup_stale():
        window.set_text("hello world")
        start = window._buffer.get_iter_at_offset(6)
        end = window._buffer.get_iter_at_offset(11)
        window._buffer.select_range(start, end)

    on_main(setup_stale)
    stale = call(
        "BeginInvocation",
        GLib.Variant("(sss)", (window_id, "selection", "replace-selection")),
    )
    on_main(window.set_text, "hello brave world")
    stale_result = run_script(
        EXAMPLES / "format-selection" / "format_selection.py",
        stale["invocation_id"],
    )
    assert stale_result.returncode != 0
    assert on_main(window.get_text) == "hello brave world"

    # The LLM example's dry run needs neither a key nor network.
    dry_run = subprocess.run(
        [sys.executable, str(EXAMPLES / "llm-openai" / "llm_openai.py"), "--dry-run"],
        capture_output=True,
        text=True,
        timeout=10,
        env={key: value for key, value in os.environ.items() if key != "OPENAI_API_KEY"},
    )
    assert dry_run.returncode == 0, dry_run.stderr
    payload = json.loads(dry_run.stdout)
    assert payload["model"]
    assert payload["messages"][1]["content"] == "<selected text>"

    # The response file is private, Markdown-suffixed, and newline-terminated.
    namespace = runpy.run_path(
        str(EXAMPLES / "llm-openai" / "llm_openai.py")
    )
    response_path = Path(namespace["write_response"]("# Summary\n"))
    try:
        assert response_path.suffix == ".md"
        assert response_path.parent == Path(
            namespace["response_directory"]()
        )
        assert response_path.parent.is_relative_to(Path.home())
        assert response_path.read_text(encoding="utf-8") == "# Summary\n"
        assert response_path.stat().st_mode & 0o777 == 0o600
    finally:
        response_path.unlink(missing_ok=True)
    app.quit()


def start():
    global app_connection
    app_connection = app.get_dbus_connection()
    threading.Thread(target=run_checks, daemon=True).start()


try:
    app.settings.set_boolean("restore-session", False)
    app.settings.set_boolean("load-demo-on-startup", False)
    app.hold()
    GLib.idle_add(start)
    app.run([])
finally:
    if errors:
        raise errors[0]
print("ok: plugin examples", flush=True)
os._exit(0)