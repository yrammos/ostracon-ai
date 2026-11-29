#!/usr/bin/env python3
"""Self-tests for the progress window's wait for Start, without drawing a
window: it lasts until Start or close, with no timeout. The button itself is
GUI and is not exercised here; the tests set its event the way the delegate
does."""
from __future__ import annotations

import sys
import threading
import time
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))

import progress_window as pw  # noqa: E402


def _bare_window():
    """A ProgressWindow with its events and no AppKit views."""
    win = pw.ProgressWindow.__new__(pw.ProgressWindow)
    win._start_event = threading.Event()
    win._cancel_event = threading.Event()
    win._start_button = None
    win.headers = []
    win._set_header = win.headers.append
    return win


def _wait(win):
    with mock.patch.object(pw, "_on_main", lambda block: None):
        return win.wait_to_start()


def test_waits_until_start_with_no_timeout():
    win = _bare_window()
    threading.Timer(6.0, win._start_event.set).start()
    t0 = time.monotonic()
    assert _wait(win) is True
    assert time.monotonic() - t0 >= 5.9  # past the old 5-second default
    assert "press Start" in win.headers[-1]


def test_start_already_pressed_returns_at_once():
    win = _bare_window()
    win._start_event.set()
    t0 = time.monotonic()
    assert _wait(win) is True and time.monotonic() - t0 < 0.2


def test_closing_the_window_returns_false():
    win = _bare_window()
    threading.Timer(0.5, win._cancel_event.set).start()
    assert _wait(win) is False


if __name__ == "__main__":
    tests = [v for k, v in sorted(globals().items()) if k.startswith("test_")]
    failed = 0
    for t in tests:
        try:
            t()
        except Exception as e:  # noqa: BLE001
            failed += 1
            print(f"  ✗ {t.__name__}: {e!r}")
    print(f"{failed}/{len(tests)} test(s) failed." if failed else f"All {len(tests)} progress-window self-tests passed.")
    sys.exit(1 if failed else 0)
