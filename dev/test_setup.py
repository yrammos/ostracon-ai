#!/usr/bin/env python3
"""
Test script to verify the bibliographic extractor setup.
"""

import re
import subprocess
import sys
from pathlib import Path

# This script lives in dev/, so the repository root is one level up.
ROOT = Path(__file__).resolve().parent.parent

def test_imports():
    """Test if all required packages are installed.

    Table-driven and covering every line of requirements.txt: checking only a
    subset let a setup pass and then fail on the first .webloc source, since
    requests and beautifulsoup4 went unverified.
    """
    print("Testing Python package imports...")

    required = [
        ("anthropic",  "anthropic",             "Claude API client"),
        ("pypdf",      "pypdf",                 "PDF text extraction"),
        ("yaml",       "pyyaml",                "configuration"),
        ("requests",   "requests",              "fetching .webloc pages"),
        ("bs4",        "beautifulsoup4",        "parsing fetched pages"),
        ("AppKit",     "pyobjc-framework-Cocoa", "progress window, BibDesk bookmarks"),
    ]

    ok = True
    for module, package, purpose in required:
        try:
            __import__(module)
            print(f"  ✓ {package}")
        except ImportError:
            print(f"  ✗ {package} ({purpose}) - Run: pip install {package}")
            ok = False
    return ok


def test_config():
    """Test if config file exists and is valid."""
    print("\nTesting configuration...")
    
    config_path = ROOT / "config.yaml"
    if not config_path.exists():
        print("  ✗ config.yaml not found")
        print("    Create it from the template and add your API key")
        return False
    
    print("  ✓ config.yaml exists")
    
    try:
        import yaml
        with open(config_path) as f:
            config = yaml.safe_load(f)
        
        # The same resolution the run performs, so a failing key command
        # stops the batch here rather than after the progress window opens.
        sys.path.insert(0, str(ROOT / "src"))
        from api_keys import resolve_api_keys
        try:
            api_key = resolve_api_keys(config)['anthropic_api_key']
        except ValueError as e:
            print(f"  ✗ {e}")
            return False
        if not api_key:
            print("  ✗ API key not set: add anthropic_api_key_command to config.yaml")
            print("    Get your key at: https://console.anthropic.com/settings/keys")
            return False
        
        if not api_key.startswith('sk-ant-'):
            print("  ⚠  API key format looks unusual (should start with 'sk-ant-')")
        else:
            print("  ✓ API key configured")
        
    except Exception as e:
        print(f"  ✗ Error reading config: {e}")
        return False
    
    return True

def test_project_files():
    """Test if required project files exist."""
    print("\nTesting project files...")
    
    files = {
        'CLAUDE.md': 'Development guidelines',
        'prompt-context/extraction-rules.md': 'Extraction rules',
        'prompt-context/biblio-template.bib': 'Reference template',
        'prompt-context/biblatex-chicago-notes-ref.md': 'Field reference',
        'prompt-context/notes-test.bib': 'Annotated test suite (example_files)',
        'prompt-context/cms-notes-intro-guide.md': 'Entry-type guide (example_files)',
    }

    all_present = True
    for filename, description in files.items():
        path = ROOT / filename
        if path.exists():
            print(f"  ✓ {filename} ({description})")
        else:
            print(f"  ⚠  {filename} not found ({description})")
            all_present = False

    return all_present

_CITEKEY_DEF = re.compile(r"(?m)^@\w+\s*\{\s*([^,\s]+)\s*,")
_BACKTICKED = re.compile(r"`([^`\s]+)`")
# The shape of this library's own keys (Dunsby1997, Gollin2011a) and of the
# package test suite's (polakow:afterw, boxer:china).
_LIBRARY_KEY = re.compile(r"[A-Z][A-Za-z\\\"{}]*\d{4}[a-z]?")
_NOTES_TEST_KEY = re.compile(r"[a-z]+:[a-z]+")


