#!/usr/bin/env python3
"""Read-only diagnostic audit of a legacy BibDesk .bib file.

Step zero of dev/normalization-plan.md. Writes nothing, parses surgically
(byte spans, never re-serialisation), and proves round-trip byte equality
before reporting a single finding.

    python3 dev/bib_audit.py ~/Documents/Bibdesk/biblio.bib
    python3 dev/bib_audit.py <file> --samples 10 --rule unsplit-title
"""

from __future__ import annotations

import argparse
import os
import re
import sys
from collections import Counter
from dataclasses import dataclass, field as dc_field

# --------------------------------------------------------------------------
# Surgical scanner
# --------------------------------------------------------------------------


@dataclass
class Field:
    name: str          # as written, e.g. "Title" or "title"
    key: str           # lowercased
    value: str         # inside the outermost delimiters
    span: tuple        # (start, end) of the whole "name = {value}" chunk
    value_span: tuple  # (start, end) of value, exclusive of delimiters


@dataclass
class Entry:
    etype: str         # lowercased, e.g. "article"
    citekey: str
    span: tuple        # (start, end) covering "@type{...}" inclusive
    fields: list = dc_field(default_factory=list)

    def get(self, key: str):
        for f in self.fields:
            if f.key == key:
                return f
        return None

    def has(self, key: str) -> bool:
        return self.get(key) is not None


# Every character that can move the brace or comma state machines below. The
# backslash is in both because it escapes the character after it: without it,
# `\{` and `\}` would be counted and every entry containing one would close at
# the wrong byte.
_BRACE_STEP = re.compile(r"[\\{}]")
_COMMA_STEP = re.compile(r"[\\{}\",]")


def _matching_brace(text: str, start: int):
    """Index of the `}` closing the `{` at `start`, or None if unbalanced.

    Jumps between significant characters with a compiled pattern instead of
    walking every character in Python. On a 5,700-entry library the two are
    called ~175,000 times over 16.7 MB, and the per-character form accounted
    for 3.9 s of scan()'s 4.2 s, then most of what a BibDesk save-hook run
    of the scanner cost. `search(text, i)` rather than `search(text[i:])`: the
    latter copies the remaining megabytes on each call and is slower than
    what it replaces.
    """
    depth = 0
    i = start
    while True:
        m = _BRACE_STEP.search(text, i)
        if m is None:
            return None
        i = m.start()
        c = m.group()
        if c == "\\":
            i += 2
            continue
        if c == "{":
            depth += 1
        else:
            depth -= 1
            if depth == 0:
                return i
        i += 1


ENTRY_RE = re.compile(r"^@([A-Za-z]+)\s*\{", re.MULTILINE)


def scan(text: str):
    """Yield Entry objects plus a list of opaque (start, end) spans.

    Opaque spans are @comment blocks and anything between entries; they are
    never inspected and never rewritten.
    """
    entries = []
    opaque = []
    pos = 0
    for m in ENTRY_RE.finditer(text):
        if m.start() < pos:
            continue
        brace = m.end() - 1
        close = _matching_brace(text, brace)
        if close is None:
            opaque.append((m.start(), len(text)))
            pos = len(text)
            break
        etype = m.group(1).lower()
        if m.start() > pos:
            opaque.append((pos, m.start()))
        if etype in ("comment", "preamble", "string"):
            opaque.append((m.start(), close + 1))
        else:
            entries.append(_parse_entry(text, etype, m.start(), brace, close))
        pos = close + 1
    if pos < len(text):
        opaque.append((pos, len(text)))
    return entries, opaque


def _parse_entry(text: str, etype: str, start: int, brace: int, close: int) -> Entry:
    body_start, body_end = brace + 1, close
    body = text[body_start:body_end]

    # Citekey: up to the first top-level comma.
    comma = _top_level_comma(body, 0)
    citekey = body[:comma].strip() if comma is not None else body.strip()

    entry = Entry(etype=etype, citekey=citekey, span=(start, close + 1))
    if comma is None:
        return entry

    i = comma + 1
    while i < len(body):
        nxt = _top_level_comma(body, i)
        chunk_end = nxt if nxt is not None else len(body)
        chunk = body[i:chunk_end]
        f = _parse_field(chunk, body_start + i)
        if f:
            entry.fields.append(f)
        if nxt is None:
            break
        i = nxt + 1
    return entry


def _top_level_comma(s: str, start: int):
    """Index of the next comma outside braces and quotes, or None.

    Same jump-to-the-next-significant-character shape as _matching_brace, and
    the same escape rule. A `"` toggles quoting only at depth 0, as before:
    inside braces it is ordinary text, so `{a "b}, c` still breaks at the
    comma.
    """
    depth = 0
    in_quote = False
    i = start
    while True:
        m = _COMMA_STEP.search(s, i)
        if m is None:
            return None
        i = m.start()
        c = m.group()
        if c == "\\":
            i += 2
            continue
        if c == "{":
            depth += 1
        elif c == "}":
            depth -= 1
        elif c == '"':
            if depth == 0:
                in_quote = not in_quote
        elif depth == 0 and not in_quote:
            return i
        i += 1


FIELD_RE = re.compile(r"^(\s*)([A-Za-z][A-Za-z0-9_+:-]*)(\s*=\s*)(.*)$", re.DOTALL)


def _parse_field(chunk: str, offset: int):
    m = FIELD_RE.match(chunk)
    if not m:
        return None
    name = m.group(2)
    val_start_rel = len(m.group(1)) + len(name) + len(m.group(3))
    raw = chunk[val_start_rel:]
    stripped = raw.strip()
    if stripped.startswith("{"):
        lead = len(raw) - len(raw.lstrip())
        vs = val_start_rel + lead + 1
        closing = _matching_brace(chunk, val_start_rel + lead)
        ve = closing if closing is not None else len(chunk)
    elif stripped.startswith('"'):
        lead = len(raw) - len(raw.lstrip())
        vs = val_start_rel + lead + 1
        ve = chunk.find('"', vs)
        if ve == -1:
            ve = len(chunk)
    else:
        vs = val_start_rel + (len(raw) - len(raw.lstrip()))
        ve = vs + len(stripped)
    return Field(
        name=name,
        key=name.lower(),
        value=chunk[vs:ve],
        span=(offset, offset + len(chunk)),
        value_span=(offset + vs, offset + ve),
    )


