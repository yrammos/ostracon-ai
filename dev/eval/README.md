# Evaluation harness

Measures whether an entry is right, rather than just what a run costs
(`NOTES.md` already covers the latter). See
[Issue #6](https://github.com/yrammos/ostracon-ai/issues/6).

```bash
python3 dev/eval/run.py                       # score dev/eval/sample/ against dev/eval/expected.bib
python3 dev/eval/run.py --model opus           # score with a different model
python3 dev/eval/run.py --model opus --effort high  # default effort: medium
python3 dev/eval/run.py --json out.json        # also persist per-field expected/produced values
python3 dev/eval/run.py --rescore              # re-score dev/eval/last-run/, no API call
python3 dev/eval/run.py --only Foo2019,Bar2020 # extract/score only these citekeys
python3 dev/eval/test_eval.py                  # exercise the harness itself, no sample/API needed
```

`--only` restricts a live run to the named citekeys - for a targeted
diagnostic (does fixing X also fix this one entry?) without paying to
re-extract the other 50-odd.

`--json` exists because the console report only carries aggregate counts - the
actual string behind a `different` or `spurious` verdict is otherwise gone the
moment the process exits, and this makes live API calls, so a run is not worth
repeating just to see a value that scrolled past.

Every live run also saves each produced entry to `last-run/<citekey>.bib` as
it's produced, whether or not it scored well - a failed extraction is saved
too, as a `% extraction failed: ...` comment, and its cause is printed to
stderr rather than left sitting unseen in the return value (run 1 reported
three blank `(no entry produced)` failures with the actual cause - a missing
tesseract language pack - never surfaced anywhere). `--rescore` reads that
directory back and scores against it instead of running the pipeline again:
re-scoring and re-extracting are different operations, and only the second
costs money or needs `biblio_agent`/`config.yaml`/`anthropic` at all. Useful
after a `scorer.py` or `expected.bib` change that shouldn't need fresh
extractions to check.

A live run also sets `interactive_ocr: false` for the duration, so a scanned
sample source can't stall an unattended run on the OCR-language dropdown -
each source's own `Langid` in `expected.bib` stands in as the hint (see
`ocr_language_hint()`), falling back to `default_ocr_language` where absent
or unmapped.

A live run also prints the tokens and **measured** cost of its API calls
(first source, which pays the prompt-cache write, apart from the mean of the
rest) and the ID of each model used; `--json` stores each source's per-call
usage, model ID included, under `usage`. Prices come from `PRICING` in
`dev/estimate_cost.py`; a model missing there gives "cost unknown".

## How it fits together

- [`select_sample.py`](select_sample.py) - builds `sample/` and
  `expected.bib` together from `biblio.bib`, a stripped copy of the
  library placed by hand and gitignored because it quotes the library (see
  `.gitignore`). Stratifies by entry type and feature coverage, resolves
  each candidate's attachment via `populate_sample.py`'s
  `resolve_attachment()`, and copies only entries with a live source
  predating the pipeline - so every `expected.bib` entry is ground truth
  written before extraction existed, not a catalogue lookup.
  `dev/eval/biblio.bib` must exist before running it.
- [`sample/`](sample/) - real sources plus `manifest.json`, the list
  connecting each source file to a citekey. See `sample/README.md` for its
  format. Empty until populated by `select_sample.py`.
- [`expected.bib`](expected.bib) - one ground-truth entry per citekey in
  the manifest, copied from `biblio.bib` by `select_sample.py` less the
  private bookkeeping fields (`strip_private_fields()`), since this file is
  published with the repository.
  Empty until populated that way.
- [`run.py`](run.py) - for each manifest item with both a source file and a
  matching `expected.bib` entry: runs the real extraction pipeline on the
  source, parses its output, and scores it against the expected entry.
- [`scorer.py`](scorer.py) - the actual field-by-field comparison: for every
  field in the expected entry, whether the pipeline's output has it and
  matches (`exact`), has it but disagrees (`different`), or lacks it
  (`missing`); plus any field the output has that the expected entry
  doesn't (`spurious`). Entry-type correctness is reported separately from
  the field tally, since a wrong type invalidates everything else the entry
  got right.
