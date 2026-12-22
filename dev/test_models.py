#!/usr/bin/env python3
"""Self-tests for src/models.py: names become the latest IDs wherever a model
is configured, and every latest ID has a price. No API call: whether an ID
exists is not checked here."""
from __future__ import annotations

import sys
import tempfile
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "dev"))

import biblio_agent as ba  # noqa: E402
import estimate_cost  # noqa: E402
import models  # noqa: E402


def _load(**settings):
    with tempfile.TemporaryDirectory() as td:
        path = Path(td) / "config.yaml"
        path.write_text(yaml.safe_dump({"anthropic_api_key": "test", **settings}), encoding="utf-8")
        return object.__new__(ba.BiblioAgent).load_config(str(path))


def test_names_resolve_and_full_ids_stand():
    assert models.resolve("opus") == models.LATEST["opus"]
    assert models.resolve(" Sonnet ") == models.LATEST["sonnet"]
    assert models.resolve("claude-sonnet-4-6") == "claude-sonnet-4-6"
    assert models.resolve(None) is None


def test_config_names_resolve_everywhere():
    c = _load(model="opus", careful_model="claude-opus-5",
              interface={"window_models": ["sonnet", "claude-sonnet-4-6"]})
    assert c["model"] == models.LATEST["opus"] and c["careful_model"] == "claude-opus-5", c
    assert c["interface"]["window_models"] == [models.LATEST["sonnet"], "claude-sonnet-4-6"], c


def test_an_unset_config_gets_the_latest_and_medium_effort():
    c = _load()
    assert c["model"] == models.LATEST["sonnet"], c
    assert c["careful_model"] == models.LATEST["opus"], c
    assert c["effort"] == "medium", c


def test_a_null_effort_stays_null():
    assert _load(effort=None)["effort"] is None


def test_every_latest_model_has_a_price():
    missing = set(models.LATEST.values()) - set(estimate_cost.PRICING)
    assert not missing, missing


if __name__ == "__main__":
    tests = [v for k, v in sorted(globals().items()) if k.startswith("test_")]
    failed = 0
    for t in tests:
        try:
            t()
        except Exception as e:  # noqa: BLE001
            failed += 1
            print(f"  ✗ {t.__name__}: {e!r}")
    print(f"{failed}/{len(tests)} test(s) failed." if failed else f"All {len(tests)} model self-tests passed.")
    sys.exit(1 if failed else 0)
