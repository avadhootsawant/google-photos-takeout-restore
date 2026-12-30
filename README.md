# Google Photos Takeout Restore

A lightweight, zero-dependency Python script that extracts Google Photos Takeout `.zip` archives, separates your original photos and videos from `.json` sidecar metadata files, and restores original capture timestamps.

## Features

- **Zero external dependencies** — uses only the Python standard library (Python 3.8+).
- **Non-destructive** — your original `.zip` archives are never modified or deleted.
- **Space-conscious** — moves extracted media into the output folder instead of duplicating it across an extra copy.
- **Restores capture timestamps** — reads `photoTakenTime` (falling back to `creationTime`) from Google Takeout metadata JSON and applies it to file modified/access times (and **creation time on Windows** via `SetFileTime`).
- **Handles Google Takeout naming quirks**:
  - Modern `.supplemental-metadata.json` and classic `.json` sidecars
  - Truncated metadata suffixes (e.g., `.suppl.json`, `.supplemental-metadat.json`)
  - Long filenames truncated at 46 characters
  - Duplicate counters such as `IMG_1234(1).JPG` → `IMG_1234.JPG.supplemental-metadata(1).json`
  - Edited variants (`IMG_1234-edited.JPG`)
  - Live Photo companion videos (`IMG_1234.MP4` / `IMG_1234.MOV`) sharing a photo's metadata
- **Safe deduplication** — checks file size and SHA-256 hash before skipping exact duplicates; renames conflicting files with `_1`, `_2`, etc. instead of overwriting.
- **Re-runnable** — safe to run again if you add more archives or re-run after fixing an error.
- **Cross-platform** — works on Windows, macOS, and Linux.

## Requirements

- Python **3.8 or newer** (no `pip install` needed).

## Quick Start

1. Export your library from [Google Takeout](https://takeout.google.com/) (select **Google Photos** and download all `.zip` parts into a single folder).
2. Run the script against that folder:

### Windows (PowerShell)

```powershell
python restore_google_photos.py "C:\Google-Photos"
```

### macOS / Linux

```bash
python3 restore_google_photos.py "/path/to/google-takeout"
```

If you run the script from inside the folder containing your `.zip` files, you can omit the path:

```bash
python restore_google_photos.py
```

## CLI Options

| Option | Default | Description |
| --- | --- | --- |
| `source` | `.` (current directory) | Folder containing the downloaded Google Takeout `.zip` files. |
| `-o`, `--output` | `<source>/Restored` | Destination folder for restored photos and videos. |
| `--extract-dir` | `<source>/_extracted` | Temporary extraction directory where ZIP contents are unpacked. |
| `--flatten` | `False` | Place all photos and videos directly in the output folder instead of keeping album / `Photos from YYYY` subfolders. |
| `--delete-temp` | `False` | Delete the temporary extraction folder (and remaining `.json` sidecar files) after restoring finishes. |

### Examples

Restore to a separate drive and remove the temporary folder afterward:

```powershell
python restore_google_photos.py "C:\Google-Photos" -o "D:\Photos\Restored" --delete-temp
```

Flatten all albums and year folders into one directory:

```bash
python3 restore_google_photos.py ~/Downloads/takeout --flatten
```

## Folder Layout

Before:

```text
Google-Photos/
├── takeout-20260101T000000Z-001.zip
└── takeout-20260101T000000Z-002.zip
```

After (default settings):

```text
Google-Photos/
├── takeout-20260101T000000Z-001.zip   # untouched
├── takeout-20260101T000000Z-002.zip   # untouched
├── _extracted/                        # remaining .json sidecars (delete when verified)
└── Restored/
    ├── Photos from 2023/
    │   ├── IMG_0001.JPG
    │   └── VID_0002.MP4
    └── Vacation/
        └── IMG_0010.HEIC
```

## Supported Formats

- **Photos:** `.jpg`, `.jpeg`, `.png`, `.gif`, `.bmp`, `.webp`, `.heic`, `.heif`, `.tif`, `.tiff`, `.avif`, `.svg`, `.dng`, `.raw`, `.cr2`, `.cr3`, `.nef`, `.arw`, `.orf`, `.rw2`
- **Videos:** `.mp4`, `.mov`, `.m4v`, `.avi`, `.mkv`, `.webm`, `.3gp`, `.3g2`, `.mpg`, `.mpeg`, `.mts`, `.m2ts`, `.wmv`, `.flv`

## Notes & Limitations

- **Split archives:** All `.zip` files are extracted first before metadata matching begins, because Google Takeout can place a photo in one archive and its `.json` metadata in another.
- **Filesystem timestamps vs. EXIF:** This script updates filesystem timestamps (`modified`, `access`, and Windows `creation` time) using only the Python standard library. It does **not** rewrite embedded EXIF/XMP/QuickTime headers inside the media files themselves.
- **Disk space:** Plan for roughly 2× the size of your `.zip` files in free disk space (original archives + extracted/restored media). Once you verify the `Restored` folder, you can safely delete `_extracted` (or pass `--delete-temp`).

## Troubleshooting

### Windows: `Program 'python.exe' failed to run: The system cannot find the path specified`

This happens when the Windows Microsoft Store `python.exe` stub is broken or Python isn't installed yet.

1. Try the Python launcher instead:
   ```powershell
   py restore_google_photos.py "C:\Google-Photos"
   ```
2. If Python isn't installed, install it via `winget` and open a new PowerShell window:
   ```powershell
   winget install --id Python.Python.3.12 -e
   ```
3. If `python` still points to the old stub, open **Settings → Apps → Advanced app settings → App execution aliases** and turn off **python.exe** and **python3.exe**.

### Windows: Console encoding errors on emoji or Unicode filenames

The script automatically reconfigures `stdout` to UTF-8 with `errors="replace"` so non-ASCII album and file names won't crash logging.

## License

This project is licensed under the [MIT License](LICENSE).
