#!/usr/bin/env python3
"""Self-tests for src/bib_render.py.

dropped_fields() runs on rendered text recorded 2026-11-03 (constructed
entries); the integration test re-renders the same entry, and holds under
both the shipped template and a user's own. It needs pdflatex, biber and
pdftotext, and is skipped without them.
"""
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))

import bib_render  # noqa: E402
import bib_validate  # noqa: E402

UNPUBLISHED = r"""@unpublished{U,
  Author = {Doe, Jane},
  Title = {A Talk on Things},
  Edition = {2},
  Volume = {3},
  Date = {2001},
  Note = {\autocap{p}aper presented at the Annual Meeting},
}"""
UNPUBLISHED_FIELDS = {"author": "Doe, Jane", "title": "A Talk on Things", "edition": "2",
                      "volume": "3", "date": "2001",
                      "note": r"\autocap{p}aper presented at the Annual Meeting"}
# Recorded: Edition and Volume never reach the page on @unpublished.
UNPUBLISHED_RENDERED = """Bibliography:
Doe, Jane. “A Talk on Things.” Paper presented at the Annual Meeting, 2001.
Full:
Jane Doe, “A Talk on Things” (paper presented at the Annual Meeting, 2001).
Short:
Doe, “A Talk on Things.”
"""

REVIEW_FIELDS = {
    "title": r"\bibstring{reviewof} \mkbibemph{Authenticities: Philosophical Reflections "
             r"on Musical Performance}, \bibstring{by} Peter Kivy",
    "date": "2012/2013",
    "pages": "132-135",
}
# Constructed from two recorded renders: Dunsby1997's bibliography line (the
# template), with Marvin2012's year range, which prints elided as 2012–13.
REVIEW_RENDERED = ("Dunsby, Jonathan. Review of Authenticities: Philosophical Reflections on "
                   "Musical Performance, by Peter Kivy. Music & Letters 78, no. 1 (2012–13): 132–135.")


def test_unprinted_fields_are_reported():
    assert bib_render.dropped_fields(UNPUBLISHED_FIELDS, UNPUBLISHED_RENDERED) == \
        ["edition", "volume"]
    return True


def test_bibstrings_and_elided_ranges_are_not_reported():
    assert bib_render.dropped_fields(REVIEW_FIELDS, REVIEW_RENDERED) == []
    return True


def test_render_integration():
    if not (bib_render.template_path().is_file() and bib_validate.available()
            and bib_validate.tool("pdftotext")):
        print("    (skipped: template or TeX tools not found)")
        return True
    rendered = bib_render.render(UNPUBLISHED, "U")
    assert bib_render.dropped_fields(UNPUBLISHED_FIELDS, rendered) == ["edition", "volume"]
    try:
        bib_render.render("@book{B,\n  Title = {A_B},\n}", "B")
    except bib_render.RenderFailed:
        return True
    raise AssertionError("an unescaped _ compiled")


def test_render_runs_tex_without_shell_escape():
    # \pdfshellescape is 0 with shell escape off, 2 under TeX Live's default
    # (restricted), 1 with it on. The template prints it; nothing is executed.
    if not (bib_validate.available() and bib_validate.tool("pdftotext")):
        print("    (skipped: TeX tools not found)")
        return True
    import os
    import tempfile
    saved = os.environ.get("OSTRACON_PREVIEW_TEMPLATE")
    with tempfile.TemporaryDirectory() as td:
        probe = Path(td) / "probe.tex"
        shipped = bib_render.SHIPPED_TEMPLATE.read_text(encoding="utf-8")
        assert shipped.count("\\begin{document}") == 1
        probe.write_text(shipped.replace(
            "\\begin{document}", "\\begin{document}\n\\noindent shellescape\\the\\pdfshellescape\\par"),
            encoding="utf-8")
        os.environ["OSTRACON_PREVIEW_TEMPLATE"] = str(probe)
        try:
            rendered = bib_render.render(UNPUBLISHED, "U")
        finally:
            if saved is None:
                os.environ.pop("OSTRACON_PREVIEW_TEMPLATE", None)
            else:
                os.environ["OSTRACON_PREVIEW_TEMPLATE"] = saved
    assert "shellescape0" in rendered, rendered[:200]
    return True


def test_template_precedence():
    import os
    import tempfile
    saved = os.environ.pop("OSTRACON_PREVIEW_TEMPLATE", None)
    try:
        with tempfile.TemporaryDirectory() as td:
            own = Path(td) / "own.tex"
            original = bib_render.USER_TEMPLATE
            bib_render.USER_TEMPLATE = own
            try:
                assert bib_render.template_path() == bib_render.SHIPPED_TEMPLATE
                assert bib_render.SHIPPED_TEMPLATE.is_file()
                own.write_text("x", encoding="utf-8")
                assert bib_render.template_path() == own
                os.environ["OSTRACON_PREVIEW_TEMPLATE"] = "/elsewhere.tex"
                assert bib_render.template_path() == Path("/elsewhere.tex")
            finally:
                bib_render.USER_TEMPLATE = original
                os.environ.pop("OSTRACON_PREVIEW_TEMPLATE", None)
    finally:
        if saved is not None:
            os.environ["OSTRACON_PREVIEW_TEMPLATE"] = saved
    return True


TESTS = [test_template_precedence,
         test_unprinted_fields_are_reported,
         test_bibstrings_and_elided_ranges_are_not_reported,
         test_render_integration,
         test_render_runs_tex_without_shell_escape]


def main():
    failures = 0
    for test in TESTS:
        try:
            assert test() is True
            print(f"  ✓ {test.__name__}")
        except Exception as e:
            failures += 1
            print(f"  ✗ {test.__name__}: {e!r}")
    print()
    print(f"{failures}/{len(TESTS)} test(s) failed." if failures
          else f"All {len(TESTS)} bib_render self-tests passed.")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
