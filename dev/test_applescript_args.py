#!/usr/bin/env python3
"""
Text from a file name, a page or a model reaches AppleScript as an argument,
never as source.

Such text used to be written into the script handed to `osascript -e`, where
a double quote in it closed the string and the rest ran as AppleScript. The
payloads here are harmless: run, each would create an empty file in a
temporary directory.

What each group shows:

- Recorded command lines (`subprocess.run` stubbed, so nothing runs): at every
  call site the script is the module's constant and the payload is an argument
  after `--`. On the code as it was, the OCR picker and the notifications
  fail with the payload in the script source, as does the shell-script group.
  The Chrome test fails there only for want of the constant: that code
  escaped the URL by hand, and no payload tried here got through it.
- The real `osascript`, on a script that only returns its argument: the
  payload comes back verbatim and its file is not created. The same payload
  written into the source, or passed without `--`, does create the file, so
  the payload is live and the first result is not vacuous. Each recorded
  command line is also replayed this way, its script swapped for the
  returning one.
- The Quick Action's shell script, under zsh with stand-ins for Python and
  `osascript` first on PATH: both alerts.

The scripts that need only Standard Additions are compiled with `osacompile`,
which checks their syntax without running them. The two Chrome scripts are
not: compiling them needs Chrome's dictionary.

Not covered: that the dialogs, the notifications and the Chrome tab behave as
before. No dialog is opened and no notification posted, so that needs a
person at the screen.

Two tests pass on the code as it was too: the control, which runs no project
code, and the one for notifications switched off.

Constructed fixtures. The groups that run `osascript`, `osacompile` or zsh are
skipped where those are missing.

    python3 dev/test_applescript_args.py
"""

from __future__ import annotations

import shutil
import subprocess
import sys
import tempfile
from contextlib import contextmanager
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))

import biblio_agent  # noqa: E402
import web_source  # noqa: E402

# Returns its first argument and does nothing else.
ECHO = "on run argv\nreturn item 1 of argv\nend run"

EXAMPLE = ROOT / "automator" / "script.sh.example"
LOCAL = ROOT / "automator" / "script.sh"

_real_run = subprocess.run


def quote_payload(marker):
    """Closes a string literal, runs a shell command, reopens the literal."""
    return f'" & (do shell script "touch \'{marker}\'") & "'


def dash_payload(marker):
    """Read by osascript as a further `-e` line unless it follows `--`. A
    property's initial value is evaluated when the script is compiled."""
    return f'-eproperty p : (do shell script "touch \'{marker}\'")'


@contextmanager
def _marker():
    """A path in a fresh temporary directory; the file must not appear."""
    with tempfile.TemporaryDirectory(prefix="osa-args-") as d:
        yield Path(d) / "payload-ran"


@contextmanager
def _recorded(stdout=""):
    """Stub subprocess.run; yields the list of command lines it was given.
    `stdout` is one reply, or a list of them, one per call."""
    calls = []
    replies = list(stdout) if isinstance(stdout, list) else None

    def fake_run(argv, **kw):
        calls.append(list(argv))
        out = replies.pop(0) if replies else ("" if replies is not None else stdout)
        return subprocess.CompletedProcess(argv, 0, stdout=out, stderr="")

    subprocess.run = fake_run
    try:
        yield calls
    finally:
        subprocess.run = _real_run


def _agent():
    agent = biblio_agent.BiblioAgent.__new__(biblio_agent.BiblioAgent)
    agent.config = {"interface": {"notifications": True},
                    "failed_bib_file": "/nonexistent/failed.bib"}
    return agent


def _have(tool):
    return shutil.which(tool) is not None


def _assert_argument(argv, owner, constant, payload, where):
    """`argv` runs the script that `owner` holds under the name `constant`,
    with `payload` after `--`. The constant is looked up last, so that code
    which writes the payload into the source fails for that reason."""
    assert argv[:2] == ["osascript", "-e"], (where, argv[:2])
    assert payload not in argv[2], f"{where}: the payload is in the script source"
    assert argv[2] == getattr(owner, constant), f"{where}: not {constant}:\n{argv[2]}"
    assert argv[3] == "--", f"{where}: no `--` before the arguments: {argv[3:]}"
    assert any(payload in a for a in argv[4:]), f"{where}: the payload is not an argument"


