"""A manifest of every file in an app bundle, to prove nothing changed after signing.

Run by ``packaging/build_macos.sh`` with the build environment's Python (stdlib only):

    python packaging/bundle_manifest.py write <bundle> <manifest.json>
    python packaging/bundle_manifest.py compare <bundle> <manifest.json> [--remove-added]

A code signature seals every file of the ``.app``; one file added, removed or changed after
``codesign`` (e.g. a ``__pycache__`` written while the bundled tools or the self-tests ran
from inside the bundle) breaks the seal, and Gatekeeper then calls a downloaded copy
"damaged". ``write`` records each entry (file: size + SHA-256, symlink: its target,
directory); ``compare`` lists what differs and exits 1 when anything does.
``--remove-added`` deletes added entries first (they were written by the runs, never part
of the build) and reports them; removed or changed entries still fail.

Paths are relative, ``/``-separated and NFC-normalised (an HFS+ disk image stores names
decomposed).
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import sys
import unicodedata
from pathlib import Path

#: manifest key -> {"type": "file", "size": n, "sha256": hex} | {"type": "link", "target": s}
#: | {"type": "dir"}
Entry = dict[str, object]
Manifest = dict[str, Entry]


def _sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def _key(root: Path, path: Path) -> str:
    return unicodedata.normalize("NFC", path.relative_to(root).as_posix())


def _entry(path: Path) -> Entry:
    if path.is_symlink():
        return {"type": "link", "target": os.readlink(path)}
    if path.is_dir():
        return {"type": "dir"}
    return {"type": "file", "size": path.stat().st_size, "sha256": _sha256(path)}


def scan(root: Path) -> tuple[Manifest, dict[str, Path]]:
    """The manifest of everything below ``root`` (``root`` itself excluded) and each key's
    real path. Symlinks are recorded, never followed."""
    manifest: Manifest = {}
    where: dict[str, Path] = {}
    for d, dirnames, filenames in os.walk(root, followlinks=False):
        here = Path(d)
        for name in [*dirnames, *filenames]:
            p = here / name
            key = _key(root, p)
            manifest[key] = _entry(p)
            where[key] = p
    return manifest, where


def diff(old: Manifest, new: Manifest) -> tuple[list[str], list[str], list[str]]:
    """``(added, removed, changed)`` keys, each sorted."""
    added = sorted(new.keys() - old.keys())
    removed = sorted(old.keys() - new.keys())
    changed = sorted(k for k in old.keys() & new.keys() if old[k] != new[k])
    return added, removed, changed


def remove(paths: list[Path]) -> None:
    """Delete these entries, children before their parents."""
    for p in sorted(paths, key=lambda p: p.as_posix(), reverse=True):
        if p.is_symlink() or not p.is_dir():
            p.unlink()
        else:
            p.rmdir()


def write(root: Path, out: Path) -> int:
    manifest, _ = scan(root)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(manifest, indent=1, sort_keys=True) + "\n", encoding="utf-8")
    files = sum(1 for e in manifest.values() if e["type"] == "file")
    print(f"manifest: {len(manifest)} entries ({files} files) of {root} -> {out}")
    return len(manifest)


def compare(root: Path, manifest_path: Path, *, remove_added: bool = False) -> bool:
    """``True`` when ``root`` matches the manifest (after removing added entries if
    asked to); prints every difference."""
    old: Manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    new, where = scan(root)
    added, removed, changed = diff(old, new)
    if added and remove_added:
        for k in added:
            print(f"warning: removed, written into the bundle by a run: {k}")
        remove([where[k] for k in added])
        added = []
    for label, keys in (("added", added), ("removed", removed), ("changed", changed)):
        for k in keys:
            print(f"{label}: {k}")
    ok = not (added or removed or changed)
    print(
        f"manifest: {root} matches {manifest_path.name} ({len(old)} entries)"
        if ok
        else f"manifest: {root} differs from {manifest_path.name}: {len(added)} added, "
        f"{len(removed)} removed, {len(changed)} changed"
    )
    return ok


def main(argv: list[str]) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0] if __doc__ else None)
    sub = ap.add_subparsers(dest="cmd", required=True)
    w = sub.add_parser("write", help="record the bundle's files")
    w.add_argument("bundle", type=Path)
    w.add_argument("manifest", type=Path)
    c = sub.add_parser("compare", help="exit 1 when the bundle differs from the manifest")
    c.add_argument("bundle", type=Path)
    c.add_argument("manifest", type=Path)
    c.add_argument("--remove-added", action="store_true", help="delete added entries first")
    args = ap.parse_args(argv)
    if not args.bundle.is_dir():
        print(f"error: no such folder: {args.bundle}", file=sys.stderr)
        return 1
    if args.cmd == "write":
        write(args.bundle, args.manifest)
        return 0
    return 0 if compare(args.bundle, args.manifest, remove_added=args.remove_added) else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
