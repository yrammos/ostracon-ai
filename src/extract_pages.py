#!/usr/bin/env python3
"""
Extract bibliographic text from PDF files.
Extracts first N and last M words, with OCR fallback for scanned documents.
"""

import os
import sys
import subprocess
import shutil
import tempfile
import re
import signal
import threading
from dataclasses import dataclass, field
from pathlib import Path
from typing import Optional
from pypdf import PdfReader, PdfWriter


# Words a whole PDF has to yield before its extraction is taken at face
# value. Motte2004, the source that prompted this, gave 232 across all its
# pages where comparable sources in the evaluation sample gave 1,000-3,100.
# Deliberately well above ocr_threshold (100), which decides whether OCR is
# attempted at all: a floor set at or below that could never fire, since
# anything under it has already been through OCR by the time this is checked.
DEFAULT_THIN_YIELD_WORDS = 400


@dataclass
class SourceContent:
    """Normalized shape produced by every source extractor (PDF, webloc, ...).

    This is the entire interface the rest of the pipeline (prompt building,
    enrichment, verification, saving) needs - it never inspects which kind of
    source produced it.
    """
    text: str
    metadata: dict = field(default_factory=dict)
    label: str = "PDF"          # human-readable source kind, used once in build_prompt
    url: Optional[str] = None   # set only when the source has a canonical access URL
    # The content is genuine but thin - not wrong, just worth a human glance.
    # Set by web_source.py's plausibility check (a page that came from the
    # requested URL but carries little metadata or a short body) and by
    # extract_pdf() (a PDF that yielded very few words across all its pages,
    # whether or not OCR ran). biblio_agent.py folds either into the existing
    # "needs_color" (BibDesk amber) mechanism, so the two are indistinguishable
    # downstream - which is the point: the reader's question is the same one.
    amber: bool = False
    amber_reason: Optional[str] = None


def extract_pdf_metadata(pdf_path):
    """
    Extract embedded PDF file metadata (Title, Author, Subject) when present.

    CreationDate is deliberately not passed on: it records when the file was
    made (a scan, an export, a download), not when the work was published,
    and a model shown it will use it as the date of an undated work.

    This is a first-party signal from the file itself, distinct from the
    document's body text - and it's sometimes the ONLY textual clue to
    authorship available (e.g. a chapter-only excerpt with no title/copyright
    page), so it's worth surfacing even when it can't be fully trusted.

    Returns:
        dict of {label: value} for whichever fields are present and non-empty.
    """
    try:
        reader = PdfReader(str(pdf_path))
    except Exception:
        return {}

    meta = reader.metadata
    if not meta:
        return {}

    fields = {}
    for key, label in [('/Title', 'Title'), ('/Author', 'Author'),
                        ('/Subject', 'Subject')]:
        try:
            value = meta.get(key)
            value = value.get_object() if hasattr(value, 'get_object') else value
        except Exception:
            value = None
        if value:
            fields[label] = str(value)
    return fields


def _key_page_numbers(num_pages):
    """1-indexed page numbers most likely to carry bibliographic metadata:
    first 3 and last 2 pages (or all pages for short documents)."""
    if num_pages <= 5:
        return list(range(1, num_pages + 1))
    return [1, 2, 3, num_pages - 1, num_pages]


def _write_subset(pdf_path, page_numbers):
    """The given 1-indexed pages of pdf_path, copied into a new temporary PDF.
    The caller deletes it."""
    reader = PdfReader(str(pdf_path))
    writer = PdfWriter()
    for n in page_numbers:
        writer.add_page(reader.pages[n - 1])
    tmp_fd, tmp_name = tempfile.mkstemp(suffix=".pdf")
    os.close(tmp_fd)
    tmp_path = Path(tmp_name)
    with open(tmp_path, "wb") as f:
        writer.write(f)
    return tmp_path


def _read_subset_text(tmp_path, page_numbers):
    """{original page number: text} for a subset PDF made by _write_subset()."""
    subset_reader = PdfReader(str(tmp_path))
    return {
        n: (subset_reader.pages[i].extract_text() or "")
        for i, n in enumerate(page_numbers)
    }