def _replay(argv, marker, where):
    """Run a recorded command line through the real osascript with its script
    swapped for ECHO: the arguments, as the call site built them, do nothing."""
    if not _have("osascript"):
        return
    out = _real_run(["osascript", "-e", ECHO] + argv[3:], capture_output=True, text=True,
                    timeout=30)
    assert out.returncode == 0, (where, out.stderr)
    assert out.stdout.rstrip("\n") == argv[4], (where, out.stdout)
    assert not marker.exists(), f"{where}: the payload ran"


def _compiles(lines, where):
    """osacompile accepts the script (one `-e` per element of `lines`)."""
    if not _have("osacompile"):
        return
    with tempfile.TemporaryDirectory(prefix="osa-compile-") as d:
        cmd = ["osacompile", "-o", str(Path(d) / "s.scpt")]
        for line in lines:
            cmd += ["-e", line]
        out = _real_run(cmd, capture_output=True, text=True, timeout=60)
        assert out.returncode == 0, f"{where} does not compile: {out.stderr.strip()}"


# --- the command line itself ------------------------------------------------

def test_argv_puts_arguments_after_a_double_dash():
    assert web_source.osascript_argv("S") == ["osascript", "-e", "S"]
    assert web_source.osascript_argv("S", "a", 7) == ["osascript", "-e", "S", "--", "a", "7"]
    assert web_source.osascript_argv("S", "") == ["osascript", "-e", "S", "--", ""]


def test_real_osascript_returns_the_payload_and_does_not_run_it():
    if not _have("osascript"):
        print("    (skipped: osascript not found)")
        return
    for make in (quote_payload, dash_payload):
        with _marker() as marker:
            payload = make(marker)
            status, text = web_source._osascript(ECHO, payload)
            assert (status, text) == (web_source.OSA_OK, payload), (status, text)
            assert not marker.exists(), f"{make.__name__} ran"


def test_the_payloads_are_live_when_misused():
    # The control for the test above: written into the source, or passed
    # without `--`, each payload does create its file.
    if not _have("osascript"):
        print("    (skipped: osascript not found)")
        return
    with _marker() as marker:
        _real_run(["osascript", "-e", f'return "{quote_payload(marker)}"'],
                  capture_output=True, text=True, timeout=30)
        assert marker.exists(), "the quote payload did nothing even when interpolated"
    with _marker() as marker:
        _real_run(["osascript", "-e", ECHO, dash_payload(marker)],
                  capture_output=True, text=True, timeout=30)
        assert marker.exists(), "the -e payload did nothing even without `--`"


# --- biblio_agent: the OCR picker and the notifications ---------------------

def test_ocr_language_prompt_is_an_argument():
    agent = _agent()
    for make in (quote_payload, dash_payload):
        with _marker() as marker:
            name = make(marker) + ".pdf"
            with _recorded(stdout="Greek\n") as calls:
                assert agent._ask_ocr_language(name) == "ell"
            (argv,) = calls
            _assert_argument(argv, agent, "OCR_LANGUAGE_SCRIPT", name, "_ask_ocr_language")
            assert argv[4] == f"Select OCR language for: {name}"
            assert argv[5:] == [n for n, _ in biblio_agent.OCR_LANGUAGES]
            _replay(argv, marker, "_ask_ocr_language")


def test_notifications_take_their_text_as_arguments():
    agent = _agent()
    cases = [
        ("notify_progress", lambda p: agent.notify_progress(f"[1/2] {p}"),
         "NOTIFY_SCRIPT"),
        ("notify_progress with subtitle",
         lambda p: agent.notify_progress(p, subtitle="Extracting bibliography"),
         "NOTIFY_SUBTITLE_SCRIPT"),
        ("notify_progress, payload as subtitle",
         lambda p: agent.notify_progress("Done", subtitle=p),
         "NOTIFY_SUBTITLE_SCRIPT"),
        ("notify_incomplete, file name", lambda p: agent.notify_incomplete(p, ["date"]),
         "NOTIFY_INCOMPLETE_SCRIPT"),
        ("notify_incomplete, field name", lambda p: agent.notify_incomplete("a.pdf", [p]),
         "NOTIFY_INCOMPLETE_SCRIPT"),
        ("notify_failure, file name", lambda p: agent.notify_failure(p, "unbalanced"),
         "NOTIFY_FAILURE_SCRIPT"),
        ("notify_failure, error", lambda p: agent.notify_failure("a.pdf", p),
         "NOTIFY_FAILURE_SCRIPT"),
    ]
    for where, call, constant in cases:
        for make in (quote_payload, dash_payload):
            with _marker() as marker:
                payload = make(marker)
                with _recorded() as calls:
                    call(payload)
                (argv,) = calls
                _assert_argument(argv, agent, constant, payload, where)
                _replay(argv, marker, where)


