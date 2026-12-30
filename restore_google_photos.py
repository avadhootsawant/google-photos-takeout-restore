"""Restore photos and videos from Google Photos Takeout ZIP archives.

What this script does:
1. Extracts all .zip files found in the source directory into a temporary subfolder.
2. Finds all photos and videos, skipping .json sidecar files.
3. Restores the original capture timestamp (modified/access time and Windows
   creation time) using matching Google Takeout JSON metadata when available.
4. Moves the restored media into the output folder (preserving album/year folders
   by default) without modifying or deleting your original .zip files.

Usage:
    python restore_google_photos.py "C:\\Google-Photos"
    python restore_google_photos.py /path/to/takeout -o /path/to/restored --flatten
"""

from __future__ import annotations

import argparse
import ctypes
import hashlib
import json
import os
import re
import shutil
import sys
import zipfile
from pathlib import Path

if os.name == "nt":
    from ctypes import wintypes

MEDIA_EXTENSIONS = {
    # Photos
    ".jpg", ".jpeg", ".png", ".gif", ".bmp", ".webp",
    ".heic", ".heif", ".tif", ".tiff", ".avif", ".svg",
    ".dng", ".raw", ".cr2", ".cr3", ".nef", ".arw", ".orf", ".rw2",
    # Videos
    ".mp4", ".mov", ".m4v", ".avi", ".mkv", ".webm",
    ".3gp", ".3g2", ".mpg", ".mpeg", ".mts", ".m2ts", ".wmv", ".flv",
}

SUPPLEMENTAL_TAG = "supplemental-metadata"
EDITED_SUFFIX = "-edited"
DUPLICATE_RE = re.compile(r"^(.*?)(\(\d+\))(\.[^.]+)$")


# ---------------------------------------------------------------------------
# Windows creation-time helper (pure stdlib)
# ---------------------------------------------------------------------------
if os.name == "nt":
    class _FILETIME(ctypes.Structure):
        _fields_ = [
            ("dwLowDateTime", wintypes.DWORD),
            ("dwHighDateTime", wintypes.DWORD),
        ]

    _kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    _kernel32.CreateFileW.argtypes = [
        wintypes.LPCWSTR,
        wintypes.DWORD,
        wintypes.DWORD,
        ctypes.c_void_p,
        wintypes.DWORD,
        wintypes.DWORD,
        wintypes.HANDLE,
    ]
    _kernel32.CreateFileW.restype = wintypes.HANDLE
    _kernel32.SetFileTime.argtypes = [
        wintypes.HANDLE,
        ctypes.POINTER(_FILETIME),
        ctypes.POINTER(_FILETIME),
        ctypes.POINTER(_FILETIME),
    ]
    _kernel32.SetFileTime.restype = wintypes.BOOL
    _kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
    _kernel32.CloseHandle.restype = wintypes.BOOL

    _FILE_WRITE_ATTRIBUTES = 0x0100
    _FILE_SHARE_ALL = 0x00000001 | 0x00000002 | 0x00000004
    _OPEN_EXISTING = 3
    _FILE_FLAG_BACKUP_SEMANTICS = 0x02000000
    _INVALID_HANDLE_VALUE = ctypes.c_void_p(-1).value
    _WINDOWS_EPOCH_DIFF = 11644473600  # seconds between 1601-01-01 and 1970-01-01


def set_file_timestamp(path: Path, unix_ts: int) -> None:
    """Restore modified/access time and (on Windows) creation time."""
    os.utime(path, (unix_ts, unix_ts))

    if os.name != "nt":
        return

    filetime_val = (unix_ts + _WINDOWS_EPOCH_DIFF) * 10_000_000
    if filetime_val < 0:
        return

    ft = _FILETIME(filetime_val & 0xFFFFFFFF, filetime_val >> 32)
    handle = _kernel32.CreateFileW(
        str(path),
        _FILE_WRITE_ATTRIBUTES,
        _FILE_SHARE_ALL,
        None,
        _OPEN_EXISTING,
        _FILE_FLAG_BACKUP_SEMANTICS,
        None,
    )
    if handle == _INVALID_HANDLE_VALUE or handle is None:
        return
    try:
        _kernel32.SetFileTime(handle, ctypes.byref(ft), ctypes.byref(ft), ctypes.byref(ft))
    finally:
        _kernel32.CloseHandle(handle)