- [`test_eval.py`](test_eval.py) - runs `scorer.py` and `run.py`'s
  orchestration (`evaluate()`) against a synthetic fixture pair built at
  test time, with the extraction step stubbed out. Makes no API call, reads
  no real sample, and needs no `config.yaml` - so it can run (and does run,
  as part of reviewing any change here) with nothing populated yet.

Re-scoring is meant to be cheap enough to run after any `CLAUDE.md` edit -
that's the entire point of having this harness rather than an impression.

## Reading a report

```
Entry type: 8/10 correct (80%)
  Foo2019: expected 'incollection', got 'article'

Field-level results:

Field    Exact  Different  Missing  Spurious
-------  -----  ---------  -------  --------
author   9      0          1        0
title    10     0          0        0
```

A wrong entry type is called out by name, since everything else scored for
that entry is downstream of a wrong assumption about what kind of source it
is. Field counts run across every scored entry regardless of its type
verdict - "ninety per cent correct" hides whether the tenth is a page range
or an author, which is exactly what this table is for.

## What this harness cannot measure

It scores fields against ground truth. **Confidence is not a field.** An entry
can score fully correct while carrying a review flag it should not, or missing
one it should, and nothing here will notice either way.

That is not hypothetical: BibDesk's amber colouring was inert for every entry
and every source type from 2026-07-30 until 2026-08-29, and no run of this
harness was capable of reporting it (Issue
[#17](https://github.com/yrammos/ostracon-ai/issues/17)). A change
to the flagging mechanism therefore needs its own tests -
`dev/test_biblio_agent_markers.py` and `dev/test_extract_pages.py` - and, where
BibDesk itself is involved, an import done by hand. A green report here is
silent on all of it.

Two manifest keys mark sample entries no extraction can score at all, for two
different reasons - `container_source` (the file is the whole volume, the entry
is one chapter of it) and `insufficient_source` (the right file, yielding almost
no text). Neither changes scoring by itself. A third key, `excluded`, does: an
entry carrying it is neither extracted nor scored, and is listed among the
report's warnings. Since 2026-11-03 `select_sample.py` keeps such entries out
of a sample in the first place: a part (chapter, preface, reference article)
whose file is the whole volume is never a candidate, nor is an entry the
template shows the model as a worked example. See
[`sample/README.md`](sample/README.md).

**Nor can it tell a field read from the source apart from one the model
recalled.** Both score `exact`. The harness compares strings; it has no view of
where a value came from, so a correct guess and a correct reading are worth the
same to it.

Gollin2011a is the worked example. Its source is three pages of glossary text,
and of the six values in the ground-truth entry, **five appear nowhere in the
PDF** - not `Oxford Handbook`, not `Neo-Riemannian`, not `Oxford University
Press`, not `Oxford`, not `2011`, not `579`. Only the page-3 running header
(`GLOSSARY 581`) is actually in the file. The 2026-08-29 baseline scored this
entry as correct; it was correct by recollection.

So **a fall in `exact` is not necessarily a regression.** A change that stops
the model supplying values the source does not contain will score as a loss on
every entry whose ground truth was only ever reachable by supplying them. This
bears directly on how the `exact 249 -> 240` in
[`baselines/2026-08-29-integration.md`](baselines/2026-08-29-integration.md) is
read: part of that -9 is the pipeline declining to guess, and the table cannot
say which part. Read `spurious` and `missing` alongside it, and read the entries
themselves before calling any of it a regression.

The grounding audit (`verify_and_flag_recollection()`) is the mechanism that
does know the difference, and its verdict reaches BibDesk as a colour rather
than the report - which is the previous point again, from the other side.

## Corrections

`expected.bib` is edited by the maintainer only. It is the one file here
whose plausible-looking error is invisible, because everything else in this
harness is measured against it.

`expected.bib` entries are copied (less private bookkeeping fields) from `biblio.bib` by
`select_sample.py` - they're ground truth by provenance (written before the
pipeline existed), not by construction, so a hand error in the source
library still reaches `expected.bib` unchanged. Found and fixed by hand,
checked against the physical source, never automatically:

| Date | Citekey | Field | Change | Reason |
|---|---|---|---|---|
| 2026-08-29 | Drabkin1983 | Title | `Riemman`→`Riemann`, `Kunth`→`Kurth` | Misspelled names; both spelled correctly elsewhere in this same sample and in the pipeline's own output for this entry. |
| 2026-08-29 | Dunsby2020 | Title | `piano`→`Piano`, `Op. 27`→`Op.~27` | Chicago title case (`Piano` is a noun, not a function word) and the house `~` non-breaking space before an opus number - CLAUDE.md rules `expected.bib` itself hadn't been swept for. |
| 2026-08-29 | Menke2004 | Author | `Johaness`→`Johannes` | Misspelled given name, found via the `author` field's run-1/run-2 comparison in `dev/eval/baselines/2026-08-29.md`; correctly spelled in the pipeline's own output for this entry. |
| 2026-08-29 | Cavell1969a | Pages | `180-2012`→`180-201` | Typo: the source runs to 197 pages, so the range was impossible on its face. Reported as #20. |
| 2026-08-29 | Arndt2014 | Title | `Robert P. Morgan`→`Robert~P. Morgan` | Internal inconsistency: the same file wrote `Lee~A. Rothfarb`, so no output could score exact on both. Settled on the unspaced-tie form throughout. Reported as #24. |
| 2026-09-19 | Rimsky1952 | Title, Date, Author | Title and Date swapped back; trailing ` and` dropped from Author | Title held `1952` and Date the book's title, which biber discards as an invalid date. Taken from the maintainer's own correction in the library (date-modified 2026-09-19). |
| 2026-11-03 | 54 English-language entries | Langid | Added `american` to 50; `ngerman`→`american` on Lewin2006a, Laufer1981, Finson1993, Drabkin1983 | House rule from #63: every entry carries `Langid`, English ones `american`. The four are English texts (a chapter and three reviews of German books) that `ngerman` was setting in German: Drabkin1983 printed "Rezension des … von … Nr." Maintainer's list. |
| 2026-11-03 | all 61 | all | Re-copied verbatim from `biblio.bib` after the maintainer's 2026-11-02 cleanup, matched by `devonthink` URI; the `Langid = {american}` ruling above re-applied where the library does not carry it yet | Maintainer's request. Bibliographic changes: `journaltitle`→`journal` (the library's form; scored as one field, see `FIELD_ALIASES` in `scorer.py`); field corrections in Bjork2013 (publisher), Byom2023 (institution), Cavell1969a (location), Kaldis2013 (publisher), Meeus1980 and Menke2004 (location, publisher), Monelle2008 (date, eventdate, publisher), Motte2004, Schachter2000 and Weber1842 (publisher), Schenker1994a (location, title), Schenker1987b (volume), ScienceDirect2020 (urldate), Vasdekis (year), Zemtsovsky2016 (location); two keys changed, `Schenker1987`→`Schenker1987b` and `ScienceDirect0`→`ScienceDirect2020` (manifest updated; outputs archived before this date are filed under the old keys). |
| 2026-11-03 | all 61 | `local-url*`, `devonthink*`, `keywords`, `bdsk-*`, `reference`, `rating` | Removed (399 fields) | Private bookkeeping (local file paths, DEVONthink links, personal keywords and ratings) in a public file. The scorer already ignored every one, so scores are unchanged (re-scored the 2026-11-03 run: identical). `date-added` kept as the identifier for matching back to the library. |
| 2026-11-03 | the sample | all | Replaced: 172 entries (seed 11, `--n 180`) drawn from the cleaned library, in place of 61 (seed 7). The selector now skips whole-volume files for part entries (195 such candidates) and the template's worked examples (13); 14 entries recur from the old sample. Baselines before this date refer to the old sample. | The maintainer's decision, for resolution: with 57 scored entries, run-to-run noise (about ±2 types) was the size of the effects being measured. |
| 2026-11-03 | Nattiez2019, Guettler2017→Guettler2013, Tarasti2012b→Tarasti2015 | pages; citekey | Re-copied from the library after the maintainer's corrections: `pages = 203-2017`→`203-217`; two citekeys renamed to match their dates (manifest updated). Matched by `date-added`, or by title where `date-added` was not unique. | The selector's consistency flags, resolved by the maintainer. |
| 2026-11-04 | Tarasti2015 | type; booktitle, chapter, date, location, publisher | `@inbook`→`@unpublished`, the five fields removed. The source is an undated pre-publication draft (no imprint, date or container on it) of the chapter later published in *Sein und Schein* (2015); the library keeps `@inbook` for the published chapter. | The maintainer's ruling: the copy given to the pipeline decides the type, so the eval does not ask it to defy its evidence. Deliberately diverges from the library. |
| 2026-11-04 | Todd1994a, Fink2018a | all | Removed from `expected.bib` and the manifest; the sample is now 170. Each scan holds the volume's cover and table of contents but only a selection of its pages, so it presents itself as the whole volume while the library entry cites one chapter. | The maintainer's ruling: a source that misrepresents the item cannot be scored against it. |
| 2026-11-04 | Valle2019, Bjork2016 | all | Removed from `expected.bib` and the manifest; the sample is now 168. Each source is an unpublished manuscript of a work since published: Valle2019 in the SMC 2019 proceedings (Zenodo 10.5281/zenodo.3249425, ISBN 978-84-09-08518-7), Bjork2016 in *Musiikkikasvatus* 20, no. 1 (2017): 139–141 (Åbo Akademi research portal); both found by the attribute-search test. | The maintainer's ruling: a manuscript since published is dropped from the eval. |
| 2026-11-04 | Tarasti2015; Bokiau2012, Meeus2016a | all | Tarasti2015 removed, superseding its retyping above (a manuscript since published, like Valle2019 and Bjork2016). Bokiau2012 (conference paper, no proceedings) and Meeus2016a (seminar paper) added from the library as genuine `@unpublished` sources, private fields stripped as by `select_sample.py`; the sample is now 169. | The maintainer's ruling and choice of replacements. |
| 2026-11-04 | Chatelet1998 | all | Removed; the sample is now 168. Whether Urbanomic's "Documents" series is an online magazine (`@article`, `entrysubtype = {magazine}`) is a judgment neither the source nor the publisher's pages state. | The maintainer's ruling: an intrinsically ambiguous item does not belong in the eval. |
| 2026-11-04 | DeGroot2010 | booktitle | `How the West Has Won`→`How the West Was Won`, per Crossref (10.1163/ej.9789004184961.i-422) and the Brill chapter records; found by the attribute-search test. | The maintainer's approval; corrected in the library too. |
| 2026-11-04 | Jeong2017 | type; booktitle, date, eventdate, eventtitle, publisher, venue; note, location | `@unpublished`→`@inproceedings`. The paper's own first page: "Audio Engineering Society Conference Paper Presented at the Conference on Semantic Audio 2017 June 22 – 24, Erlangen, Germany … available in the AES E-Library"; the AES E-Library names the volume "Audio Engineering Society Conference: 2017 AES International Conference on Semantic Audio" (cited so by the authors' publication list and dblp). `note` and `location` became `eventtitle`, `eventdate` and `venue`. | The maintainer's revised policy (the work's type) and approval. The field layout is mine; the library entry is the maintainer's to settle. |
| 2026-11-04 | Plebuch2000, Bokiau2012, Sternin2015 | all | Removed; the sample is now 165. Gemini finds each published since the copy in the sample (Plebuch2000 in *C. P. E. Bach Studies*, 2006; Bokiau2012 in the IMSD 2012 proceedings; Sternin2015 in the BCMI 2015 proceedings); unverified. | The maintainer's ruling: drop rather than check now. |

Jeong2017's `Score-Informed`/`score-informed` disagreement is deliberately
*not* here: that one is the pipeline's error (a hyphenated-compound
title-case slip CLAUDE.md names explicitly), not a ground-truth defect.

## Model note

CLAUDE.md's own operator note on reference works applies here as everywhere
else: for a sample skewed toward Grove/Stanford Encyclopedia/Wikipedia-style
entries, run with `--model opus`.
