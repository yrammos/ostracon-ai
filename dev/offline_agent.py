"""A BiblioAgent for the self-tests, built without any real API key.

The tests stub Claude, Gemini and the network, so they need no credentials.
load_config() would run the key commands of config.yaml all the same; here it
does not. Every other setting comes from the local config.yaml.

- Anthropic gets a placeholder: a call no test stubbed fails with a 401.
- ScrapingDog and Gemini get none, so neither is asked anything. A test that
  needs a Gemini key sets its own.
"""

from __future__ import annotations

import sys
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))

import biblio_agent  # noqa: E402

PLACEHOLDER = "placeholder-not-a-key"


def _placeholder_keys(config, environ=None):
    """Stands in for api_keys.resolve_api_keys(): runs no command."""
    config.update(anthropic_api_key=PLACEHOLDER, scrapingdog_api_key=None, gemini_api_key=None)
    return config


def offline_agent(config_path=ROOT / "config.yaml"):
    with mock.patch.object(biblio_agent, "resolve_api_keys", _placeholder_keys):
        return biblio_agent.BiblioAgent(str(config_path))
