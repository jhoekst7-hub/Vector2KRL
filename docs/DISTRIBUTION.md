# Distribution and project contents

## Windows source package

Run `py -3 build_release.py` with Python 3.11 or newer on the development
machine. The ZIP and its SHA-256 checksum are written to `dist/`. The script
uses the runtime module list in `pyproject.toml` and a short explicit list of
launcher, dependency, and documentation files. A missing file stops the build.
Inspect the ZIP before sharing it.

Recipients extract the ZIP into a writable folder and double-click
`launch.bat`. This is a **source distribution**, not a standalone executable:
Python 3.10 or newer with Tkinter and internet access are required for initial
setup. The first launch creates `.venv` in the extracted folder and installs
the dependencies. Keep the extracted folder together. For startup errors, see
`%LOCALAPPDATA%\Vector2KRL\startup-error.log`.

Tesseract is a separate installation needed for OCR. Ghostscript is a separate
installation needed for EPS. Both must be discoverable by the application; the
other features can run without them. The package does not include these tools.

## What's included

- The runtime Python modules listed in `pyproject.toml`, the launcher, dependency
  list, install metadata, MIT license, README, user guide, and this document.
- No machine profiles or customer artwork: profiles and settings are created
  in the user's application data directory.

## Development material kept outside the package

- `tests/` and `benchmarks/` are development checks; they are not assumed old.
- `assets/` contains benchmark fixtures and sample artwork; `Logos/` contains
  local artwork and generated jobs. Neither is included automatically.
- `artifacts/` contains generated outputs; `archive/` contains old backups.
- The ROS 2 bridge, design notes, reports, and historical checksums are separate
  project material and are not part of the desktop distribution.
- `.venv/`, caches, and editor files are local to this machine.

Nothing was deleted or moved. Check dependencies and ownership before removing
or reorganizing development fixtures, since tests and benchmarks can use them.

## Before a public release

- Test a freshly extracted ZIP on a clean Windows machine, including first
  launch, relaunch, imports, raster tracing, OCR with Tesseract, and KRL export.
- Decide on a license, versioning, release notes, support contact, and whether
  any example artwork can be redistributed. Review third-party license terms.
- If a no-Python install is desired, build and test a self-contained Windows
  executable or installer; code signing and antivirus reputation also need work.
- Validate KRL in the target robot environment before physical operation.
