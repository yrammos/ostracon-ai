"""The Claude models in use, by name.

config.yaml and --model take a name ("opus", "sonnet", "haiku") or a full model
ID. An ID is sent as written. A name stands for the newest active model of its
line, which resolve() asks the Models API for, once per process, on first use.
"""
from __future__ import annotations

import sys
import threading

# Used when the lookup fails, or when the model it found returns a 400.
KNOWN_GOOD = {
    'opus': 'claude-opus-5-6',
    'sonnet': 'claude-sonnet-5-6',
    'haiku': 'claude-haiku-5-5',
}

_ids = {}   # name -> the ID in use; filled by the first lookup
_lock = threading.Lock()


def _stderr(message, level='info'):
    print(message, file=sys.stderr)


def _look_up(client, log):
    """name -> ID, for every name. Never raises."""
    newest = {}
    try:
        client = client.with_options(timeout=10, max_retries=1)
        for m in client.models.list(limit=1000):
            # An SDK that does not declare these two fields still carries them.
            line = getattr(m, 'line', None)
            if line in KNOWN_GOOD and getattr(m, 'lifecycle', None) == 'active':
                if line not in newest or m.created_at > newest[line].created_at:
                    newest[line] = m
        problem = "not in the Models API's answer"
    except Exception as e:  # noqa: BLE001 - the known-good IDs serve
        newest, problem = {}, f"model lookup failed ({type(e).__name__}: {str(e)[:120]})"
    ids = {name: newest[name].id if name in newest else known for name, known in KNOWN_GOOD.items()}
    missing = [name for name in KNOWN_GOOD if name not in newest]
    if missing:
        log(f"   ⚠️  {', '.join(missing)}: {problem}; using known-good IDs", 'warning')
    log("   Models: " + ", ".join(f"{name} = {i}" for name, i in ids.items()), 'info')
    return ids


def canonical(model):
    """A name in its plain form ("opus"); anything else unchanged."""
    name = model.strip().lower() if isinstance(model, str) else model
    return name if name in KNOWN_GOOD else model


def resolve(model, client=None, log=_stderr):
    """The model ID to send for a name; a full ID is returned unchanged.
    Without a client nothing is looked up: the known-good ID."""
    name = canonical(model)
    if name not in KNOWN_GOOD:
        return model
    with _lock:
        if client is not None and not _ids:
            _ids.update(_look_up(client, log))
        return _ids.get(name, KNOWN_GOOD[name])


def fall_back(model, failed):
    """After `failed`, the ID sent for `model`, returned a 400: the known-good
    ID, which the name keeps for the rest of the process. None when `model` is
    a full ID or `failed` was already the known-good one."""
    name = canonical(model)
    if name not in KNOWN_GOOD or failed == KNOWN_GOOD[name]:
        return None
    with _lock:
        _ids[name] = KNOWN_GOOD[name]
    return KNOWN_GOOD[name]


def normalize_config(config):
    """Set the default models and put names in their plain form, in place."""
    config['model'] = canonical(config.get('model') or 'sonnet')
    config['careful_model'] = canonical(config.get('careful_model') or 'opus')
    # window_models is still read at the top level too (see _interface_setting).
    for block in (config, config.get('interface') or {}):
        if block.get('window_models'):
            block['window_models'] = [canonical(m) for m in block['window_models']]