def test_notification_wording_is_unchanged():
    agent = _agent()
    with _recorded() as calls:
        agent.notify_progress("[1/2] a.pdf", subtitle="Extracting bibliography")
        agent.notify_progress("Processing 2 files…")
        agent.notify_incomplete("a.pdf", ["date", "publisher"])
        agent.notify_failure("a.pdf", "unbalanced braces")
    assert [c[4:] for c in calls] == [
        ["[1/2] a.pdf", "Extracting bibliography"],
        ["Processing 2 files…"],
        ["a.pdf: saved but missing date, publisher."],
        ["Brace validation failed for a.pdf: unbalanced braces. "
         "Entry saved to /nonexistent/failed.bib."],
    ], calls
    for script in (agent.NOTIFY_SCRIPT, agent.NOTIFY_SUBTITLE_SCRIPT,
                   agent.NOTIFY_INCOMPLETE_SCRIPT, agent.NOTIFY_FAILURE_SCRIPT):
        assert 'with title "Ostracon AI"' in script
    assert 'subtitle "Incomplete Entry" sound name "Basso"' in agent.NOTIFY_INCOMPLETE_SCRIPT
    assert 'subtitle "Validation Failed" sound name "Basso"' in agent.NOTIFY_FAILURE_SCRIPT


def test_notifications_off_runs_nothing():
    agent = _agent()
    agent.config["interface"]["notifications"] = False
    with _recorded() as calls:
        agent.notify_progress("x")
        agent.notify_incomplete("a.pdf", ["date"])
        agent.notify_failure("a.pdf", "e")
    assert calls == []


def test_standard_additions_scripts_compile():
    if not _have("osacompile"):
        print("    (skipped: osacompile not found)")
        return
    agent = _agent()
    for name in ("OCR_LANGUAGE_SCRIPT", "NOTIFY_SCRIPT", "NOTIFY_SUBTITLE_SCRIPT",
                 "NOTIFY_INCOMPLETE_SCRIPT", "NOTIFY_FAILURE_SCRIPT"):
        _compiles([getattr(agent, name)], name)


# --- web_source: the tab Chrome is asked to open ----------------------------

def test_chrome_url_and_tab_id_are_arguments():
    for make in (quote_payload, dash_payload):
        with _marker() as marker:
            payload = make(marker)
            url = "https://example.org/a?q=" + payload
            t = [0.0]
            with _recorded(stdout=["42\n", "false|A Study\n"]) as calls:
                tab, detail = web_source.open_in_chrome(
                    url, sleep=lambda s: t.__setitem__(0, t[0] + s), clock=lambda: t[0])
            opened, asked = calls
            _assert_argument(opened, web_source, "_OPEN_TAB_SCRIPT", payload, "open_in_chrome")
            assert (tab, detail) == ("42", "loaded: A Study"), (tab, detail)
            assert opened[4:] == [url], "the URL is not handed over as written"
            assert asked == ["osascript", "-e", web_source._TAB_STATE_SCRIPT, "--", "42"], asked
            _replay(opened, marker, "open_in_chrome")

            # Whatever the first script printed is the tab id the second gets.
            t = [0.0]
            with _recorded(stdout=[payload + "\n", "false|A Study\n"]) as calls:
                web_source.open_in_chrome(
                    "https://example.org/", sleep=lambda s: t.__setitem__(0, t[0] + s),
                    clock=lambda: t[0])
            _assert_argument(calls[1], web_source, "_TAB_STATE_SCRIPT", payload, "tab state")
            _replay(calls[1], marker, "tab state")


