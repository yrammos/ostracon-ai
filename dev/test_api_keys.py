#!/usr/bin/env python3
"""
Self-test for api_keys.py: which source an API key comes from, and what a
failing key command is allowed to say. Also that the other self-tests fetch no
key at all, and that test_setup.py's exit code reports a failed check.

The commands are this interpreter running a one-line script, so the test
needs no helper on PATH and touches no keychain. Constructed fixtures: never
reads config.yaml, no network, no API call.

    python3 dev/test_api_keys.py
"""

from __future__ import annotations

import io
import json
import os
import re
import shlex
import sys
import tempfile
from contextlib import redirect_stdout
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))

import api_keys  # noqa: E402

FAKE = "sk-ant-test-0000"


def _printing(text, stderr="", code=0):
    """A key command printing text, as a string for *_api_key_command."""
    script = (f"import sys; sys.stdout.write({text!r}); "
              f"sys.stderr.write({stderr!r}); sys.exit({code})")
    return shlex.join([sys.executable, "-c", script])


def _raises(config, environ=None):
    try:
        api_keys.resolve_api_keys(config, environ or {})
    except ValueError as e:
        return str(e)
    raise AssertionError("no ValueError raised")


def test_plaintext_wins_over_env_and_command():
    config = {"anthropic_api_key": FAKE,
              "anthropic_api_key_command": _printing("from-command\n")}
    api_keys.resolve_api_keys(config, {"ANTHROPIC_API_KEY": "from-env"})
    assert config["anthropic_api_key"] == FAKE
    return True


def test_placeholder_counts_as_unset():
    for placeholder in ("YOUR_API_KEY_HERE", "sk-ant-api03-REPLACE_WITH_YOUR_KEY"):
        config = {"anthropic_api_key": placeholder}
        api_keys.resolve_api_keys(config, {"ANTHROPIC_API_KEY": "from-env"})
        assert config["anthropic_api_key"] == "from-env", placeholder
    return True


def test_env_wins_over_command():
    config = {"anthropic_api_key_command": _printing("from-command\n")}
    api_keys.resolve_api_keys(config, {"ANTHROPIC_API_KEY": "from-env"})
    assert config["anthropic_api_key"] == "from-env"
    return True


def test_env_is_not_read_for_scrapingdog():
    config = {}
    api_keys.resolve_api_keys(config, {"SCRAPINGDOG_API_KEY": "x", "ANTHROPIC_API_KEY": "y"})
    assert config["scrapingdog_api_key"] is None
    return True


def test_command_supplies_first_line_stripped():
    config = {"anthropic_api_key_command": _printing(f"  {FAKE}  \nsecond line\n"),
              "scrapingdog_api_key_command": _printing("dog-key\n")}
    api_keys.resolve_api_keys(config, {})
    assert config["anthropic_api_key"] == FAKE
    assert config["scrapingdog_api_key"] == "dog-key"
    return True


def test_nothing_configured_leaves_keys_unset():
    config = {"scrapingdog_api_key": ""}
    api_keys.resolve_api_keys(config, {})
    assert config["anthropic_api_key"] is None
    assert config["scrapingdog_api_key"] is None
    return True


def test_failure_names_command_and_stderr_but_not_stdout():
    # Stdout is assembled at run time, so it cannot leak via the command text.
    script = ("import sys; sys.stdout.write('LEAK' * 2); "
              "sys.stderr.write('item not found\\nmore detail\\n'); sys.exit(44)")
    command = shlex.join([sys.executable, "-c", script])
    msg = _raises({"anthropic_api_key_command": command})
    assert "LEAKLEAK" not in msg, msg
    assert "anthropic_api_key_command" in msg and command in msg, msg
    reason = msg.rsplit("failed: ", 1)[1]
    assert reason == "exit 44: item not found", msg
    return True


def test_empty_output_fails():
    msg = _raises({"anthropic_api_key_command": _printing("\n", stderr="locked\n")})
    assert "printed nothing (locked)" in msg, msg
    return True


def test_missing_executable_fails():
    msg = _raises({"scrapingdog_api_key_command": "/nonexistent/secret dog"})
    assert "scrapingdog_api_key_command" in msg and "not found" in msg, msg
    return True


