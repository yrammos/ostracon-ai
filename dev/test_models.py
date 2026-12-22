#!/usr/bin/env python3
"""Self-tests for src/models.py and its use in _create(): a name becomes the
newest active model of its line, a full ID stands, and a 400 on a looked-up
model falls back to the known-good ID. Also what a model without a price does
to the cost reports. The client is a stub; its model list is constructed from
the Models API's documentation, not recorded."""
from __future__ import annotations

import io
import sys
import tempfile
import threading
from contextlib import redirect_stdout
from pathlib import Path
from types import SimpleNamespace

import yaml
from anthropic import BadRequestError
from anthropic.types import ModelInfo

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "dev"))
sys.path.insert(0, str(ROOT / "dev" / "eval"))

import biblio_agent as ba  # noqa: E402
import claude_search  # noqa: E402
import estimate_cost  # noqa: E402
import models  # noqa: E402
import run as eval_run  # noqa: E402


def _info(id, line, created, lifecycle="active"):
    # construct() is how the SDK builds a reply: undeclared fields are kept.
    return ModelInfo.construct(id=id, line=line, lifecycle=lifecycle, type="model",
                               display_name=id, created_at=f"{created}T00:00:00Z")


LISTED = [
    _info("claude-opus-new", "opus", "2027-01-02"),
    _info("claude-opus-old", "opus", "2026-01-02"),
    _info("claude-opus-withdrawn", "opus", "2027-02-02", "deprecated"),
    _info("claude-sonnet-old", "sonnet", "2026-01-02"),
    _info("claude-sonnet-new", "sonnet", "2027-01-02"),
    _info("claude-haiku-new", "haiku", "2027-01-02"),
    _info("claude-other", None, "2027-03-02"),
]


class Client:
    """The two endpoints used. `rejects`: IDs whose messages return a 400."""

    def __init__(self, listed=LISTED, rejects=()):
        self.listed, self.rejects = listed, rejects
        self.lookups, self.sent = 0, []
        self.models = SimpleNamespace(list=self._list)
        self.messages = SimpleNamespace(create=self._create)

    def with_options(self, **_):
        return self

    def _list(self, **_):
        self.lookups += 1
        if isinstance(self.listed, Exception):
            raise self.listed
        return iter(self.listed)

    def _create(self, **kwargs):
        self.sent.append(kwargs)
        if kwargs["model"] in self.rejects:
            raise BadRequestError("bad request", body=None, response=SimpleNamespace(
                status_code=400, request=None, headers={}))
        return SimpleNamespace(content=[], stop_reason="end_turn", usage=None)


def _agent(client):
    agent = object.__new__(ba.BiblioAgent)
    agent.config, agent.client, agent.usage = {}, client, []
    agent._local, agent.log = threading.local(), []
    agent._progress_callback = lambda message, level: agent.log.append((level, message))
    return agent


def _warnings(agent):
    return [m for level, m in agent.log if level == "warning"]


def _raises_400(agent, model):
    try:
        agent._create("extraction", 100, model=model, messages=[])
    except BadRequestError:
        return True
    return False


def _load(**settings):
    with tempfile.TemporaryDirectory() as td:
        path = Path(td) / "config.yaml"
        path.write_text(yaml.safe_dump({"anthropic_api_key": "test", **settings}), encoding="utf-8")
        return object.__new__(ba.BiblioAgent).load_config(str(path))


def test_config_keeps_names_and_full_ids_without_a_lookup():
    c = _load(model=" Opus ", careful_model="claude-opus-5",
              interface={"window_models": ["Sonnet", "claude-sonnet-4-6"]})
    assert c["model"] == "opus" and c["careful_model"] == "claude-opus-5", c
    assert c["interface"]["window_models"] == ["sonnet", "claude-sonnet-4-6"], c
    assert not models._ids


def test_an_unset_config_gets_the_default_names_and_medium_effort():
    c = _load()
    assert (c["model"], c["careful_model"], c["effort"]) == ("sonnet", "opus", "medium"), c


def test_a_null_effort_stays_null():
    assert _load(effort=None)["effort"] is None


def test_a_name_becomes_the_newest_active_model_with_one_lookup():
    client, log = Client(), []
    got = [models.resolve(n, client, lambda *a: log.append(a)) for n in ("opus", " Sonnet ", "haiku", "opus")]
    assert got == ["claude-opus-new", "claude-sonnet-new", "claude-haiku-new", "claude-opus-new"], got
    assert client.lookups == 1
    assert [level for _, level in log] == ["info"], log


def test_a_full_id_is_never_looked_up():
    client = Client()
    assert models.resolve("claude-sonnet-4-6", client) == "claude-sonnet-4-6"
    assert models.resolve(None, client) is None and client.lookups == 0


def test_without_a_client_a_name_is_its_known_good_id():
    assert models.resolve("opus") == models.KNOWN_GOOD["opus"] and not models._ids


