"""Shared symlink-safe lookup of regular files inside a prepared player stage."""
from pathlib import Path


def regular_file(directory, relative, label):
    root = Path(directory)
    path = root / relative
    if root.is_symlink() or any((root / parent).is_symlink() for parent in relative.parents):
        raise SystemExit(f"{label} must not use symlink directories")
    if path.is_symlink() or not path.is_file():
        raise SystemExit(f"{label} is missing or is not a regular file")
    return path
