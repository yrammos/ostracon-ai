#!/usr/bin/env python3
"""
The cite key an entry carries into BibDesk's `import` (#136).

BibDesk answers a key already in the document with a modal "Duplicate Cite
Key" alert and blocks the import until someone clicks OK, so the save timed
out. Each entry now goes in under a unique throwaway key, which the import
script replaces with BibDesk's generated one.

Constructed fixtures; osascript is stubbed, so nothing reaches BibDesk. The
alert itself was observed against a running BibDesk with a scratch .bib file
(see #136); these tests only pin what the script is handed.

The save_error tests pin what a failed save reports (#138): the reason, in
one line, rather than "save failed" alone or a timeout quoting the script.

    python3 dev/test_bibdesk_import.py
"""

from __future__ import annotations

import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))

import biblio_agent  # noqa: E402
from offline_agent import offline_agent  # noqa: E402

ENTRY = """@article{Jeong2019,
\tAuthor = {Jeong, Dasaem and Kwon, Taegyun},
\tDate = {2019},
\tNote = {see also {Jeong2019}, @misc{x,}},
\tTitle = {VirtuosoNet}}
"""


def _key(entry):
    return re.match(r"@\w+\{([^,]*),", entry).group(1)


def test_key_is_replaced_and_nothing_else():
    out = biblio_agent.with_pending_key(ENTRY)
    assert _key(out).startswith("OstraconPending"), out
    assert out.split("\n", 1)[1] == ENTRY.split("\n", 1)[1]


def test_each_key_is_unique():
    keys = {_key(biblio_agent.with_pending_key(ENTRY)) for _ in range(50)}
    assert len(keys) == 50


def test_spaced_key_is_replaced():
    out = biblio_agent.with_pending_key("@book{ Bleij2025 ,\n\tTitle = {T}}\n")
    assert out.startswith("@book{OstraconPending"), out
    assert "Bleij2025" not in out


def test_import_gets_the_pending_key_then_the_generated_one():
    seen = {}

    def fake_run(args, **kw):
        script = args[-1]
        tmp = re.search(r'from POSIX file "([^"]+)"', script).group(1)
        seen["imported"] = Path(tmp).read_text(encoding="utf-8")
        seen["script"] = script
        return subprocess.CompletedProcess(args, 0, stdout="ok\n", stderr="")

    agent = biblio_agent.BiblioAgent.__new__(biblio_agent.BiblioAgent)
    agent._log = lambda *a, **k: None
    real = biblio_agent.subprocess.run
    biblio_agent.subprocess.run = fake_run
    try:
        agent._save_via_bibdesk(ENTRY, "/nonexistent/staging.bib", auto_file=False)
    finally:
        biblio_agent.subprocess.run = real
    assert _key(seen["imported"]).startswith("OstraconPending")
    assert "set cite key of pub to (generated cite key of pub)" in seen["script"]


def _agent(tmp_bib, autofile):
    agent = offline_agent()
    agent.config["main_bib_file"] = str(tmp_bib)
    agent.config["autofile_bibdesk"] = autofile
    agent.config["gemini_type_check"] = False
    agent._log = lambda *a, **k: None
    return agent


def test_timeout_is_one_line():
    def fake_run(args, **kw):
        raise subprocess.TimeoutExpired(args, kw.get("timeout"))

    agent = biblio_agent.BiblioAgent.__new__(biblio_agent.BiblioAgent)
    real = biblio_agent.subprocess.run
    biblio_agent.subprocess.run = fake_run
    try:
        agent._save_via_bibdesk(ENTRY, "/nonexistent/staging.bib", auto_file=False)
    except RuntimeError as e:
        msg = str(e)
    finally:
        biblio_agent.subprocess.run = real
    assert msg == "BibDesk did not answer within 30 s (is a dialog open in BibDesk?)", msg


def test_bibdesk_failure_sets_save_error():
    import tempfile
    with tempfile.TemporaryDirectory() as d:
        agent = _agent(Path(d) / "staging.bib", autofile=True)

        def boom(*a, **k):
            raise RuntimeError("BibDesk did not answer within 30 s")
        agent._save_via_bibdesk = boom
        result = biblio_agent.ExtractionResult(entry=ENTRY)
        assert agent.save_entry(result, "x.webloc") is False
        assert agent.save_error == "BibDesk import failed: BibDesk did not answer within 30 s"


def test_rejected_entry_sets_save_error_and_success_clears_it():
    import tempfile
    with tempfile.TemporaryDirectory() as d:
        agent = _agent(Path(d) / "staging.bib", autofile=False)
        agent.save_failure = lambda *a, **k: None
        agent.notify_failure = lambda *a, **k: None
        assert agent.save_entry(biblio_agent.ExtractionResult(entry="no entry here"), "x.webloc") is False
        assert agent.save_error, "a rejected entry gave no reason"
        assert agent.save_entry(biblio_agent.ExtractionResult(entry=ENTRY), "x.webloc") is True
        assert agent.save_error is None


if __name__ == "__main__":
    tests = [v for k, v in sorted(globals().items()) if k.startswith("test_")]
    for t in tests:
        t()
        print(f"ok  {t.__name__}")
    print(f"{len(tests)} passed")