def _brew_env():
    env = os.environ.copy()
    for brew_bin in ["/opt/homebrew/bin", "/usr/local/bin"]:
        if brew_bin not in env.get("PATH", ""):
            env["PATH"] = brew_bin + ":" + env.get("PATH", "")
    return env


# ---------------------------------------------------------------- ocrdoc (Google Document AI)
#
# ocrdoc is a separate program with its own Python environment, so it is run,
# never imported: `<ocrdoc_python> <ocrdoc_path>/pdflayer.py`. Calling that
# interpreter directly works whatever manages the environment (micromamba,
# poetry, uv, venv) and needs no shell variables, which the Quick Action lacks.
# It is given only the temporary page subset run_ocr() would give ocrmypdf,
# never the user's file, and writes Google's text into that subset in place.

OCR_ENGINES = ("auto", "google", "tesseract")
OCRDOC_PREFLIGHT_TIMEOUT = 60       # seconds; the check makes no network call

_preflight_lock = threading.Lock()
_preflight_cache = {}


def _ocrdoc_command(ocrdoc_path, ocrdoc_python, *args):
    """(argv, None) for running ocrdoc's pdflayer.py with args under ocrdoc's
    own interpreter, or (None, reason)."""
    if not ocrdoc_path:
        return None, "ocrdoc_path is not set"
    root = Path(ocrdoc_path).expanduser()
    if not (root / "pdflayer.py").is_file():
        return None, f"no pdflayer.py in {root}"
    if not ocrdoc_python:
        return None, "ocrdoc_python is not set"
    python = Path(ocrdoc_python).expanduser()
    if not (python.is_file() and os.access(python, os.X_OK)):
        return None, f"ocrdoc_python is not an executable file: {python}"
    return [str(python), str(root / "pdflayer.py"), *args], None