def bibtool_errors(path: str):
    """Parse errors reported by an INDEPENDENT parser, or None if unavailable.

    The scanner in this module records byte spans; it never checks that a
    field's value span reaches the field's end. A value that closes its brace
    early therefore round-trips perfectly while being unparsable BibTeX. Only
    a real parser catches that, so any pass that rewrites field values should
    gate on this rather than on the scanner alone.
    """
    import shutil as _sh
    import subprocess as _sp
    if not _sh.which("bibtool"):
        return None
    r = _sp.run(["bibtool", "-i", path, "-o", os.devnull],
                capture_output=True, text=True)
    return [ln for ln in (r.stdout + r.stderr).splitlines()
            if "error" in ln.lower()]


def roundtrip_ok(text: str, entries, opaque) -> tuple:
    """Reassemble the file from recorded spans; must equal the input byte for byte."""
    spans = [e.span for e in entries] + list(opaque)
    spans.sort()
    out = []
    cursor = 0
    for s, e in spans:
        if s != cursor:
            return False, f"gap or overlap at offset {cursor}..{s}"
        out.append(text[s:e])
        cursor = e
    if cursor != len(text):
        return False, f"trailing {len(text) - cursor} chars unaccounted for"
    return ("".join(out) == text), "byte mismatch after reassembly"


# --------------------------------------------------------------------------
# Rules
# --------------------------------------------------------------------------

PROTECTED = re.compile(
    r"^(reference|date-added|date-modified|"
    r"local-url(-\d+)?|remote-url(-\d+)?|devonthink\d*|"
    r"bdsk-file(-\d+)?|bdsk-url(-\d+)?|rating|read)$"
)

FORBIDDEN = {"issn", "isbn"}

TITLE_FIELDS = ("title", "booktitle", "maintitle")

# A colon that sits inside \mkbibquote{...} / \mkbibemph{...} / any brace group
# is not an entry-level title boundary.


def colon_at_top_level(value: str):
    """Offsets of ': ' occurrences at brace depth 0, outside \\cmd{...} groups."""
    hits = []
    depth = 0
    i = 0
    n = len(value)
    while i < n:
        c = value[i]
        if c == "\\":
            i += 2
            continue
        if c == "{":
            depth += 1
        elif c == "}":
            depth -= 1
        elif c == ":" and depth == 0:
            if i + 1 < n and value[i + 1] == " ":
                hits.append(i)
        i += 1
    return hits


RANGE_FIELDS = ("pages", "date", "origdate", "eventdate", "urldate", "volumes")
BAD_RANGE = re.compile(r"--|[\u2010\u2011\u2012\u2013\u2014\u2015]")

# The fields biber parses as ISO 8601-2 dates. A value it cannot parse is not
# an error: biber warns "Invalid format ... ignoring" and the date silently
# vanishes from the page. `\bibstring{nodate}` belongs in `year`, which takes
# non-numeric input (manual, under `year`; `ross:thesis` in notes-test.bib).
DATE_FIELDS = ("date", "origdate", "eventdate", "urldate")
NODATE_VALUE = re.compile(r"^\s*(?:\\bibstring\{nodate\}|n\.\s?d\.)\s*$", re.I)

# One endpoint: year (with ISO 8601-2 unspecified digits), optional month or
# year division and day, optional time and zone, optional uncertainty marker.
_DATE_POINT = re.compile(r"""
    -?(?:Y-?\d{5,}|\d{4}|\d{3}X|\d{2}XX)
    (?:-(\d{2}|XX)(?:-(\d{2}|XX))?)?
    (?:T\d{2}:\d{2}(?::\d{2})?(?:Z|[+-]\d{2}(?::?\d{2})?)?)?
    [?~%]?
""", re.X)


def date_value_invalid(value: str) -> bool:
    """True if biber would discard `value` as a date. `/` separates endpoints;
    one endpoint may be empty or `..` (open or unknown), not both."""
    parts = value.strip().split("/")
    if len(parts) > 2 or all(p in ("", "..") for p in parts):
        return True
    for p in parts:
        if len(parts) == 2 and p in ("", ".."):
            continue
        m = _DATE_POINT.fullmatch(p)
        if not m:
            return True
        month, day = m.group(1), m.group(2)
        # 21-41 are ISO 8601-2 year divisions (seasons, quarters...).
        if month and month != "XX" and not (1 <= int(month) <= 12 or 21 <= int(month) <= 41):
            return True
        if day and day != "XX" and not 1 <= int(day) <= 31:
            return True
    return False

NON_ASCII = re.compile(r"[^\x00-\x7F]")

# Non-ASCII that says nothing about language. Curly quotes, dashes, an ellipsis
# and a non-breaking hyphen are typography, not evidence of a foreign title, and
# an English title full of them needs no Langid. They were 91 of the rule's 193
# hits until 2026-08-02 -- very nearly half the finding, all of it noise.
TYPOGRAPHIC_NON_ASCII = "‘’“”–—…‑‐" \
                        "‒― ­′″°− " \
                        " ‹›†‡©®™·"


# U+FB00-FB06 (ff fi fl ffi ffl st) and U+0132/0133 (IJ ij). Deliberately NOT
# Æ/æ/Œ/œ, which are letters of the alphabet in the languages that use them --
# `Mediæval` is an editorial choice, `Eﬃcient` is damage.
LIGATURE = re.compile(r"[ﬀ-ﬆĲĳ]")