# --- the Quick Action's shell script ----------------------------------------

_FAKE_PYTHON = """#!/bin/sh
# Stands in for $PYTHON: prints the payload and fails where the test says so.
case "$1" in
    dev/test_setup.py) [ -f "$FAKE_DIR/preflight-fails" ] || exit 0 ;;
esac
cat "$FAKE_DIR/payload"
exit 1
"""

_FAKE_OSASCRIPT = """#!/bin/sh
# Stands in for osascript: records its arguments, NUL-separated; opens nothing.
for a in "$@"; do printf '%s\\0' "$a"; done >> "$FAKE_DIR/osascript-args"
"""


def _run_quick_action(payload, preflight_fails):
    """The arguments the example script hands to `osascript`, as a list, when
    the program it runs prints `payload` and fails."""
    with tempfile.TemporaryDirectory(prefix="quick-action-") as d:
        fake = Path(d)
        (fake / "bin").mkdir()
        for name, body in (("python", _FAKE_PYTHON), ("bin/osascript", _FAKE_OSASCRIPT)):
            (fake / name).write_text(body)
            (fake / name).chmod(0o755)
        (fake / "payload").write_text(payload)
        if preflight_fails:
            (fake / "preflight-fails").touch()
        lines = EXAMPLE.read_text(encoding="utf-8").splitlines(keepends=True)
        assert lines[0].startswith("PYTHON=") and lines[1].startswith("WORKDIR="), lines[:2]
        lines[0] = f'PYTHON="{fake}/python"\n'
        lines[1] = f'WORKDIR="{fake}"\n'
        (fake / "script.sh").write_text("".join(lines), encoding="utf-8")
        _real_run(["/bin/zsh", "-f", str(fake / "script.sh"), "a.pdf"],
                  env={"PATH": f"{fake}/bin:/usr/bin:/bin", "FAKE_DIR": str(fake)},
                  capture_output=True, text=True, timeout=60)
        recorded = fake / "osascript-args"
        assert recorded.exists(), "the script never called osascript"
        return recorded.read_text(encoding="utf-8").split("\0")[:-1]


def test_quick_action_alerts_take_their_text_as_an_argument():
    if not Path("/bin/zsh").exists():
        print("    (skipped: /bin/zsh not found)")
        return
    for preflight_fails, title in ((True, "Ostracon AI - Setup Problem"),
                                   (False, "Bibliography Extraction Failed")):
        for make in (quote_payload, dash_payload):
            with _marker() as marker:
                payload = make(marker)
                if make is quote_payload:   # the other must begin the argument
                    payload = "Error: could not read " + payload + "\nsecond line"
                argv = _run_quick_action(payload, preflight_fails)
                where = f"script.sh.example, {title!r}"
                cut = argv.index("--") if "--" in argv else len(argv)
                source, arguments = argv[:cut], argv[cut + 1:]
                assert not any(marker.name in part for part in source), \
                    f"{where}: the payload is in the script source"
                assert arguments == [payload], f"{where}: {arguments}"
                assert set(source[0::2]) == {"-e"}, f"{where}: {source}"
                script = source[1::2]
                assert script == [
                    "on run argv",
                    f'display alert "{title}" message (item 1 of argv) as critical',
                    "end run"], f"{where}: {script}"
                _replay(["osascript", "-e", "", "--"] + arguments, marker, where)
                _compiles(script, where)


def test_local_script_is_the_example_with_two_lines_set():
    # automator/script.sh is copied by hand and ignored by git, so a fix to
    # the example does not reach it; the installed Quick Action holds a third
    # copy, rebuilt from this one by ./install.
    if not LOCAL.exists():
        print("    (skipped: no automator/script.sh)")
        return
    local = LOCAL.read_text(encoding="utf-8").splitlines()[2:]
    example = EXAMPLE.read_text(encoding="utf-8").splitlines()[2:]
    assert local == example, (
        "automator/script.sh differs from script.sh.example below its PYTHON and WORKDIR "
        "lines: copy the example again, set the two lines, and run ./install")


if __name__ == "__main__":
    tests = [v for k, v in globals().items() if k.startswith("test_")]
    for t in tests:
        t()
        print(f"ok  {t.__name__}")
    print(f"{len(tests)} passed")