def test_a_failed_lookup_uses_the_known_good_ids_and_is_not_repeated():
    # The second list is what an API or SDK without the two fields would give.
    for listed in (OSError("offline"), [ModelInfo.construct(id="claude-opus-new", created_at="2027-01-02T00:00:00Z")]):
        models._ids.clear()
        agent = _agent(Client(listed))
        got = [models.resolve(n, agent.client, agent._log) for n in models.KNOWN_GOOD]
        assert got == list(models.KNOWN_GOOD.values()), got
        assert agent.client.lookups == 1 and len(_warnings(agent)) == 1, agent.log


def test_a_line_the_api_does_not_list_keeps_its_known_good_id():
    agent = _agent(Client([m for m in LISTED if m.line != "haiku"]))
    assert models.resolve("haiku", agent.client, agent._log) == models.KNOWN_GOOD["haiku"]
    assert models.resolve("opus", agent.client, agent._log) == "claude-opus-new"
    assert "haiku" in _warnings(agent)[0] and "opus" not in _warnings(agent)[0], agent.log


def test_create_sends_and_records_the_looked_up_id():
    agent = _agent(Client())
    agent._create("type-search", 100, model=claude_search.MODEL, messages=[])
    assert agent.client.sent[0]["model"] == agent.usage[0]["model"] == "claude-haiku-new", agent.usage


def test_a_400_on_a_looked_up_model_falls_back_for_the_rest_of_the_process():
    agent = _agent(Client(rejects=["claude-haiku-new"]))
    for _ in range(2):
        agent._create("type-choice", 100, model="haiku", messages=[], **claude_search.FOLLOW_UP)
    known = models.KNOWN_GOOD["haiku"]
    first, retry, later = agent.client.sent
    assert [first["model"], retry["model"], later["model"]] == ["claude-haiku-new", known, known]
    assert {**first, "model": known} == retry   # only the model differs
    assert [u["model"] for u in agent.usage] == [known, known], agent.usage
    assert len(_warnings(agent)) == 1 and "claude-haiku-new" in _warnings(agent)[0], agent.log
    assert models.resolve("opus", agent.client) == "claude-opus-new"


def test_a_second_400_is_raised():
    agent = _agent(Client(rejects=["claude-opus-new", models.KNOWN_GOOD["opus"]]))
    assert _raises_400(agent, "opus") and len(agent.client.sent) == 2


def test_a_400_on_a_pinned_or_known_good_id_is_raised_without_a_retry():
    # The first is pinned to the very ID that the name has.
    for model, client in (("claude-opus-new", Client(rejects=["claude-opus-new"])),
                          ("opus", Client(OSError("offline"), rejects=[models.KNOWN_GOOD["opus"]]))):
        models._ids.clear()
        agent = _agent(client)
        assert _raises_400(agent, model) and len(client.sent) == 1, (model, client.sent)


def test_every_known_good_model_has_a_price():
    missing = set(models.KNOWN_GOOD.values()) - set(estimate_cost.PRICING)
    assert not missing, missing


def _record(model):
    return {"call": "extraction", "model": model, "input": 1_000_000, "output": 0,
            "cache_write": 0, "cache_read": 0, "web_searches": 0}


def test_a_model_without_a_price_reports_tokens_and_cost_unknown():
    usage = {"A": [_record("claude-opus-new")], "B": [_record(models.KNOWN_GOOD["haiku"])]}
    out = eval_run.format_usage(usage, "5m")
    assert "claude-opus-new (1 calls)" in out and "input 2,000,000" in out, out
    assert "cost unknown: no price for claude-opus-new" in out and "measured cost" not in out, out
    assert estimate_cost.usage_cost(usage["A"]) is None
    # --budget counts it at the dearest rates on record.
    top = max(p[0] for p in estimate_cost.PRICING.values())
    assert abs(estimate_cost.usage_cost(usage["A"], unpriced=estimate_cost.dearest_rates()) - top) < 1e-9


def test_a_priced_run_reports_its_cost_and_models():
    out = eval_run.format_usage({"A": [_record(models.KNOWN_GOOD["sonnet"])]}, "5m")
    assert "measured cost: $2.00" in out and models.KNOWN_GOOD["sonnet"] in out, out


def test_the_estimate_prints_tokens_without_a_price():
    tokens = {"static": 1234, "static_chars": 4000, "components": [], "extraction": 1, "audit": 1, "merge": 1}
    for markdown in (False, True):
        out = io.StringIO()
        with redirect_stdout(out):
            estimate_cost.report(tokens, "claude-opus-new", markdown)
        assert "cost unknown" in out.getvalue() and "1,234" in out.getvalue(), out.getvalue()


if __name__ == "__main__":
    tests = [v for k, v in sorted(globals().items()) if k.startswith("test_")]
    failed = 0
    for t in tests:
        models._ids.clear()
        try:
            t()
        except Exception as e:  # noqa: BLE001
            failed += 1
            print(f"  ✗ {t.__name__}: {e!r}")
    print(f"{failed}/{len(tests)} test(s) failed." if failed else f"All {len(tests)} model self-tests passed.")
    sys.exit(1 if failed else 0)
