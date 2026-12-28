"""Copy an offline Windows assistant data directory into the Igris layout."""
from __future__ import annotations

import argparse
from contextlib import closing
import hashlib
import os
import shutil
import socket
import sqlite3
import tempfile
import tomllib
from pathlib import Path

TRANSIENT = {"frontend.lock", "server.pid", "server.lock"}
SQLITE_SUFFIXES = {".db", ".sqlite", ".sqlite3"}


def _assert_offline() -> None:
    # The caller must also stop the sign-in monitor so it cannot relaunch.
    for port in (8000, 5173):
        with socket.socket() as probe:
            probe.settimeout(1)
            if probe.connect_ex(("127.0.0.1", port)) == 0:
                raise RuntimeError(f"Stop the assistant before migrating. Port {port} is in use.")


def _manifest(root: Path, *, omit_runtime_files: bool = False) -> dict[Path, str]:
    result = {}
    for directory, folders, names in os.walk(root):
        for name in [*folders, *names]:
            entry = Path(directory) / name
            if entry.is_symlink() or entry.is_junction():
                raise RuntimeError(f"Resolve links before migrating: {entry.relative_to(root)}")
        for name in names:
            path = Path(directory) / name
            relative = path.relative_to(root)
            if omit_runtime_files and relative.parent == Path(".") and name in TRANSIENT:
                continue
            with path.open("rb") as stream:
                result[relative] = hashlib.file_digest(stream, "sha256").hexdigest()
    return result


def _rewrite_config(config: Path, source: Path, destination: Path) -> None:
    if not config.is_file():
        return
    content = config.read_bytes().decode("utf-8")
    for old, new in (
        (str(source), str(destination)),
        (source.as_posix(), destination.as_posix()),
        (str(source).replace("\\", "\\\\"), str(destination).replace("\\", "\\\\")),
    ):
        content = content.replace(old, new)
    tomllib.loads(content)
    config.write_bytes(content.encode("utf-8"))


def migrate(source: Path, destination: Path) -> int:
    if source.is_symlink() or source.is_junction() or destination.is_symlink() or destination.is_junction():
        raise RuntimeError("Use real directories for both data paths.")
    source = source.resolve()
    destination = destination.resolve()
    if source == destination or source in destination.parents or destination in source.parents:
        raise ValueError("Source and destination must be separate directories.")
    if not (source / "config.toml").is_file():
        raise FileNotFoundError("The source does not contain config.toml.")
    if destination.exists():
        raise FileExistsError("The destination already exists. Review its contents before migrating.")
    if not destination.parent.is_dir():
        raise FileNotFoundError("The destination parent does not exist.")

    _assert_offline()
    snapshot = _manifest(source, omit_runtime_files=True)
    with tempfile.TemporaryDirectory(prefix=".igris-migration-", dir=destination.parent) as staging:
        candidate = Path(staging) / "state"
        shutil.copytree(source, candidate, ignore=lambda directory, names: (
            TRANSIENT.intersection(names) if Path(directory) == source else set()
        ))
        if _manifest(candidate) != snapshot or _manifest(source, omit_runtime_files=True) != snapshot:
            raise RuntimeError("The file copy could not be verified against the source.")
        for relative in snapshot:
            if relative.suffix not in SQLITE_SUFFIXES:
                continue
            with closing(sqlite3.connect(f"{(candidate / relative).as_uri()}?mode=ro", uri=True)) as db:
                status = db.execute("PRAGMA quick_check").fetchall()
                if status != [("ok",)]:
                    raise RuntimeError(f"Database integrity check failed: {relative}")
        _rewrite_config(candidate / "config.toml", source, destination)
        _assert_offline()
        if destination.exists():
            raise FileExistsError("The destination appeared while the migration was running.")
        candidate.rename(destination)
    return len(snapshot)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", type=Path, default=Path.home() / ".openjarvis")
    parser.add_argument("--destination", type=Path, default=Path.home() / ".igris")
    parser.add_argument("--apply", action="store_true")
    args = parser.parse_args()
    if not args.apply:
        print(f"Source: {args.source}\nDestination: {args.destination}")
        print("Stop the launcher and its services, then run again with --apply to copy state.")
        return
    try:
        count = migrate(args.source, args.destination)
    except (OSError, RuntimeError, ValueError, sqlite3.Error) as exc:
        parser.exit(1, f"Migration stopped: {exc}\n")
    print(f"Verified {count} migrated files. The original directory remains available for rollback.")


if __name__ == "__main__":
    main()