# Two-argument macros whose second argument is missing: the closing `}` of the
# first argument is not followed immediately by `{`.
TWO_ARG_MACRO = re.compile(r"\\foreignlanguage\{[a-zA-Z]+\}(?!\{)")

# A LaTeX accent macro: \"{o}, \'e, \`{a}, \^o, \~n, \={u}, \.z. Group 1 is
# the accent, group 2 the letter -- enough to tell a legitimate `\'{e}` from a
# diaeresis planted on a consonant.
ACCENT_MACRO = re.compile(r'\\(["\'`^~=.])\{?([A-Za-z])\}?')

# Bibstring names written as though they were commands. biblatex-chicago
# defines these as localisation strings, never as macros, so `\reviewof{X}`
# is an undefined control sequence that halts the build. The trap is that the
# name is real -- only the calling convention is wrong.
UNDEFINED_MACRO = re.compile(
    r"\\(reviewof|byeditor|bytranslator|byauthor|nodate|newseries|volume|"
    r"number|edition|reprint|translation)\{")

# The TeX commands a field may contain. A field's text is typeset: biber
# copies it into the .bbl, and TeX then runs every command in it, in the
# render check here and in any document that cites the entry. A command that
# reads a file reads it with the user's own rights: `\protect\input{...}` in
# an Addendum put a local file's text on the rendered page (test compile,
# 2026-12-22).
#
# The test is a list of what is allowed, not of what is dangerous, because a
# dangerous name can always be spelled another way: `\csname` builds any
# command from plain letters, `\InputIfFileExists` reads a file without the
# word `input`, and `^^5c` is a backslash to TeX (all three read the file in
# the same test compile).
#
# The list is every command in the field values of a working library of some
# 5,900 entries, counted on 2026-12-22: 16 control words and 5 control
# symbols. Add a command here when entries have a use for it and it only
# typesets; anything else in a new entry costs the entry that field
# (house_style.strip_foreign_commands).
ALLOWED_COMMANDS = frozenset("""
    foreignlanguage bibstring mkbibemph mkbibquote autocap emph mbox
    textsc textsuperscript texttt LaTeX lips flat sharp hat widehat
    """.split())
ALLOWED_SYMBOLS = frozenset('&,"_ ')     # \&  \,  \"  \_  and backslash-space

# A control word, a control symbol, or a backslash that ends the text. `@`
# counts as a letter: package internals such as `\@@input` are spelled with
# it, and where TeX reads it as a letter that is one command, not `\@` and a
# word.
_TEX_COMMAND = re.compile(r"\\(?:([A-Za-z@]+)|(.)|$)", re.DOTALL)


def foreign_commands(value: str) -> list:
    """The TeX commands in `value` that are not on the list, as written and
    in order of first appearance; `^^` stands for TeX's caret notation, which
    can spell a backslash. Empty when the text holds none.

    Takes any text, not only a field's value: run over a whole entry it also
    covers the cite key and the field names."""
    found = []
    for m in _TEX_COMMAND.finditer(value):
        if not _listed(m) and m.group() not in found:
            found.append(m.group())
    if "^^" in value:
        found.append("^^")
    return found


def _listed(m) -> bool:
    """Whether a _TEX_COMMAND match is a command on the list."""
    word, symbol = m.group(1), m.group(2)
    if word is not None:
        return word in ALLOWED_COMMANDS
    return symbol is not None and (symbol in ALLOWED_SYMBOLS or symbol.isspace())


def defuse_commands(value: str) -> str:
    """`value` with every command off the list spelled out instead of
    written: `<backslash>` for each backslash of the command and
    `<caret><caret>` for `^^`, so `\\input{f}` reads `<backslash>input{f}`.
    Commands on the list stay as they are, and foreign_commands() of the
    result is empty.

    For text kept for a reader that no program should typeset, such as the
    failed-entries file."""
    spelled = _TEX_COMMAND.sub(
        lambda m: m.group() if _listed(m) else m.group().replace("\\", "<backslash>"), value)
    return spelled.replace("^^", "<caret><caret>")


# English function words. Their presence is a far better signal of the title's
# own language than the presence of an accented letter, which usually marks
# nothing more than a foreign proper name inside an English title.
ENGLISH_MARKERS = frozenset("""the of and in a an to for from with on at by as
is are was were its his her their this that these those how why what when
between through about into over under after before against toward towards""".split())


def looks_english(value: str) -> bool:
    r"""True where the title's own function words are English.

    Written after reading all 92 hits of `non-ascii-no-langid` by hand and
    finding that **every one** was an English title carrying a foreign name or
    term -- `Bartók's 14 Bagatelles`, `Abbé Vogler's Theory of Reduction`, `The
    Recordings of Joachim, Ysaÿe and Sarasate`. Firing on an accented character
    measures the alphabet, not the language, and a rule that is wrong 92 times
    out of 92 trains its reader to ignore it.
    """
    words = re.sub(r"[^A-Za-z' ]", " ",
                   re.sub(r"\\[A-Za-z]+|[{}]", " ", value)).lower().split()
    return sum(1 for w in words if w in ENGLISH_MARKERS) >= 2


def substantive_non_ascii(value: str):
    """Non-ASCII characters that actually bear on the title's language."""
    return [c for c in value
            if ord(c) > 127 and c not in TYPOGRAPHIC_NON_ASCII]

# A whole field value that is nothing but an ascending numeric range. Deliberately
# anchored: a range *inside* a title is ordinary, a range that IS the value of
# `Volume`, `Volumes` or `Number` is the shape that needs looking at.
WHOLE_NUMERIC_RANGE = re.compile(
    r"^\s*(\d+)\s*(?:--|-|[\u2010\u2011\u2012\u2013\u2014\u2015])\s*(\d+)\s*$")