# ---------------------------------------------------------------------------
# Metadata lookup helpers
# ---------------------------------------------------------------------------
def _match_json_for_name(name: str, json_lookup: dict[str, Path]) -> Path | None:
    """Match a media filename against Google Takeout JSON naming patterns."""
    lower_name = name.lower()

    # Handle duplicate counters like IMG_1234(1).JPG -> IMG_1234.JPG...(1).json
    dup_match = DUPLICATE_RE.match(name)
    if dup_match:
        base, dup_tag, ext = dup_match.groups()
        swapped_base = (base + ext).lower()
        for candidate in (
            f"{swapped_base}.{SUPPLEMENTAL_TAG}{dup_tag}.json",
            f"{swapped_base}{dup_tag}.json",
        ):
            if candidate in json_lookup:
                return json_lookup[candidate]

        # Truncated supplemental-metadata with (N)
        prefix = f"{swapped_base}."
        suffix = f"{dup_tag}.json"
        for jname, jpath in json_lookup.items():
            if (
                len(jname) > len(prefix) + len(suffix)
                and jname.startswith(prefix)
                and jname.endswith(suffix)
            ):
                middle = jname[len(prefix) : -len(suffix)]
                if SUPPLEMENTAL_TAG.startswith(middle):
                    return jpath

        # Long filenames truncated to 46 characters before (N).json
        if len(swapped_base) > 46:
            candidate = f"{swapped_base[:46]}{dup_tag}.json"
            if candidate in json_lookup:
                return json_lookup[candidate]

    # Exact modern and classic names
    for candidate in (
        f"{lower_name}.{SUPPLEMENTAL_TAG}.json",
        f"{lower_name}.json",
    ):
        if candidate in json_lookup:
            return json_lookup[candidate]

    # Truncated supplemental-metadata (e.g., .suppl.json, .supplemental-metadat.json)
    prefix = f"{lower_name}."
    for jname, jpath in json_lookup.items():
        if len(jname) > len(prefix) + 5 and jname.startswith(prefix) and jname.endswith(".json"):
            middle = jname[len(prefix) : -5]
            if SUPPLEMENTAL_TAG.startswith(middle):
                return jpath

    # Long filenames truncated to 46 characters before .json
    if len(lower_name) > 46:
        candidate = f"{lower_name[:46]}.json"
        if candidate in json_lookup:
            return json_lookup[candidate]

    return None


def find_metadata_json(media_path: Path, folder_cache: dict[Path, dict[str, Path]]) -> Path | None:
    """Find the sidecar JSON file for a given photo or video."""
    parent = media_path.parent
    if parent not in folder_cache:
        folder_cache[parent] = {
            p.name.lower(): p for p in parent.iterdir() if p.is_file() and p.suffix.lower() == ".json"
        }
    json_lookup = folder_cache[parent]
    if not json_lookup:
        return None

    # 1. Match the exact filename
    match = _match_json_for_name(media_path.name, json_lookup)
    if match:
        return match

    # 2. Match edited copies (e.g., IMG_1234-edited.JPG -> IMG_1234.JPG.json)
    stem = media_path.stem
    if stem.lower().endswith(EDITED_SUFFIX):
        original_name = f"{stem[: -len(EDITED_SUFFIX)]}{media_path.suffix}"
        match = _match_json_for_name(original_name, json_lookup)
        if match:
            return match

    # 3. Match Live Photo companion videos (e.g., IMG_1234.MP4 -> IMG_1234.HEIC.json)
    if media_path.suffix.lower() in {".mp4", ".mov"}:
        for photo_ext in (".heic", ".jpg", ".jpeg", ".png"):
            match = _match_json_for_name(f"{stem}{photo_ext}", json_lookup)
            if match:
                return match

    return None


def read_taken_timestamp(json_path: Path) -> int | None:
    """Read photoTakenTime (or creationTime fallback) as a Unix timestamp."""
    try:
        with json_path.open("r", encoding="utf-8") as fh:
            data = json.load(fh)
        raw_ts = (
            data.get("photoTakenTime", {}).get("timestamp")
            or data.get("creationTime", {}).get("timestamp")
        )
        if raw_ts is None:
            return None
        ts = int(raw_ts)
        return ts if ts > 0 else None
    except (OSError, ValueError, TypeError, json.JSONDecodeError):
        return None


# ---------------------------------------------------------------------------
# Deduplication / destination path helper
# ---------------------------------------------------------------------------
def file_sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def resolve_destination(src: Path, desired_dest: Path) -> Path | None:
    """Return a non-conflicting destination path, or None if an identical file exists."""
    if not desired_dest.exists():
        return desired_dest

    src_size = src.stat().st_size
    src_hash: str | None = None

    def is_same_file(other: Path) -> bool:
        nonlocal src_hash
        if other.stat().st_size != src_size:
            return False
        if src_hash is None:
            src_hash = file_sha256(src)
        return file_sha256(other) == src_hash

    if is_same_file(desired_dest):
        return None

    counter = 1
    while True:
        candidate = desired_dest.with_name(f"{desired_dest.stem}_{counter}{desired_dest.suffix}")
        if not candidate.exists():
            return candidate
        if is_same_file(candidate):
            return None
        counter += 1


