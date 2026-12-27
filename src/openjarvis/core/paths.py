"""Resolve Igris settings, databases, and caches under one home directory."""

from __future__ import annotations

import os
from pathlib import Path

_DEFAULT_DIR_NAME = ".igris"
_XDG_SUBDIR_NAME = "igris"


class ConfigurationError(RuntimeError):
    """Raised when the resolved home directory would violate isolation guarantees."""


def _find_source_root() -> Path | None:
    """Walk upward from this module to find the OpenJarvis source root.

    Returns the directory containing the OpenJarvis ``pyproject.toml`` (the one
    whose ``name = "openjarvis"``), or ``None`` when running from an installed
    wheel rather than a source checkout.
    """
    here = Path(__file__).resolve()
    for candidate in (here, *here.parents):
        py = candidate / "pyproject.toml"
        if py.exists():
            try:
                content = py.read_text(encoding="utf-8")
            except OSError:
                continue
            if 'name = "openjarvis"' in content.lower():
                return candidate
    return None


def _reject_source_tree(path: Path) -> Path:
    """Raise if ``path`` resolves inside the OpenJarvis source tree."""
    source_root = _find_source_root()
    if source_root is not None:
        try:
            path.relative_to(source_root)
        except ValueError:
            pass  # Good — not inside the source tree.
        else:
            raise ConfigurationError(
                f"Igris home ({path}) is inside the source tree "
                f"({source_root}). OpenJarvis refuses to write runtime state "
                "inside its own repo. Set IGRIS_HOME (or XDG_DATA_HOME) "
                "to a directory outside the repo (default: ~/.igris)."
            )
    return path


def get_config_dir() -> Path:
    """Use IGRIS_HOME, the legacy override, XDG_DATA_HOME, or the user home.

    Reuse an existing legacy directory unless the preferred directory has
    already been prepared. This lookup never moves or creates user data.
    """
    env_home = os.environ.get("IGRIS_HOME") or os.environ.get("OPENJARVIS_HOME")
    if env_home:
        resolved = Path(env_home).expanduser().resolve()
        return _reject_source_tree(resolved)

    xdg_data = os.environ.get("XDG_DATA_HOME")
    if xdg_data:
        parent = Path(xdg_data).expanduser()
        preferred, legacy = parent / _XDG_SUBDIR_NAME, parent / "openjarvis"
    else:
        parent = Path.home()
        preferred, legacy = parent / _DEFAULT_DIR_NAME, parent / ".openjarvis"
    root = legacy if not preferred.exists() and legacy.is_dir() else preferred
    return _reject_source_tree(root.resolve())


def get_config_path() -> Path:
    """Resolve the path to ``config.toml`` under the OpenJarvis root."""
    return get_config_dir() / "config.toml"


def get_data_dir() -> Path:
    """Resolve the directory for persistent data (databases, blobs, …).

    Consolidated under the single root; identical to :func:`get_config_dir`.
    Provided as a distinct name so call sites read intentionally.
    """
    return get_config_dir()


def get_cache_dir() -> Path:
    """Resolve the directory for regenerable caches (eval datasets, etc.).

    Lives at ``<root>/cache`` so caches stay inside the single OpenJarvis
    directory instead of scattering across ``~/.cache``.
    """
    return get_config_dir() / "cache"