# `boxer:china` in notes-test.bib: "the name of the series alone goes in series,
# the rest in number". What counts as "the rest" is a named division or a volume
# number, NOT any colon or digit -- "Harmonologia: Studies in Music Theory" and
# "California Studies in 20th-Century Music" are whole series names, and firing
# on those made 11 of the rule's 13 hits noise.
SERIES_DIVISION = re.compile(
    r"(\bReihe\b|\bAbt(eilung)?\b|\bFolge\b|\bser[ií]e\b|"
    r"\b\d+(st|nd|rd|th)\s+ser\.|\bser\.|\bn\.\s?s\.|\bnew series\b|"
    r"\bBd\.|\bvol\.|\bno\.|"
    r"[,;]\s*[IVXLC0-9]+\s*$|"          # trailing ", 135" or "; IV"
    r"\s+[IVXLC]{1,6}\s*$|"             # trailing Roman numeral, e.g. "... X"
    r"\s+\d{1,3}\s*$)",                 # trailing bare volume number
    re.IGNORECASE,
)


WHOLE_WRAPPER = re.compile(r"^\\(?:foreignlanguage\{[a-zA-Z]+\}|mkbibquote|mkbibemph)\{")


def unwrap(value: str) -> str:
    """The payload of a macro wrapping the WHOLE value, else the value itself.

    Rules anchored on the end of a value are otherwise defeated by the closing
    brace: `\\foreignlanguage{ngerman}{... Jahrhundert X}` does not end in `X`.
    """
    v = value.strip()
    m = WHOLE_WRAPPER.match(v)
    if not m:
        return v
    close = _matching_brace(v, m.end() - 1)
    return v[m.end():close] if close == len(v) - 1 else v


def word_count(value: str) -> int:
    txt = re.sub(r"\\[A-Za-z]+\s*", " ", value)
    txt = re.sub(r"[{}]", " ", txt)
    return len([w for w in txt.split() if w.strip()])


def _flatten(value: str) -> str:
    """Comparable form: markup, brace and whitespace differences discounted."""
    return re.sub(r"\s+", " ",
                  re.sub(r"[{}\\]", "", value)).strip().lower().rstrip(".,;:?!")


def repeated_ngram(value: str, n: int = 5):
    """The first n-word run that occurs twice in `value`, or None.

    Case- and punctuation-blind, because the doubling seen in this file is not
    a clean copy: Sears2020 repeats its second half in lowercase and drops a
    bracket. Five words rather than four: four fires on genuine anaphora.
    """
    words = re.sub(r"\s+", " ",
                   re.sub(r"[^a-z0-9 ]", " ",
                          re.sub(r"[{}\\]", " ", value).lower())).strip().split()
    seen = set()
    for i in range(len(words) - n + 1):
        gram = " ".join(words[i:i + n])
        if gram in seen:
            return gram
        seen.add(gram)
    return None


ONLINE_OK_TYPES = {"online"}


# --------------------------------------------------------------------------
# Shared predicates
#
# These live here, below the scanner, rather than in bib_normalize.py, so that
# the audit and the normalizer answer the same question the same way. They were
# written in the normalizer first, and for one day the two files disagreed:
# three audit counts (1,730 / 216 / 263) were phantoms of rules the decisions of
# 2026-08-01 had already superseded. The dependency arrow runs audit -> normalize
# and cannot be reversed -- normalize already imports the scanner from here, so
# importing back would be a module-level cycle. Hence: predicates move DOWN.
# --------------------------------------------------------------------------

# A title may be joined to its subtitle by terminal punctuation rather than a
# colon. biblatex-chicago handles that itself: \subtitlepunct emits a bare space
# when \ifterm is true and ": " otherwise, so a title ending in `?` or `!` gets
# no interpolated colon. See `batson` in notes-test.bib.
TERMINAL_SPLIT = re.compile(r"[?!](?=\s+[A-Z\\])")

# `:`, `?`, `!` anywhere -- including sealed inside \foreignlanguage{} or
# \mkbibquote{}, which is exactly the case that earns a Shorttitle.
BOUNDARY_MARK = re.compile(r"[:?!]")

# A full stop is the treacherous case: TeX's own spacefactor rule reads a period
# after a capital as an abbreviation, and so must we. "J.\,S. Bach" and
# "Pitch vs. Timbre" are not sentence boundaries.
ABBREV = {"vs", "cf", "ed", "eds", "no", "op", "vol", "pt", "st", "ca",
          "trans", "rev", "ser", "fig", "chap", "mr", "mrs", "dr", "jr", "sr"}


def _at_top_level(value: str, pattern: re.Pattern):
    """First match of `pattern` sitting at brace depth 0, else None.

    Depth awareness is the whole point: a `?` inside
    \\foreignlanguage{french}{... faire ? Dramatiser ...} punctuates the quoted
    phrase, not the entry's title, and splitting there would tear a macro in half.
    """
    depth = 0
    i = 0
    n = len(value)
    while i < n:
        c = value[i]
        if c == "\\":
            i += 2
            continue
        if c == "{":
            depth += 1
        elif c == "}":
            depth -= 1
        elif depth == 0:
            m = pattern.match(value, i)
            if m:
                return m
        i += 1
    return None


def count_terminal(value: str) -> int:
    """How many `?`/`!` sit at brace depth 0."""
    depth = n = i = 0
    while i < len(value):
        c = value[i]
        if c == "\\":
            i += 2
            continue
        if c == "{":
            depth += 1
        elif c == "}":
            depth -= 1
        elif depth == 0 and c in "?!":
            n += 1
        i += 1
    return n


def _token_before(value: str, i: int) -> str:
    return re.split(r"[\s~{}(),]", value[:i].rstrip("."))[-1]


