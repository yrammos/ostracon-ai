"""The Claude models in use, by name.

config.yaml and --model take a name ("opus", "sonnet", "haiku") and get its
latest version, or take a full model ID, which is used as written.

On a new release, change the ID here and add its price to PRICING in
dev/estimate_cost.py. Nothing else names a current version.
"""

LATEST = {
    'opus': 'claude-opus-5-6',
    'sonnet': 'claude-sonnet-5-6',
    'haiku': 'claude-haiku-5-5',
}


def resolve(name):
    """The model ID for a name; anything else is returned unchanged."""
    return LATEST.get(name.strip().lower(), name) if isinstance(name, str) else name


def resolve_config(config):
    """Replace the model names in a loaded config by IDs, in place."""
    config['model'] = resolve(config.get('model') or 'sonnet')
    config['careful_model'] = resolve(config.get('careful_model') or 'opus')
    # window_models is still read at the top level too (see _interface_setting).
    for block in (config, config.get('interface') or {}):
        if block.get('window_models'):
            block['window_models'] = [resolve(m) for m in block['window_models']]