# ---------------------------------------------------------------------------
# Main workflow
# ---------------------------------------------------------------------------
def extract_zips(source_dir: Path, extract_dir: Path) -> int:
    """Extract all top-level .zip archives in source_dir into extract_dir."""
    zip_files = sorted(source_dir.glob("*.zip"))
    if not zip_files:
        print(f"No .zip files found in {source_dir}")
        return 0

    extract_dir.mkdir(parents=True, exist_ok=True)
    extracted_count = 0

    for idx, zip_path in enumerate(zip_files, start=1):
        print(f"[{idx}/{len(zip_files)}] Extracting {zip_path.name} ...")
        try:
            with zipfile.ZipFile(zip_path, "r") as zf:
                zf.extractall(extract_dir)
            extracted_count += 1
        except (zipfile.BadZipFile, OSError) as exc:
            print(f"  ERROR extracting {zip_path.name}: {exc}")

    return extracted_count


def restore_media(extract_dir: Path, output_dir: Path, keep_structure: bool = True) -> None:
    """Move media files out of extract_dir into output_dir and restore timestamps."""
    photos_root = extract_dir / "Takeout" / "Google Photos"
    search_root = photos_root if photos_root.exists() else extract_dir

    output_dir.mkdir(parents=True, exist_ok=True)
    folder_cache: dict[Path, dict[str, Path]] = {}

    restored = 0
    timestamps_applied = 0
    duplicates_skipped = 0
    errors = 0

    for root, _, files in os.walk(search_root):
        root_path = Path(root)
        for filename in files:
            src_path = root_path / filename
            if src_path.suffix.lower() not in MEDIA_EXTENSIONS:
                continue

            if keep_structure:
                rel_path = src_path.relative_to(search_root)
                desired_dest = output_dir / rel_path
            else:
                desired_dest = output_dir / src_path.name

            try:
                # Look up metadata while src_path is still next to its .json sidecars
                json_path = find_metadata_json(src_path, folder_cache)
                taken_ts = read_taken_timestamp(json_path) if json_path else None

                dest_path = resolve_destination(src_path, desired_dest)
                if dest_path is None:
                    duplicates_skipped += 1
                    src_path.unlink(missing_ok=True)
                    continue

                dest_path.parent.mkdir(parents=True, exist_ok=True)
                shutil.move(str(src_path), str(dest_path))
                restored += 1

                if taken_ts is not None:
                    set_file_timestamp(dest_path, taken_ts)
                    timestamps_applied += 1

                if restored % 250 == 0:
                    print(f"  Restored {restored} files so far ...")
            except OSError as exc:
                errors += 1
                print(f"  ERROR restoring {src_path.name}: {exc}")

    print("\n--- Summary ---")
    print(f"Output folder      : {output_dir}")
    print(f"Files restored     : {restored}")
    print(f"Timestamps applied : {timestamps_applied}")
    print(f"Duplicates skipped : {duplicates_skipped}")
    if errors:
        print(f"Errors             : {errors}")


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Unzip Google Photos Takeout archives and restore original photos and videos with capture timestamps."
    )
    parser.add_argument(
        "source",
        nargs="?",
        default=".",
        help="Folder containing the downloaded Google Takeout .zip files (default: current directory).",
    )
    parser.add_argument(
        "-o",
        "--output",
        help="Destination folder for restored media (default: <source>/Restored).",
    )
    parser.add_argument(
        "--extract-dir",
        help="Temporary extraction folder (default: <source>/_extracted).",
    )
    parser.add_argument(
        "--flatten",
        action="store_true",
        help="Put all photos and videos directly into the output folder instead of preserving album/year subfolders.",
    )
    parser.add_argument(
        "--delete-temp",
        action="store_true",
        help="Delete the temporary extraction folder after restoring (removes remaining .json sidecar files).",
    )
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> None:
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except AttributeError:
        pass

    args = parse_args(argv)
    source_dir = Path(args.source).resolve()
    output_dir = Path(args.output).resolve() if args.output else source_dir / "Restored"
    extract_dir = Path(args.extract_dir).resolve() if args.extract_dir else source_dir / "_extracted"

    if not source_dir.exists():
        print(f"Source folder does not exist: {source_dir}")
        sys.exit(1)

    print(f"Source folder : {source_dir}")
    print(f"Output folder : {output_dir}\n")

    if extract_zips(source_dir, extract_dir) == 0:
        sys.exit(1)

    print("\nRestoring photos and videos ...")
    restore_media(extract_dir, output_dir, keep_structure=not args.flatten)

    if args.delete_temp and extract_dir.exists():
        print(f"\nCleaning up temporary folder {extract_dir} ...")
        shutil.rmtree(extract_dir, ignore_errors=True)
    else:
        print(f"\nTemporary folder kept at: {extract_dir}")
        print("Once you verify the restored folder looks good, you can safely delete the temporary folder.")


if __name__ == "__main__":
    main()
