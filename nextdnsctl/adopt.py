"""Telling entries added in NextDNS apart from entries removed from the file.

A managed list is complete, so on its own `apply` would remove anything added on the
NextDNS dashboard. A list with `adopt: FILE` keeps a record of what the file last
applied (the state file, next to the profile file). An entry that is live in NextDNS but
neither in the file nor in that record was added in NextDNS: `plan`/`apply` keep it, and
`nextdnsctl adopt` appends it to FILE. An entry in the record that is no longer in the
file was removed from the file, so `apply` removes it from NextDNS as usual.

State file format (written by nextdnsctl, one domain per line for readable diffs):

    {"version": 1, "profiles": {"<profile id>": {"denylist": ["a.example", ...]}}}
"""

from __future__ import annotations

import json
import os
from typing import Any, Iterable

from .config import ConfigError
from .domains import InvalidDomainError, normalize_domain

STATE_VERSION = 1
LIST_NAMES = ("denylist", "allowlist")

State = dict[str, dict[str, list[str]]]  # profile id -> list name -> domains last applied


def load_state(path: str) -> State:
    """Read the state file; a missing file is an empty state (nothing applied yet)."""
    try:
        with open(path, encoding="utf-8") as f:
            text = f.read()
    except FileNotFoundError:
        return {}
    except OSError as e:
        raise ConfigError(str(e.strerror or e), path)
    try:
        data = json.loads(text)
    except json.JSONDecodeError as e:
        raise ConfigError(f"invalid JSON: {e.msg}", path, e.lineno)
    if not isinstance(data, dict) or data.get("version") != STATE_VERSION or set(data) != {"version", "profiles"}:
        raise ConfigError(f"not a nextdnsctl state file (expected version {STATE_VERSION} and 'profiles')", path)
    profiles = data["profiles"]
    if not isinstance(profiles, dict):
        raise ConfigError("'profiles' must be an object", path)
    state: State = {}
    for profile_id, lists in profiles.items():
        if not isinstance(lists, dict):
            raise ConfigError(f"profile {profile_id!r}: expected an object of lists", path)
        state[profile_id] = {}
        for name, domains in lists.items():
            if name not in LIST_NAMES:
                raise ConfigError(f"profile {profile_id!r}: unknown list {name!r}", path)
            if not isinstance(domains, list) or not all(isinstance(d, str) for d in domains):
                raise ConfigError(f"profile {profile_id!r}: {name} must be a list of domains", path)
            try:
                state[profile_id][name] = [normalize_domain(d) for d in domains]
            except InvalidDomainError as e:
                raise ConfigError(f"profile {profile_id!r}: {name}: {e}", path)
    return state


def save_state(path: str, updates: State) -> None:
    """Record what was applied for the given profiles and lists, keeping everything else."""
    state = load_state(path)
    for profile_id, lists in updates.items():
        state.setdefault(profile_id, {}).update({name: sorted(set(d)) for name, d in lists.items()})
    document: dict[str, Any] = {
        "version": STATE_VERSION,
        "profiles": {pid: dict(sorted(lists.items())) for pid, lists in sorted(state.items())},
    }
    _write_atomic(path, json.dumps(document, indent=2) + "\n")


def append_domains(path: str, domains: Iterable[str]) -> list[str]:
    """Append domains not already in the plain-format file; return the ones written."""
    existing = ""
    try:
        with open(path, encoding="utf-8") as f:
            existing = f.read()
    except FileNotFoundError:
        pass
    present = {line.strip().lower() for line in existing.splitlines()}
    new = sorted({d for d in domains if d not in present})
    if not new:
        return []
    if existing and not existing.endswith("\n"):
        existing += "\n"
    os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
    _write_atomic(path, existing + "".join(d + "\n" for d in new))
    return new


def _write_atomic(path: str, text: str) -> None:
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        f.write(text)
    os.replace(tmp, path)
