"""Site settings. Nothing here names a person, a site or a home directory.

A site is a KEY=VALUE file (see references/sites/example.env). ASPICE_SITE selects
it (a name under references/sites/, or a path to an env file). When ASPICE_SITE is
unset, ~/.config/aspice/site.env is used if it exists. Keep real site files out of
the repo. Environment variables already set win over the file.
"""
from __future__ import annotations

import os
from pathlib import Path

SKILL_ROOT = Path(__file__).resolve().parents[1]
USER_SITE = Path('~/.config/aspice/site.env').expanduser()


def site_file() -> Path | None:
    chosen = os.environ.get('ASPICE_SITE', '').strip()
    if chosen:
        path = Path(chosen).expanduser()
        if path.is_file():
            return path
        named = SKILL_ROOT / 'references' / 'sites' / ('%s.env' % chosen)
        return named if named.is_file() else None
    if USER_SITE.is_file():
        return USER_SITE
    return None


def load() -> dict[str, str]:
    path = site_file()
    out: dict[str, str] = {}
    if path is not None:
        for raw in path.read_text().splitlines():
            line = raw.strip()
            if not line or line.startswith('#') or '=' not in line:
                continue
            key, val = line.split('=', 1)
            out[key.strip()] = val.strip()
    for key in list(out):
        if os.environ.get(key):
            out[key] = os.environ[key]
    return out


def get(key: str, default: str = '') -> str:
    if os.environ.get(key):
        return os.environ[key]
    return load().get(key, default)