def test_timeout_fails():
    saved = api_keys.COMMAND_TIMEOUT
    api_keys.COMMAND_TIMEOUT = 0.5
    try:
        script = "import time; time.sleep(5)"
        msg = _raises({"anthropic_api_key_command": shlex.join([sys.executable, "-c", script])})
    finally:
        api_keys.COMMAND_TIMEOUT = saved
    assert "no answer within" in msg, msg
    return True


def test_tilde_in_first_word_is_expanded():
    with tempfile.TemporaryDirectory() as home:
        helper = Path(home) / "bin" / "helper"
        helper.parent.mkdir()
        helper.write_text(f"#!{sys.executable}\nimport sys; print('key-for-' + sys.argv[1])\n")
        helper.chmod(0o755)
        saved = os.environ.get("HOME")
        os.environ["HOME"] = home
        try:
            config = {"anthropic_api_key_command": "~/bin/helper ~/name"}
            api_keys.resolve_api_keys(config, {})
        finally:
            os.environ["HOME"] = saved
    # Only the program is expanded; arguments reach it verbatim, as no shell runs.
    assert config["anthropic_api_key"] == "key-for-~/name", config["anthropic_api_key"]
    return True


def test_offline_agent_runs_no_key_command():
    import offline_agent
    names = ("anthropic", "scrapingdog", "gemini")
    with tempfile.TemporaryDirectory() as td:
        commands = {}
        for name in names:
            script = f"open({str(Path(td) / name)!r}, 'w').close(); print('a-key')"
            commands[f"{name}_api_key_command"] = shlex.join([sys.executable, "-c", script])
        config = Path(td) / "config.yaml"
        config.write_text("".join(f"{k}: {json.dumps(v)}\n" for k, v in commands.items()), encoding="utf-8")

        def ran():
            return [n for n in names if (Path(td) / n).exists()]

        agent = offline_agent.offline_agent(config)
        assert ran() == [], ran()
        assert agent.config["anthropic_api_key"] == offline_agent.PLACEHOLDER
        assert agent.config["scrapingdog_api_key"] is None and agent.config["gemini_api_key"] is None
        # The control: read the ordinary way, the same file runs all three.
        offline_agent.biblio_agent.BiblioAgent.load_config(agent, config)
        assert ran() == list(names), ran()
    return True


def test_self_tests_build_their_agent_offline():
    direct = [p.name for p in sorted(Path(__file__).resolve().parent.glob("test_*.py"))
              if re.search(r"BiblioAgent\(", p.read_text(encoding="utf-8"))]
    assert not direct, f"use offline_agent() instead of BiblioAgent in {', '.join(direct)}"
    return True


def test_setup_check_exit_code():
    import test_setup
    fatal = ("test_imports", "test_config", "test_project_files", "test_documentation",
             "test_citekeys_named_in_guidelines")
    optional = ("test_ocr", "test_pdf_folder")

    def status(failing=None):
        checks = {name: mock.Mock(return_value=name != failing) for name in fatal + optional}
        with mock.patch.multiple(test_setup, **checks), redirect_stdout(io.StringIO()):
            return test_setup.main()

    got = {name: status(name) for name in (None,) + fatal + optional}
    want = {None: 0, **dict.fromkeys(fatal, 1), **dict.fromkeys(optional, 0)}
    assert got == want, got
    return True


TESTS = [
    test_plaintext_wins_over_env_and_command,
    test_placeholder_counts_as_unset,
    test_env_wins_over_command,
    test_env_is_not_read_for_scrapingdog,
    test_command_supplies_first_line_stripped,
    test_nothing_configured_leaves_keys_unset,
    test_failure_names_command_and_stderr_but_not_stdout,
    test_empty_output_fails,
    test_missing_executable_fails,
    test_timeout_fails,
    test_tilde_in_first_word_is_expanded,
    test_offline_agent_runs_no_key_command,
    test_self_tests_build_their_agent_offline,
    test_setup_check_exit_code,
]


def main():
    failures = []
    for test in TESTS:
        try:
            assert test() is True
            print(f"  ✓ {test.__name__}")
        except Exception as e:
            failures.append((test.__name__, e))
            print(f"  ✗ {test.__name__}: {e}")

    print()
    if failures:
        print(f"{len(failures)}/{len(TESTS)} test(s) failed.")
        return 1
    print(f"All {len(TESTS)} api_keys self-tests passed.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
