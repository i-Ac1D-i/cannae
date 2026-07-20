"""TOML config loader. Ports cannae src/config.ts.

Loads loh_config.default.toml, deep-merges loh_config.toml (local, untracked)
on top, and fails fast on any remaining PLACEHOLDER. Exposes `config` as a
nested attribute namespace (config.paths.master_db, config.server.http_port, ...)
and `repo_root` (the loh-server project root that holds the templates + db/).
"""
import sys
try:
    import tomllib
except ImportError:
    import tomli as tomllib
from pathlib import Path
from types import SimpleNamespace

_DEFAULT_NAME = "loh_config.default.toml"
_LOCAL_NAME = "loh_config.toml"


def _find_root() -> Path:
    """Walk up from this file until the default template is found."""
    d = Path(__file__).resolve().parent
    for _ in range(6):
        if (d / _DEFAULT_NAME).exists():
            return d
        if d.parent == d:
            break
        d = d.parent
    raise RuntimeError(
        f"{_DEFAULT_NAME} not found in any ancestor of {Path(__file__).resolve().parent}"
    )


def _deep_merge(base: dict, override: dict) -> dict:
    out = dict(base)
    for k, v in override.items():
        if isinstance(v, dict) and isinstance(out.get(k), dict):
            out[k] = _deep_merge(out[k], v)
        else:
            out[k] = v
    return out


def _collect_placeholders(obj: dict, prefix: str = "") -> list[str]:
    found: list[str] = []
    for k, v in obj.items():
        p = f"{prefix}.{k}" if prefix else k
        if isinstance(v, dict):
            found.extend(_collect_placeholders(v, p))
        elif v == "PLACEHOLDER":
            found.append(p)
    return found


def _ns(obj):
    if isinstance(obj, dict):
        return SimpleNamespace(**{k: _ns(v) for k, v in obj.items()})
    return obj


ROOT = _find_root()
repo_root = ROOT


def load_config():
    default_path = ROOT / _DEFAULT_NAME
    if not default_path.exists():
        raise RuntimeError(f"Missing template: {default_path}")
    base = tomllib.loads(default_path.read_text(encoding="utf-8"))

    local_path = ROOT / _LOCAL_NAME
    if local_path.exists():
        local = tomllib.loads(local_path.read_text(encoding="utf-8"))
        merged = _deep_merge(base, local)
    else:
        print(f"[config] {local_path} not found; using defaults only", file=sys.stderr)
        merged = base

    remaining = _collect_placeholders(merged)
    if remaining:
        raise RuntimeError(
            "loh_config.toml has unresolved PLACEHOLDERs:\n  "
            + "\n  ".join(remaining)
            + f"\n\nCopy {_DEFAULT_NAME} to {_LOCAL_NAME} and fill these in."
        )

    cfg = _ns(merged)
    cfg._raw = merged
    return cfg


config = load_config()