def full_stop_boundary(value: str):
    """Offset of a full stop that genuinely ends a sentence, else None.

    Deliberately conservative: this only ever feeds a report, never an edit,
    because deciding where a period ends a title and where it abbreviates a name
    is judgment the renderer cannot make on our behalf.
    """
    pat = re.compile(r"\.(?=\s+[A-Z\\])")
    depth = 0
    i = 0
    while i < len(value):
        c = value[i]
        if c == "\\":
            i += 2
            continue
        if c == "{":
            depth += 1
        elif c == "}":
            depth -= 1
        elif depth == 0 and pat.match(value, i):
            tok = _token_before(value, i)
            if not (len(tok) <= 1 or tok.isupper()
                    or tok.lower().strip(".") in ABBREV):
                return i                   # a real sentence end, not an initial
        i += 1
    return None


def would_split(entry: Entry, value: str) -> bool:
    """True if the splitter would act on this title in this pass."""
    if entry.etype == "review":
        return False
    hits = colon_at_top_level(value)
    if len(hits) == 1:
        return True
    if hits:
        return False                      # multi-colon: declined
    if ": " in value:
        return False                      # sealed inside a macro: declined
    if full_stop_boundary(value) is not None:
        return False                      # reported, never split
    return bool(_at_top_level(value, TERMINAL_SPLIT)) and count_terminal(value) == 1


def keeps_shorttitle(entry: Entry, title_value: str) -> bool:
    r"""True where Shorttitle is earned rather than redundant.

    extraction-rules.md: use Shorttitle "only when the title could not be split and the
    full title is more than six words long". Both halves matter, and the first is
    the one that is easy to get wrong.

    "Could not be split" is not the same as "has no colon". A title whose
    boundary mark is sealed inside a macro -- `\foreignlanguage{russian}{О
    воспитании дирижера: Очерки}`, or Kretschmer2008's `\mkbibquote{...Idee?}` --
    carries a boundary the splitter deliberately declines to act on, so the
    Shorttitle stays and does real work. Likewise a title ending in `?`, which
    has nothing after the mark to hoist into a Subtitle.

    A title with no boundary mark at all is a different case: there is nothing to
    shorten it *to*, so the Shorttitle is simply redundant.
    """
    if entry.etype == "review":
        # The Title carries the reviewed work, and the house short form
        # truncates it at its colon and reduces the author to a surname. Where
        # the reviewed title has neither -- `\bibstring{reviewof}
        # \mkbibemph{Music Encoding Initiative}`, three words and no author --
        # there is nothing to compress, and a Shorttitle would simply duplicate
        # the Title. That is the same defect as Vanhandel2009's, which the
        # maintainer ruled against on 2026-08-02, so the same test applies here.
        return (":" in title_value
                or "\\bibstring{by" in title_value.replace(" ", ""))
    if word_count(title_value) <= 6:
        return False
    if would_split(entry, title_value):
        return False                      # Title will lose its subtitle anyway
    return (has_hoistable_boundary(title_value)
            or full_stop_boundary(title_value) is not None)


def has_hoistable_boundary(value: str) -> bool:
    """A `:`, `?` or `!` with something after it to shorten the title TO.

    Maintainer's ruling, 2026-08-02. A title whose only mark is the closing
    question mark -- "When Is the Brilliant Style Not the Brilliant Style?" --
    has no shortened form: the guidelines say a Shorttitle is the title "up to
    the mark", and here that is the whole title. Two entries had already
    resolved it by storing a Shorttitle byte-identical to the Title, which
    shortens nothing. Such a title is now treated exactly like one carrying no
    mark at all, which is the redundant case.
    """
    for m in BOUNDARY_MARK.finditer(value):
        if value[m.end():].strip().strip("}").strip():
            return True
    return False


def shorttitle_verdict(entry: Entry, title_value: str, already_split: bool) -> str:
    """`earned` | `redundant` | `deferred`, for an entry that HAS a Shorttitle.

    `deferred` means the Title still carries a top-level colon: the splitter will
    act on it, and the disposition follows from that, not from here.
    """
    if not already_split and keeps_shorttitle(entry, title_value):
        return "earned"
    if already_split or not colon_at_top_level(title_value):
        return "redundant"
    return "deferred"


def url_is_earned(entry: Entry) -> bool:
    """True where the entry's `Url` is the locator biblatex-chicago would print.

    The one-canonical-locator rule of 2026-08-01, not the old test by entry type:
    Chicago cites a DOI in preference to a URL, so a `Url` beside a `Doi` is
    redundant; where there is no DOI the address is the only locator the style
    has, so it stays whatever the type.
    """
    sub = entry.get("entrysubtype")
    online_ref = (
        entry.etype in ("inreference", "reference")
        and sub is not None
        and sub.value.strip().lower() == "online"
    )
    return (entry.etype == "online" or online_ref
            or not (entry.has("date") or entry.has("year"))
            or not entry.has("doi"))