def _run_group(cmd, timeout, cwd=None):
    """subprocess.run() whose timeout kills the whole process group:
    pdflayer.py works in a child process of its own, which a plain timeout
    would leave running - and calling Google - after the fallback began.
    Returns (returncode, stdout, stderr); raises subprocess.TimeoutExpired."""
    proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                            env=_brew_env(), cwd=cwd, start_new_session=True)
    try:
        out, err = proc.communicate(timeout=timeout)
    except subprocess.TimeoutExpired:
        try:
            os.killpg(proc.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
        proc.communicate()
        raise
    return proc.returncode, out.decode(errors="replace"), err.decode(errors="replace")


def _last_line(*texts):
    """The last non-blank line of the first text that has one."""
    for text in texts:
        lines = [l.strip() for l in (text or "").splitlines() if l.strip()]
        if lines:
            return lines[-1][:300]
    return ""


def ocrdoc_preflight(ocrdoc_path, ocrdoc_python=None):
    """(usable, reason): ocrdoc's own setup check, `pdflayer.py --preflight
    ocr`, which makes no network call. Run once per process, path and
    interpreter."""
    key = (str(ocrdoc_path), str(ocrdoc_python))
    with _preflight_lock:
        if key in _preflight_cache:
            return _preflight_cache[key]
        cmd, why = _ocrdoc_command(ocrdoc_path, ocrdoc_python, "--preflight", "ocr")
        if cmd is None:
            result = (False, why)
        else:
            try:
                code, out, err = _run_group(cmd, OCRDOC_PREFLIGHT_TIMEOUT,
                                            cwd=str(Path(ocrdoc_path).expanduser()))
                result = (True, "") if code == 0 else (
                    False, f"preflight failed: {_last_line(out, err) or f'exit {code}'}")
            except subprocess.TimeoutExpired:
                result = (False, f"preflight timed out after {OCRDOC_PREFLIGHT_TIMEOUT} s")
            except OSError as e:
                result = (False, f"preflight could not start: {e}")
        _preflight_cache[key] = result
        return result


def choose_ocr_engine(ocr_engine="auto", ocrdoc_path=None, ocrdoc_python=None):
    """("google" | "tesseract", note) or ("error", message).

    auto: Google when ocrdoc_path is set and ocrdoc's preflight passes, else
    Tesseract; the note says why ocrdoc was passed over when it was configured.
    google: an error when ocrdoc is unusable. tesseract: ocrdoc is never run.
    """
    engine = str(ocr_engine or "auto").lower()
    if engine not in OCR_ENGINES:
        return "error", f"ocr_engine must be one of {', '.join(OCR_ENGINES)}, not {ocr_engine!r}"
    if engine == "tesseract":
        return "tesseract", None
    if not ocrdoc_path:
        if engine == "google":
            return "error", "ocr_engine is google but ocrdoc_path is not set"
        return "tesseract", None
    usable, why = ocrdoc_preflight(ocrdoc_path, ocrdoc_python)
    if usable:
        return "google", None
    if engine == "google":
        return "error", f"ocr_engine is google but ocrdoc is unusable: {why}"
    return "tesseract", f"ocrdoc unusable ({why}); OCR by Tesseract"


def run_google_ocr(pdf_path, page_numbers, ocrdoc_path, language="eng", timeout=180,
                   ocrdoc_python=None):
    """OCR the given pages with ocrdoc (Google Document AI) on a temporary
    page subset, as run_ocr() does with ocrmypdf.

    `--yes` skips ocrdoc's cost dialog: the user opted in through config.

    Returns {page_number: text} on exit 0 - which ocrdoc also gives when it
    found nothing to read or skipped the file, so the caller judges the
    yield - or an error string.
    """
    tmp_path = _write_subset(pdf_path, page_numbers)
    try:
        cmd, why = _ocrdoc_command(ocrdoc_path, ocrdoc_python, "ocr", str(tmp_path),
                                   "--langs", language or "eng", "--yes")
        if cmd is None:
            return f"OCR Error: {why}"
        try:
            code, out, err = _run_group(cmd, timeout, cwd=str(Path(ocrdoc_path).expanduser()))
        except subprocess.TimeoutExpired:
            return f"OCR Error: ocrdoc timed out after {timeout} seconds"
        except OSError as e:
            return f"OCR Error: ocrdoc could not start: {e}"
        if code != 0:
            return f"OCR Error: ocrdoc exit {code}: {_last_line(out, err)}"
        return _read_subset_text(tmp_path, page_numbers)
    finally:
        tmp_path.unlink(missing_ok=True)


def run_ocr(pdf_path, page_numbers, language="eng", timeout=180, force=False):
    """
    OCR only the given pages by extracting them into a small temp PDF and
    running ocrmypdf on that temp file, instead of in-place on the whole
    source document. ocrmypdf re-reads/re-writes the entire PDF stream even
    when --pages limits which pages get OCR'd, so on a large scan that's
    where a 2-minute timeout gets blown despite only needing ~5 pages of text.

    Note: the source PDF is left untouched, so these pages will NOT be
    searchable in the archived/BibDesk-filed copy.

    Args:
        pdf_path: Path to source PDF
        page_numbers: 1-indexed page numbers to OCR
        language: Tesseract language code (e.g., "eng", "rus", "deu")
        timeout: Seconds before giving up
        force: Use --force-ocr instead of --skip-text, rasterizing each page
            and OCR'ing it whatever it already contains. Only for the retry in
            extract_content(): --skip-text treats a page as done if it carries
            *any* text object, so a scan whose text layer holds nothing but
            whitespace is skipped and ocrmypdf exits 0 having produced nothing.
            Forcing recovers those, at the cost of discarding a genuine text
            layer where one exists - hence a fallback, never the default.

    Returns:
        dict mapping page_number -> extracted text, or an error string on failure.
    """
    ocrmypdf_bin = shutil.which("ocrmypdf") or next(
        (p for p in ["/opt/homebrew/bin/ocrmypdf", "/usr/local/bin/ocrmypdf"] if Path(p).exists()),
        None
    )
    if not ocrmypdf_bin:
        return "Error: ocrmypdf not installed. Install with: brew install ocrmypdf"

    tmp_path = _write_subset(pdf_path, page_numbers)
    try:
        cmd = [ocrmypdf_bin, "--force-ocr" if force else "--skip-text",
               "--optimize", "0", "-l", language or "eng",
               str(tmp_path), str(tmp_path)]

        subprocess.run(
            cmd,
            check=True,
            capture_output=True,
            timeout=timeout,
            env=_brew_env(),
        )
        return _read_subset_text(tmp_path, page_numbers)
    except subprocess.TimeoutExpired:
        return f"OCR Error: Process timed out after {timeout} seconds"
    except subprocess.CalledProcessError as e:
        stderr = e.stderr.decode() if e.stderr else str(e)
        if "already has text" in stderr.lower():
            return _read_subset_text(tmp_path, page_numbers)
        return f"OCR Error: {stderr}"
    finally:
        tmp_path.unlink(missing_ok=True)


def extract_all_text(pdf_path):
    """
    Extract text from all pages of a PDF.

    Returns:
        tuple: (list of page texts, num_pages) or (error_string, 0)
    """
    pdf_path = Path(pdf_path)

    if not pdf_path.exists():
        return f"Error: File not found: {pdf_path}", 0

    try:
        reader = PdfReader(str(pdf_path))
    except Exception as e:
        return f"Error: Could not read PDF: {e}", 0

    num_pages = len(reader.pages)

    if num_pages == 0:
        return "Error: PDF has no pages", 0

    page_texts = []
    for page in reader.pages:
        text = page.extract_text() or ""
        page_texts.append(text)

    return page_texts, num_pages


def split_into_words(text):
    """Split text into words."""
    return [w for w in text.split() if w]


def snap_to_sentence_end(text, target_word_count, from_end=False):
    """
    Extract approximately target_word_count words, snapping to sentence boundary.

    Args:
        text: Full text
        target_word_count: Approximate number of words to extract
        from_end: If True, extract from end of text

    Returns:
        str: Extracted text snapped to sentence boundary
    """
    words = split_into_words(text)

    if len(words) <= target_word_count:
        return text.strip()

    if from_end:
        subset_words = words[-target_word_count:]
        subset_text = " ".join(subset_words)

        # Find first sentence boundary and start from there
        match = re.search(r'[.!?]\s+[A-Z]', subset_text)
        if match:
            return subset_text[match.end()-1:].strip()
        return subset_text
    else:
        subset_words = words[:target_word_count]
        subset_text = " ".join(subset_words)

        # Find last sentence boundary
        matches = list(re.finditer(r'[.!?](?:\s|$)', subset_text))
        if matches:
            last_match = matches[-1]
            return subset_text[:last_match.end()].strip()
        return subset_text


def extract_headers_footers(page_texts, num_pages, lines_per_edge=3):
    """
    Capture the first and last few lines of each key page (first 3 + last 2).

    Volume/issue numbers, page ranges, and chapter numbers often live in
    running headers/footers that fall outside the beginning/end word-count
    window used for the main extraction (which only looks at page 1 and the
    last page's tail) - this makes them visible regardless of which page
    they land on.
    """
    sections = []
    for n in _key_page_numbers(num_pages):
        text = page_texts[n - 1] if 0 <= n - 1 < len(page_texts) else ""
        lines = [line.strip() for line in text.splitlines() if line.strip()]
        if not lines:
            continue
        head = lines[:lines_per_edge]
        tail = lines[-lines_per_edge:] if len(lines) > lines_per_edge else []
        snippet = "\n".join(head + (["..."] + tail if tail else []))
        sections.append(f"[Page {n}]\n{snippet}")
    return "\n\n".join(sections)


# A text layer can hold plenty of "words" that are not words: a font with no
# Unicode mapping extracts as glyph numbers ("/i255/1/2/3", "/C97/C110"), or
# as a substitution cipher. The word count then clears the OCR threshold and
# the model is sent gibberish - mto.24.30.2.boylesherrill.pdf, whose replies
# sometimes ran to max_tokens trying to decode it. Measured over the 489 PDFs
# of dev/eval and one live batch (2026-11-29), the share of word-like tokens
# among those of three or more characters was 0.000-0.173 for the three
# unreadable layers and 0.598 or more for everything else (the lowest being
# music examples and partimento scores, whose prose reads normally).
READABLE_MIN_SHARE = 0.4
READABLE_MIN_TOKENS = 50    # below this, too little text to judge


def _wordlike(token):
    """Mostly letters (any script), and more than one distinct letter."""
    letters = [c for c in token if c.isalpha()]
    return len(letters) * 2 >= len(token) and len(set(letters)) >= 2


def readable_share(words):
    """Share of word-like tokens among those of three or more characters, or
    None when there are too few such tokens to judge."""
    long_ = [w for w in words if len(w) >= 3]
    if len(long_) < READABLE_MIN_TOKENS:
        return None
    return sum(map(_wordlike, long_)) / len(long_)


def is_unreadable(words):
    """True when the text is mostly not words (see READABLE_MIN_SHARE)."""
    share = readable_share(words)
    return share is not None and share < READABLE_MIN_SHARE


def _merged(page_texts, ocr_result):
    """(page_texts, full_text, words) with the OCR'd pages substituted."""
    texts = list(page_texts)
    for n, text in ocr_result.items():
        texts[n - 1] = text
    full_text = "\n\n".join(texts)
    return texts, full_text, split_into_words(full_text)


def extract_content(pdf_path, min_first_words=450, last_words=150, min_words_threshold=100,
                     quiet=False, language_prompt_fn=None, ocr_timeout=180,
                     ocr_engine="auto", ocrdoc_path=None, ocrdoc_python=None, log=None):
    """
    Extract beginning and end of PDF for bibliographic extraction.

    Beginning: max(first page, min_first_words) - ensures all page 1 metadata is captured.
    End: last_words from the end.

    Args:
        pdf_path: Path to PDF file
        min_first_words: Minimum words from beginning (takes more if page 1 is longer)
        last_words: Number of words to extract from end
        min_words_threshold: If total words below this, attempt OCR
        quiet: Suppress status messages
        language_prompt_fn: Optional callable () -> str that returns a tesseract language
            code (e.g. "eng", "rus"). Called interactively when OCR is needed.
        ocr_timeout: Seconds to allow ocrmypdf, or ocrdoc, before giving up
        ocr_engine: "auto", "google" or "tesseract"; see choose_ocr_engine()
        ocrdoc_path: The ocrdoc checkout, or None when it is not installed
        ocrdoc_python: The Python interpreter of ocrdoc's environment
        log: Optional callable (str) -> None for the OCR engine's messages:
            which engine read the pages, and why ocrdoc was passed over or
            fell back to Tesseract. Without it they go to stderr, the
            fallback and refusal lines even when quiet.

    Returns:
        (str, int): the extracted text with section markers, and the total
        word count the PDF yielded across all its pages - after OCR, where OCR
        ran. The count is returned rather than left to be re-derived from the
        text, which is only an excerpt of it, and rather than parsed back out
        of the "--- BEGINNING (n words) ---" headers, which would make a
        display string load-bearing. On an error the pair is (error, 0).
    """
    pdf_path = Path(pdf_path)

    # First pass: extract all text
    result, num_pages = extract_all_text(pdf_path)

    if isinstance(result, str) and result.startswith("Error:"):
        return result, 0

    page_texts = result
    full_text = "\n\n".join(page_texts)
    words = split_into_words(full_text)
    total_words = len(words)

    # An unreadable text layer is discarded and treated as no text at all:
    # OCR reads the key pages, rasterized, since --skip-text would keep the
    # garbage (every page carries text objects). min_words_threshold=0 still
    # turns OCR off entirely.
    garbled = min_words_threshold > 0 and is_unreadable(words)
    if garbled:
        share, garbled_words = readable_share(words), total_words
        page_texts = [""] * len(page_texts)
        full_text, words, total_words = "", [], 0

    # Check if OCR is needed
    if total_words < min_words_threshold:
        if garbled:
            message = (f"⚠️  The PDF has a text layer ({garbled_words} words), but it is "
                       f"garbled: only {share:.0%} of it reads as words. Discarding it "
                       "and reading key pages by OCR...")
            if log is not None:
                log(message)
            elif not quiet:
                print(message, file=sys.stderr)
        elif not quiet:
            print(f"⚠️  Only {total_words} words extracted. Attempting OCR on key pages...", file=sys.stderr)

        # Determine OCR language
        language = "eng"
        if language_prompt_fn is not None:
            language = language_prompt_fn() or "eng"

        # OCR first 3 + last 2 pages (or all if short doc)
        ocr_pages = _key_page_numbers(num_pages)

        def say(message, always=False):
            if log is not None:
                log(message)
            elif always or not quiet:
                print(message, file=sys.stderr)

        engine, note = choose_ocr_engine(ocr_engine, ocrdoc_path, ocrdoc_python)
        if engine == "error":
            say(f"⚠️  {note}", always=True)
            return f"Error: {note}", 0
        if note:
            say(f"⚠️  {note}", always=True)

        # Google (ocrdoc) first when chosen. Any failure - a non-zero exit, a
        # timeout, or an exit 0 that still leaves the PDF under the OCR
        # threshold (ocrdoc's "nothing to do" and "skipped" both exit 0) -
        # is reported in one line and handed to Tesseract below, retry and all.
        done = False
        if engine == "google" and garbled:
            # ocrdoc whites out visible text and reads only pictures (its
            # docs/page-rules.md, rules 2-3), and garbled text is visible: it
            # would return the figures and logos alone (665 words against
            # Tesseract's 2,816 on mto.24.30.2.boylesherrill.pdf). Revisit if
            # ocrdoc learns to read garbled pages.
            say("⚠️  Google OCR (ocrdoc) skipped: it does not read visible text, "
                "garbled or not. Using Tesseract", always=True)
        elif engine == "google":
            google = run_google_ocr(pdf_path, ocr_pages, ocrdoc_path,
                                    language=language, timeout=ocr_timeout,
                                    ocrdoc_python=ocrdoc_python)
            if isinstance(google, dict):
                g_texts, g_full, g_words = _merged(page_texts, google)
                if len(g_words) >= min_words_threshold:
                    page_texts, full_text, words = g_texts, g_full, g_words
                    total_words = len(words)
                    done = True
                    say(f"✓ Google OCR via ocrdoc successful ({total_words} words)")
                else:
                    say(f"⚠️  Google OCR (ocrdoc) fell back to Tesseract: thin yield, "
                        f"{len(g_words)} words (under {min_words_threshold})", always=True)
            else:
                reason = google.removeprefix("OCR Error: ")
                say(f"⚠️  Google OCR (ocrdoc) fell back to Tesseract: {reason}", always=True)

        ocr_result = None if done else run_ocr(
            pdf_path, ocr_pages, language=language, timeout=ocr_timeout, force=garbled)

        if not done and not isinstance(ocr_result, dict):
            return f"Error: {ocr_result}", 0
        if not done:
            page_texts, full_text, words = _merged(page_texts, ocr_result)
            total_words = len(words)

            # --skip-text considers a page done if it carries any text object
            # at all, so a scan whose text layer is nothing but whitespace is
            # skipped and ocrmypdf still exits 0. That reads as success while
            # yielding no words, and the entry then gets built from the PDF's
            # embedded metadata alone - typically just a creation date. Retry
            # forced before giving up.
            if total_words < min_words_threshold:
                if not quiet:
                    print(f"⚠️  OCR returned {total_words} words - the text layer is "
                          "likely blank rather than absent. Retrying with --force-ocr...",
                          file=sys.stderr)
                forced = run_ocr(pdf_path, ocr_pages, language=language,
                                 timeout=ocr_timeout, force=True)
                if isinstance(forced, dict):
                    forced_texts = list(page_texts)
                    for n, text in forced.items():
                        forced_texts[n - 1] = text
                    forced_full = "\n\n".join(forced_texts)
                    forced_words = split_into_words(forced_full)
                    # Keep the forced pass only if it actually did better;
                    # rasterizing can also lose text on a page that had some.
                    if len(forced_words) > total_words:
                        page_texts, full_text = forced_texts, forced_full
                        words, total_words = forced_words, len(forced_words)
                elif not quiet:
                    print(f"⚠️  Forced OCR failed: {forced}", file=sys.stderr)

            if not quiet:
                print(f"✓ OCR successful ({total_words} words)", file=sys.stderr)

    # Determine beginning section: max(first page, min_first_words)
    first_page_text = page_texts[0] if page_texts else ""
    first_page_word_count = len(split_into_words(first_page_text))

    if first_page_word_count >= min_first_words:
        # First page is long enough, use it entirely
        first_section = first_page_text.strip()
    else:
        # First page is short, take min_first_words (snap to sentence)
        first_section = snap_to_sentence_end(full_text, min_first_words, from_end=False)

    first_count = len(split_into_words(first_section))

    # Short documents: return everything
    if total_words <= first_count + last_words:
        return f"--- FULL TEXT ({total_words} words) ---\n{full_text.strip()}", total_words

    # Extract last M words (snap to sentence)
    last_section = snap_to_sentence_end(full_text, last_words, from_end=True)
    last_count = len(split_into_words(last_section))

    output = [
        f"--- BEGINNING ({first_count} words) ---",
        first_section,
        f"\n--- END ({last_count} words) ---",
        last_section
    ]

    headers_footers = extract_headers_footers(page_texts, num_pages)
    if headers_footers:
        output.append(
            "\n--- HEADERS/FOOTERS FROM KEY PAGES "
            "(volume, issue, page range, and chapter numbers often appear here) ---"
        )
        output.append(headers_footers)

    return "\n".join(output), total_words


def extract_pdf(pdf_path, thin_yield_words=DEFAULT_THIN_YIELD_WORDS, **opts):
    """
    Extract a PDF's bibliographic content as a SourceContent.

    Thin wrapper around extract_content()/extract_pdf_metadata() that
    presents the same interface as other source extractors (e.g.
    web_source.extract_webloc). Accepts the same keyword options as
    extract_content() (min_first_words, last_words, min_words_threshold,
    quiet, language_prompt_fn, ocr_timeout, ocr_engine, ocrdoc_path,
    ocrdoc_python, log).

    Args:
        thin_yield_words: Below this many words for the whole PDF, the result
            is marked amber. 0 disables the check.

    Returns:
        SourceContent on success, or a string starting with "Error:" on failure.
    """
    text, total_words = extract_content(pdf_path, **opts)
    if isinstance(text, str) and text.startswith("Error:"):
        return text

    # A PDF that completes extraction having yielded almost nothing is the
    # same failure shape as a bot-challenge page that answers HTTP 200: the
    # process succeeded and the content did not. OCR finishing is not OCR
    # working - a scan whose text layer holds only whitespace comes back
    # exit 0 with a handful of words, and the entry built from it looks
    # exactly as confident as one built from three thousand.
    #
    # It rides the amber carrier a thin webpage already uses rather than
    # introducing a signal of its own: identical treatment (BibDesk's review
    # colour, and a "% AMBER: ..." comment where colour is impossible) for
    # what is identically a source worth a human glance rather than a
    # failure. Some sources genuinely carry no bibliographic text - a
    # photocopied chapter with no title page - and those must still produce
    # an entry.
    amber = amber_reason = None
    if thin_yield_words and total_words < thin_yield_words:
        amber = True
        amber_reason = (f"thin extraction: {total_words} words from the whole PDF "
                        f"(under {thin_yield_words}) - the text may not carry the "
                        f"work's bibliographic data at all")

    return SourceContent(text=text, metadata=extract_pdf_metadata(pdf_path), label="PDF",
                         amber=bool(amber), amber_reason=amber_reason)


if __name__ == "__main__":
    if len(sys.argv) < 2:
        print("Usage: python extract_pages.py <pdf_file>", file=sys.stderr)
        sys.exit(1)

    text, total_words = extract_content(sys.argv[1])
    print(text)
    print(f"\n--- TOTAL YIELD: {total_words} words ---", file=sys.stderr)
