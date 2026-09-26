"""Private, path-matched project context. Never copied into public documentation."""
from pathlib import Path
from urllib.parse import urlsplit, urlunsplit

import yaml

from . import storage as s


def clean_remote(value: str) -> str:
    if '://' in value:
        parsed = urlsplit(value)
        return urlunsplit((parsed.scheme, parsed.hostname or '', parsed.path, '', ''))
    # SSH git@host:path has no embedded credential; arbitrary userinfo is discarded.
    if '@' in value:
        return 'git@' + value.rsplit('@', 1)[1].split('?', 1)[0]
    return value.split('?', 1)[0]


def load() -> dict:
    path = s.CONFIG / 'orgmap.yaml'
    if not path.exists():
        return {'projects': [], 'global_rules': ['Delegates must never edit Paperclip data.']}
    if path.stat().st_size > 256000:
        raise ValueError('org map too large')
    try:
        data = yaml.safe_load(path.read_text()) or {}
    except yaml.YAMLError as exc:
        raise ValueError('invalid private org map YAML') from exc
    if not isinstance(data, dict) or not isinstance(data.get('projects', []), list):
        raise ValueError('org map requires a projects list')
    projects = data.setdefault('projects', [])
    for block in projects:
        if not isinstance(block, dict) or not isinstance(block.get('path'), str):
            raise ValueError('each org project requires a path')
        if block.get('remote'):
            block['remote'] = clean_remote(str(block['remote']))
    return data


def org_context(path: str) -> dict:
    """Return the most specific project block matching a resolved path prefix."""
    target = Path(path).expanduser().resolve()
    data = load()
    matches = []
    for project in data['projects']:
        root = Path(project['path']).expanduser().resolve()
        if target.is_relative_to(root):
            matches.append((len(root.parts), project))
    return {'project': max(matches, key=lambda x: x[0])[1] if matches else None,
            'global_rules': data.get('global_rules', [])}