def run_rules(entries):
    findings = {}

    def hit(rule, key, detail=""):
        findings.setdefault(rule, []).append((key, detail))

    for e in entries:
        # --- Tier A: unsplit title -------------------------------------
        for tf in TITLE_FIELDS:
            f = e.get(tf)
            if not f:
                continue
            hits = colon_at_top_level(f.value)
            subf = {"title": "subtitle", "booktitle": "booksubtitle",
                    "maintitle": "mainsubtitle"}[tf]
            if hits and not e.has(subf):
                rule = f"unsplit-{tf}"
                if e.etype == "review":
                    rule = f"unsplit-{tf}-REVIEW(exempt?)"
                detail = f"{len(hits)} colon(s)"
                if len(hits) > 1:
                    detail += " MULTI"
                hit(rule, e.citekey, detail)

        # --- Redundant / missing shorttitle ----------------------------
        # Both tests defer to the shared predicates above. Testing "has no
        # colon" here instead -- as this rule did until 2026-08-02 -- inflated
        # `shorttitle-missing` to 1,730 and `shorttitle-redundant` to 216, the
        # latter naming precisely the entries the normalizer correctly keeps.
        st = e.get("shorttitle")
        t = e.get("title")
        if st and t:
            verdict = shorttitle_verdict(e, t.value, e.has("subtitle"))
            if verdict == "redundant":
                hit("shorttitle-redundant", e.citekey, t.value[:50])
            # A Shorttitle equal to the Title shortens nothing. It slips past
            # the redundancy rule because keeps_shorttitle sees a boundary mark
            # and says "earned" -- true of the mark, false of this title, whose
            # only mark is the final `?` with nothing after it to hoist.
            if _flatten(st.value) == _flatten(t.value):
                hit("shorttitle-equals-title", e.citekey, t.value[:60])
            hits = colon_at_top_level(t.value)
            if hits:
                pre = t.value[: hits[0]].strip()
                if pre and st.value.strip() != pre:
                    hit("shorttitle-mismatch", e.citekey,
                        f"{st.value[:40]!r} vs {pre[:40]!r}")
        # `and not e.has("subtitle")`: an entry must never carry both. Where a
        # Subtitle exists the Title is already the short form and short notes
        # fall back to it, so there is nothing for a Shorttitle to do. Omitting
        # this test made the rule ask for two Shorttitles that would have
        # violated the never-both rule the moment they were written.
        if t and not st and not e.has("subtitle") and keeps_shorttitle(e, t.value):
            # @Review is asymmetric: keeps_shorttitle answers "keep the one it
            # has?", and for a review that is unconditionally yes because the
            # Title encodes the reviewed work. Repurposed as "should it have
            # one?" that flags every review without a Shorttitle -- a different
            # finding from the Tier A sense, so it gets its own bucket.
            rule = ("shorttitle-missing-REVIEW" if e.etype == "review"
                    else "shorttitle-missing")
            hit(rule, e.citekey, f"{word_count(t.value)} words: {t.value[:40]}")

        # --- Range punctuation -----------------------------------------
        for rf in RANGE_FIELDS:
            f = e.get(rf)
            if f and BAD_RANGE.search(f.value):
                hit("range-punctuation", e.citekey, f"{rf}={f.value[:40]}")

        # --- Forbidden fields ------------------------------------------
        for f in e.fields:
            if f.key in FORBIDDEN:
                hit("forbidden-field", e.citekey, f.key)
        if e.has("keywords"):
            hit("keywords-present(DECISION)", e.citekey, "")

        # --- Url placement ---------------------------------------------
        # One canonical locator per entry, not the old test by entry type,
        # which flagged 263 entries the relaxed policy of 2026-08-01 permits.
        url = e.get("url")
        if url and not url_is_earned(e):
            hit("url-misplaced", e.citekey, f"{e.etype}, has doi")
        if e.etype in ONLINE_OK_TYPES and not url:
            hit("online-without-url", e.citekey, "")
        if not e.has("date") and not e.has("urldate"):
            hit("undated-no-urldate", e.citekey, e.etype)

        # --- A value in the wrong field ----------------------------------
        # Nothing in Tier A checks whether a value BELONGS in the field that
        # holds it. Smalley1997 carries a page range in `Volume`; Williams1976
        # carries one in `Volumes`, the field meaning *number of volumes in a
        # set*. The elided-range expansion then applied the literal-field rule
        # correctly to both, which made the corruption look deliberate.
        #
        # Precision matters here: `Number = {1--2}` is house style for a double
        # issue and must not be reported. The discriminators are the field's own
        # meaning and the absence of the field the value probably belongs in.
        for nf in ("volumes", "volume", "number"):
            f = e.get(nf)
            if not f:
                continue
            m = WHOLE_NUMERIC_RANGE.match(f.value)
            if not m:
                continue
            lo, hi = int(m.group(1)), int(m.group(2))
            detail = (f"{nf}={f.value.strip()} [{e.etype}"
                      f"{'' if e.has('pages') else ', NO pages'}"
                      f"{'' if e.has('number') or nf == 'number' else ', no number'}]")
            if nf == "volumes":
                # A count cannot be a range. Always wrong.
                hit("range-in-count-field", e.citekey, detail)
            elif not e.has("pages") and (hi - lo) >= 3:
                # A wide range with no Pages field is the Smalley shape: the
                # page range has been parked in a numbering field.
                hit("range-in-numbering-field", e.citekey, detail)
            elif nf == "number":
                hit("number-range(double-issue?)", e.citekey, detail)
            else:
                hit("volume-range-REVIEW", e.citekey, detail)

        # `Issuetitle` is the *title* of a themed issue -- "The Baroque Body",
        # not "49". A bare number there is the tell for a whole field set shifted
        # one place left: volume -> issuetitle, number -> volume, pages -> number.
        it = e.get("issuetitle")
        if it and re.match(r"^\s*\d+\s*$", it.value):
            g = lambda k: (e.get(k).value.strip() if e.get(k) else "-")  # noqa: E731
            hit("numeric-issuetitle(rotation?)", e.citekey,
                f"issuetitle={g('issuetitle')} volume={g('volume')} "
                f"number={g('number')} pages={g('pages')}")

        # --- Text doubled by a botched import ----------------------------
        # Sibling of the rotation above, same root cause and same disguise: the
        # value parses, renders, and reads as an over-long title. A repeated
        # five-word run is the discriminator -- four words catches genuine
        # anaphora ("The Washing of the Word, the Washing of the World").
        for tf in ("title", "subtitle", "booktitle", "booksubtitle"):
            f = e.get(tf)
            if f and repeated_ngram(f.value):
                hit("doubled-text-in-title", e.citekey, f"{tf}: {f.value[:60]}")

        # --- Series / Number -------------------------------------------
        s = e.get("series")
        if s and SERIES_DIVISION.search(unwrap(s.value)):
            hit("series-carries-division", e.citekey, s.value[:60])
        num = e.get("number")
        if s and num and num.value.strip() and num.value.strip() in s.value:
            hit("number-duplicated-in-series", e.citekey, num.value[:20])

        # --- Stamps ------------------------------------------------------
        if not e.has("date-added") or not e.has("date-modified"):
            hit("missing-stamps", e.citekey, "")

        # --- Field-name casing -------------------------------------------
        for f in e.fields:
            if f.name != f.key:
                hit("field-name-casing", e.citekey, f.name)
                break

        # --- Language markers --------------------------------------------
        # Two distinct populations, and the second is the larger one the rule
        # could not see: a title already wrapped in \foreignlanguage but with no
        # Langid recorded. extraction-rules.md wants both -- the wrapper for typography,
        # Langid for sorting and for tools that read it -- so a wrapper alone is
        # a real gap, not a pass.
        t = e.get("title")
        if t and not e.has("langid"):
            # The wrapper must cover the WHOLE title. A `\foreignlanguage` round
            # part of it marks an embedded foreign phrase -- most often the
            # reviewed work's title in a `\bibstring{reviewof}` construction --
            # and says nothing about the language of the entry itself. Rammos2018
            # is an English review in Music & Letters of a French book; giving it
            # Langid = {french} was the error the maintainer caught, so the rule
            # must not ask for it back.
            # `unwrap` also strips \mkbibquote and \mkbibemph, so testing it
            # alone catches every English title that happens to sit inside a
            # quotation -- 49 of them. The wrapper has to be \foreignlanguage
            # specifically, and it has to be the outermost one.
            # ADVISORY, not a demand. A foreign-wrapped title is evidence about
            # the *string*, never proof about the *entry*, and the assumption
            # that the two coincide has been falsified twice: Rammos2018 is an
            # English review of a French book, and Miucci2023 is a predominantly
            # Anglophone journal whose series name happens to be German. Both
            # correctly carry a wrapper and NO Langid. So this reports a title
            # worth a glance; it does not say a Langid is missing.
            if "\\foreignlanguage" in t.value:
                whole = (t.value.strip().startswith("\\foreignlanguage{")
                         and unwrap(t.value) != t.value.strip())
                hit("foreign-text-in-title(langid?)", e.citekey,
                    f"{'whole title' if whole else 'embedded phrase'}: {t.value[:44]}")
            elif substantive_non_ascii(t.value) and not looks_english(t.value):
                hit("non-ascii-no-langid", e.citekey,
                    f"{''.join(sorted(set(substantive_non_ascii(t.value))))[:12]} | "
                    f"{t.value[:40]}")

        # --- PDF extraction artefacts ------------------------------------
        # A typographic ligature is a glyph, not a character: "Eﬃcient" with
        # U+FB03 is what a PDF copy-paste leaves behind. It renders acceptably
        # and so survives every other check, but it defeats search, sorting and
        # hyphenation. Same family as the `hĴp://` and `hps://` URLs already on
        # the url-malformed list, where the tt ligature was mangled or dropped.
        for f in e.fields:
            if f.key.startswith(("bdsk-", "local-url", "remote-url",
                                 "devonthink", "abstract", "keywords")):
                continue
            m = LIGATURE.search(f.value)
            if m:
                hit("ligature-artefact", e.citekey,
                    f"{f.key}: {m.group(0)!r} in "
                    f"{f.value[max(0, m.start() - 24):m.start() + 24]}")

        # --- Truncated values --------------------------------------------
        # A parenthesis that opens and never closes is the signature of a value
        # cut off in transit. Eight fields carried one, and none was visible any
        # other way: they parse, they compile, and they read as slightly odd
        # titles. `Goebl2014`'s doi is the mirror image -- a stray `2014)` at
        # the front, the tail of a citation string pasted in with it.
        for f in e.fields:
            if f.key.startswith(("bdsk-", "local-url", "remote-url",
                                 "devonthink", "keywords", "abstract", "annote")):
                continue
            for opener, closer in (("(", ")"), ("[", "]")):
                if f.value.count(opener) != f.value.count(closer):
                    hit("unbalanced-delimiter", e.citekey,
                        f"{f.key}: {f.value.count(opener)}x{opener} "
                        f"{f.value.count(closer)}x{closer} -- {f.value[:52]}")

        # --- LaTeX accent macros -----------------------------------------
        # This library writes accented letters as Unicode; a `\"{}`-style macro
        # is a leftover from some earlier encoding and worth reporting on sight,
        # because a misapplied one is invisible in the .bib and only shows on
        # the page. `Vanhande\"{l}` put a diaeresis on an `l` -- not a letter in
        # any language -- and rendered as `Vanhandel,̈ ...`. It surfaced only
        # when the SHORT-note form was compiled, which is the form the
        # maintainer actually cites with.
        for f in e.fields:
            if f.key.startswith(("bdsk-", "local-url", "remote-url",
                                 "devonthink", "abstract", "annote")):
                continue
            for m in ACCENT_MACRO.finditer(f.value):
                impossible = m.group(2).lower() in "bcdfghjklmnpqrstvwxz" \
                    and m.group(1) == '"'
                hit("accent-macro" + ("-IMPOSSIBLE" if impossible else ""),
                    e.citekey, f"{f.key}: {m.group(0)!r} in {f.value[:44]}")

        # --- Macros called with the wrong number of arguments -------------
        # `\foreignlanguage` takes TWO. Written with one, it grabs whatever
        # token follows, which is either loud or silent depending on what that
        # is. Loud: `\foreignlanguage{ngerman} \mkbibquote{Und so weiter}`
        # swallows the macro and strands its braces — csquotes reports
        # "unbalanced groups" and the build stops. Silent, and worse:
        # `\foreignlanguage{italian}Andante con variazioni` takes only the `A`,
        # so every letter but the first is set in the wrong language, with no
        # error at all. Both shapes were in the library; only the first was
        # findable any other way.
        for f in e.fields:
            if f.key.startswith(("bdsk-", "local-url", "remote-url",
                                 "devonthink", "keywords", "abstract")):
                continue
            for m in TWO_ARG_MACRO.finditer(f.value):
                hit("macro-missing-argument", e.citekey,
                    f"{f.key}: {f.value[max(0, m.start() - 12):m.end() + 30]}")

        # --- Macros the style does not define ----------------------------
        # `\reviewof{...}` looks entirely plausible -- `reviewof` IS a name in
        # biblatex-chicago -- but only as a bibstring and a relatedtype. There
        # is no such command, so the entry is a build-breaker. It hid in
        # `shorttitle` and `titleaddon` after the `title` occurrences were
        # fixed, which is why this scans every field rather than the titles.
        for f in e.fields:
            if f.key.startswith(("bdsk-", "local-url", "remote-url",
                                 "devonthink", "abstract")):
                continue
            for m in UNDEFINED_MACRO.finditer(f.value):
                hit("undefined-macro", e.citekey,
                    f"{f.key}: {m.group(0)} -- did you mean "
                    f"\\bibstring{{{m.group(1)}}}?")

        # --- Commands off the list ---------------------------------------
        # Every field, the protected ones included: TeX typesets them all.
        for f in e.fields:
            foreign = foreign_commands(f.value)
            if foreign:
                hit("foreign-command", e.citekey, f"{f.key}: {' '.join(foreign)}")

        # --- Straight quotes in title ------------------------------------
        if t and re.search(r"(?<![A-Za-z])['\"]", t.value) and "\\mkbibquote" not in t.value:
            hit("raw-quotes-in-title", e.citekey, t.value[:50])

        # --- Unparsable date -----------------------------------------------
        # A title in `date` (Rimsky1952, 2026-09) or `\bibstring{nodate}`
        # there (six entries) compiles cleanly and prints no date at all.
        for df in DATE_FIELDS:
            f = e.get(df)
            if f and date_value_invalid(f.value):
                rule = ("nodate-in-date" if df == "date" and NODATE_VALUE.match(f.value)
                        else "date-not-iso")
                hit(rule, e.citekey, f"{df}: {f.value[:50]}")

        # --- Missing date --------------------------------------------------
        if not e.has("date") and not e.has("year"):
            hit("no-date", e.citekey, e.etype)

    return findings