def test_citekeys_named_in_guidelines():
    """Check that every example extraction-rules.md sends the model to actually exists.

    The template is generated (dev/build_template.py), so a citekey extraction-rules.md
    cites is present only if the generator happens to pick it. A missing one
    raises nothing: the model just doesn't find it, which is how #15/#19 went
    unseen for weeks (#35). Two rules, one per corpus:

    - a library-style key on a line that names the template must be in
      prompt-context/biblio-template.bib. Library keys on other lines are
      histories of past fixes (Rayna2014, Kretschmer2008), not claims about
      the template, and are left alone.
    - a `name:name` key must be in prompt-context/notes-test.bib.

    Not covered: a notes-test key without a colon (`batson`), which cannot be
    told from any other code span. Stating a convention inline rather than
    by citekey avoids the problem altogether.
    """
    print("\nTesting citekeys named in extraction-rules.md...")
    guidelines = ROOT / "prompt-context" / "extraction-rules.md"
    template = ROOT / "prompt-context" / "biblio-template.bib"
    notes_test = ROOT / "prompt-context" / "notes-test.bib"
    if not all(p.exists() for p in (guidelines, template, notes_test)):
        print("  ⚠  extraction-rules.md or a prompt-context file is missing; see above")
        return False
    in_template = set(_CITEKEY_DEF.findall(template.read_text(encoding="utf-8")))
    in_notes_test = set(_CITEKEY_DEF.findall(notes_test.read_text(encoding="utf-8")))

    dangling = []
    checked = set()
    for n, line in enumerate(guidelines.read_text(encoding="utf-8").splitlines(), 1):
        names_template = "template" in line.lower()
        for tok in _BACKTICKED.findall(line):
            if names_template and _LIBRARY_KEY.fullmatch(tok):
                checked.add(tok)
                if tok not in in_template:
                    dangling.append(f"extraction-rules.md:{n} `{tok}` is not in biblio-template.bib")
            elif _NOTES_TEST_KEY.fullmatch(tok):
                checked.add(tok)
                if tok not in in_notes_test:
                    dangling.append(f"extraction-rules.md:{n} `{tok}` is not in notes-test.bib")

    if dangling:
        for d in dangling:
            print(f"  ✗ {d}")
        return False
    print(f"  ✓ all {len(checked)} cited example keys exist")
    return True


def test_ocr():
    """Test if OCR is available."""
    print("\nTesting OCR capability...")
    
    import shutil
    if shutil.which("ocrmypdf"):
        print("  ✓ ocrmypdf installed (can handle scanned PDFs)")
        ok = True
    else:
        print("  ⚠  ocrmypdf not found (scanned PDFs won't be processed)")
        print("    Install with: brew install ocrmypdf")
        ok = False
    return report_ocr_engine() and ok


def report_ocr_engine():
    """Name the engine a scanned PDF would get, by the choice the run makes
    (extract_pages.choose_ocr_engine, ocrdoc's own offline setup check
    included). False only when ocr_engine is google and ocrdoc is unusable,
    or the value is invalid: auto falling back to Tesseract is a choice."""
    config = {}
    try:
        import yaml
        with open(ROOT / "config.yaml") as f:
            config = yaml.safe_load(f) or {}
    except Exception:
        pass   # test_config reports a missing or broken config.yaml
    engine = config.get("ocr_engine", "auto")
    def resolve(key):
        value = config.get(key)
        if not value:
            return None
        p = Path(value).expanduser()
        return str(p if p.is_absolute() else (ROOT / p).resolve())
    ocrdoc_path, ocrdoc_python = resolve("ocrdoc_path"), resolve("ocrdoc_python")
    try:
        sys.path.insert(0, str(ROOT / "src"))
        import extract_pages
    except ImportError as e:
        print(f"  ⚠  OCR engine not determined ({e})")
        return False
    chosen, note = extract_pages.choose_ocr_engine(engine, ocrdoc_path, ocrdoc_python)
    if chosen == "error":
        print(f"  ✗ OCR engine: {note}")
        return False
    if chosen == "google":
        print(f"  ✓ OCR engine: Google Document AI via ocrdoc (ocr_engine: {engine}); "
              "Tesseract on failure")
    elif note:   # ocrdoc configured but unusable
        print(f"  ⚠  OCR engine: Tesseract - {note}")
    else:
        why = ("ocr_engine: tesseract" if str(engine).lower() == "tesseract"
               else "ocrdoc_path not set")
        print(f"  ✓ OCR engine: Tesseract ({why})")
    return True