PROTECTED_NOTE = """
Fields the audit deliberately never inspects or proposes changing
(user-protected): reference, date-added, date-modified, local-url*,
remote-url*, devonthink*, bdsk-file*, bdsk-url*, rating, read.
Note: `reference` appears in the plan's forbidden-fields check but the
user's protection instruction overrides it — it stays.
"""


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("path")
    ap.add_argument("--samples", type=int, default=5)
    ap.add_argument("--rule", help="show all offenders for one rule")
    args = ap.parse_args()

    with open(args.path, encoding="utf-8") as fh:
        text = fh.read()

    entries, opaque = scan(text)
    ok, why = roundtrip_ok(text, entries, opaque)

    print("=" * 72)
    print(f"AUDIT  {args.path}")
    print("=" * 72)
    print(f"round-trip byte equality : {'PASS' if ok else 'FAIL — ' + why}")
    print(f"entries parsed           : {len(entries)}")
    print(f"opaque spans (@comment,  : {len(opaque)}")
    print(f"  whitespace, preamble)")
    if not ok:
        print("\nAborting: the scanner cannot account for every byte, so no")
        print("finding below can be trusted. Fix the scanner first.")
        return 1

    types = Counter(e.etype for e in entries)
    print("\nentry types: " + ", ".join(f"{t}={n}" for t, n in types.most_common(12)))

    findings = run_rules(entries)

    if args.rule:
        rows = findings.get(args.rule, [])
        print(f"\nAll {len(rows)} offenders for rule '{args.rule}':\n")
        for k, d in rows:
            print(f"  {k:<28} {d}")
        return 0

    print("\n" + "-" * 72)
    print(f"{'rule':<36}{'count':>8}   sample keys")
    print("-" * 72)
    for rule, rows in sorted(findings.items(), key=lambda kv: -len(kv[1])):
        sample = ", ".join(k for k, _ in rows[: args.samples])
        print(f"{rule:<36}{len(rows):>8}   {sample}")
    print("-" * 72)
    print(PROTECTED_NOTE)
    return 0