def test_pdf_folder():
    """Test if the batch input folder exists."""
    print("\nTesting input folder...")

    pdf_path = ROOT / "pdf-in"
    if pdf_path.is_dir():
        n = len(list(pdf_path.glob("*.pdf"))) + len(list(pdf_path.glob("*.webloc")))
        print(f"  ✓ pdf-in/ exists ({n} source file(s) waiting)")
        return True
    print("  ⚠  pdf-in/ not found")
    print("    Create it with: mkdir pdf-in")
    return False


def _documented(readme, token):
    """A token counts as documented if the README names it anywhere."""
    return f"`{token}`" in readme or f"\n{token}: " in readme or token in readme


def _names(readme, token):
    """Whether the README names `token` as a token, not as a substring.

    A plain `token in readme` test passes on any longer name that happens to
    contain it - a stray `XXweb_source.py` in the structure tree counted as
    documenting `web_source.py`, so the audit reported a clean run against a
    README that named no such file. A leading path segment must still count,
    though, since the README writes `dev/test_setup.py` in prose and
    `test_setup.py` in the tree: `/` is a boundary, word characters and
    hyphens are not.
    """
    return re.search(rf"(?<![\w-]){re.escape(token)}(?![\w-])", readme) is not None


def test_documentation():
    """Check the docs still cover every config key, CLI flag, file and directory.

    These drift silently: a setting added to config.yaml.example or a flag
    added to argparse stays undocumented until someone happens to notice, and
    the README reads as complete the whole time. Cheap to check, so check.

    Both README.md and NOTES.md count. The question this asks has always been
    "is it documented in this repository", not "is it in that one file"; the
    single-file read was incidental, and became wrong once the two were split
    by audience -- what a reader needs in order to act stayed in the README,
    the reasoning and the developer tooling moved across. NOTES.md is optional
    so that a repository without one still passes.
    """
    print("\nTesting documentation coverage...")

    readme_path = ROOT / "README.md"
    if not readme_path.exists():
        print("  ⚠  README.md not found")
        return False
    readme = readme_path.read_text(encoding="utf-8")
    notes_path = ROOT / "NOTES.md"
    if notes_path.exists():
        readme += "\n" + notes_path.read_text(encoding="utf-8")
    ok = True

    # 1. Every config key in the template.
    example = ROOT / "config.yaml.example"
    if example.exists():
        keys = sorted(set(re.findall(r"(?m)^([a-z_]+):", example.read_text(encoding="utf-8"))))
        missing = [k for k in keys if not _documented(readme, k)]
        if missing:
            print(f"  ✗ config keys not in README: {', '.join(missing)}")
            ok = False
        else:
            print(f"  ✓ all {len(keys)} config keys documented")

    # 2. Every CLI flag argparse defines. Read from source rather than by
    #    importing, so a missing dependency doesn't turn this into an error.
    agent = ROOT / "src" / "biblio_agent.py"
    if agent.exists():
        src = agent.read_text(encoding="utf-8")
        flags = sorted({f for call in re.findall(r"add_argument\((.*?)\)", src, re.S)
                          for f in re.findall(r"'(--[a-z][a-z-]*)'", call)})
        missing = [f for f in flags if not _names(readme, f)]
        if missing:
            print(f"  ✗ CLI flags not in README: {', '.join(missing)}")
            ok = False
        else:
            print(f"  ✓ all {len(flags)} CLI flags documented")

    # 3. Every tracked file, wherever it sits, plus every directory holding
    #    one. Checking only the repository root would be vacuous now that the
    #    tree is a hierarchy: three files remain at the top level, so a
    #    root-only audit would pass while src/, dev/ and prompt-context/ went
    #    entirely unchecked. Skipped outside a checkout.
    try:
        tracked = subprocess.run(["git", "-C", str(ROOT), "ls-files"],
                                 capture_output=True, text=True, timeout=10, check=True).stdout.split()
    except (subprocess.SubprocessError, FileNotFoundError):
        print("  ⚠  git unavailable - skipped the file listing check")
        return ok

    # Boilerplate documents itself; images are referenced by markup, not named
    # in the structure tree.
    boilerplate = {"LICENSE", "README.md", ".gitignore"}
    paths = [Path(f) for f in tracked
             if Path(f).name not in boilerplate and Path(f).suffix != ".png"]

    # Directories whose contents are dated run artifacts rather than code:
    # every full evaluation run adds a `<date>.md` here, and naming each one
    # in the tree would mean a README edit per run and a failing check for
    # whoever forgets. Documenting the directory documents its contents - but
    # the directory itself must still be named, so the tree cannot stay silent
    # about it either.
    dated_dirs = {"dev/eval/baselines"}
    paths = [p for p in paths
             if str(p.parent) not in dated_dirs or not _names(readme, f"{p.parent.name}/")]

    # The tree names files by basename under a directory node, so match on the
    # basename and check the directory separately.
    missing = sorted({p.name for p in paths if not _names(readme, p.name)})
    if missing:
        print(f"  ✗ files not in Project Structure: {', '.join(missing)}")
        ok = False
    else:
        print(f"  ✓ all {len(paths)} tracked files listed")

    dirs = sorted({p.parts[0] for p in paths if len(p.parts) > 1})
    missing_dirs = [d for d in dirs if not _names(readme, f"{d}/")]
    if missing_dirs:
        print(f"  ✗ directories not in Project Structure: {', '.join(missing_dirs)}")
        ok = False
    else:
        print(f"  ✓ all {len(dirs)} source directories listed")

    return ok