if __name__ == "__main__":
    sys.exit(main())


def merged_fields(text: str, entries):
    r"""(citekey, field) pairs where two fields were run together.

    A field written without its trailing comma does not fail to parse -- the
    scanner simply runs its span on to the next comma and swallows whatever
    follows, so `author = {X}` + missing comma + `bookauthor = {Y}` becomes one
    `author` field and `bookauthor` disappears. Neither the span round-trip nor
    bibtool notices; biber sees an entry short of a name. Any tool that inserts
    or deletes fields must run this over its output.
    """
    bad = []
    # The lookahead is load-bearing. Consuming the opening `{` as part of the
    # field header -- which this pattern did until 2026-08-02 -- means the brace
    # never increments the depth, the closing `}` drives it to -1, and every
    # subsequent header is rejected by the `depth == 0` test. The function then
    # returns [] unconditionally: it reported clean on a synthetic entry whose
    # `bookauthor` had demonstrably been swallowed. A gate that cannot fail is
    # worse than no gate, because it is trusted.
    pat = re.compile(r"[{}]|\n\s*[A-Za-z][-A-Za-z0-9]*\s*=\s*(?=[{\"])")
    for e in entries:
        for f in e.fields:
            depth = hits = 0
            for m in pat.finditer(text[f.span[0]:f.span[1]]):
                t = m.group(0)
                if t == "{":
                    depth += 1
                elif t == "}":
                    depth -= 1
                elif depth == 0:
                    hits += 1
            # Every span opens with its own `name = {`, so one hit is normal
            # and only a SECOND one means a field was swallowed.
            if hits > 1:
                bad.append((e.citekey, f.name))
    return bad