def preflight():
    """Fast pre-batch check: only what determines whether a run can work.

    Silent on success so the Quick Action stays quiet, and non-zero with a
    short human-readable reason on failure - a missing dependency otherwise
    surfaces as a Python traceback in an alert box, after the progress window
    has already opened. Deliberately skips OCR (a warning, not a blocker),
    pdf-in/ (irrelevant when files are named explicitly), and the
    documentation audit (a developer concern, and it shells out to git).
    """
    import io
    import contextlib

    problems = []
    for name, check in (("dependencies", test_imports), ("configuration", test_config),
                        ("context files", test_project_files)):
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            passed = check()
        if not passed:
            detail = [l.strip() for l in buf.getvalue().splitlines()
                      if l.strip().startswith(("✗", "⚠"))]
            problems.append(f"{name}:\n  " + "\n  ".join(detail))

    if problems:
        print("Setup check failed - the batch was not started.\n")
        print("\n\n".join(problems))
        print("\nRun dev/test_setup.py for the full report.")
        return 1
    return 0


def main():
    """The full report. Returns the exit code: 1 when a run could not work
    (imports, configuration, context files) or the repository contradicts
    itself (documentation, citekeys); 0 when only OCR or pdf-in/, which a
    working setup may lack, is missing."""
    print("=" * 60)
    print("Bibliographic Extractor - Setup Test")
    print("=" * 60)

    results = {
        'imports': test_imports(),
        'config': test_config(),
        'project_files': test_project_files(),
        'ocr': test_ocr(),
        'pdf_folder': test_pdf_folder(),
        'documentation': test_documentation(),
        'citekeys': test_citekeys_named_in_guidelines(),
    }

    print("\n" + "=" * 60)
    print("Summary")
    print("=" * 60)

    required = {
        'imports': "Install the missing packages (see above)",
        'config': "Fix config.yaml (see above)",
        'project_files': "Restore the missing context files (see above)",
        'documentation': "README.md or NOTES.md has drifted from the code (see above)",
        'citekeys': "extraction-rules.md cites an example that no longer exists (see above)",
    }
    optional = {
        'ocr': "Install ocrmypdf, or fix the OCR engine, to handle scanned PDFs (see above)",
        'pdf_folder': "Create pdf-in/ and drop sources there for --all",
    }
    failed = [advice for check, advice in required.items() if not results[check]]
    missing = [advice for check, advice in optional.items() if not results[check]]

    if failed:
        print("✗ Setup check failed:")
        for advice in failed:
            print(f"   - {advice}")
    else:
        print("✓ Core requirements met - ready to process PDFs!")
        print("\nTry: python3 src/biblio_agent.py path/to/your-file.pdf")

    if missing:
        print("\n⚠  Optional components missing:")
        for advice in missing:
            print(f"   - {advice}")

    print()
    return 1 if failed else 0

if __name__ == "__main__":
    if "--preflight" in sys.argv:
        sys.exit(preflight())
    sys.exit(main())
