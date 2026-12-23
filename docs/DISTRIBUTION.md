# Distribution and project contents

## Self-contained Windows installer

`installer/build_windows.py` builds `dist/Vector2KRL-0.1.0-Windows-Setup.exe`
and a SHA-256 checksum using a dedicated Python 3.13 virtual environment with
the application requirements installed. It copies the environment's packages,
including their license metadata, and uses the Windows .NET Framework compiler.
Review the environment and third-party licenses before distributing the build.
An existing trusted, self-contained Python 3.13 runtime can be used with
`--allow-current-runtime`; `--output PATH` chooses a separate installer name.

The installer installs for the current user under
`%LOCALAPPDATA%\Programs\Vector2KRL` and adds a Start menu shortcut and an
entry in Windows Installed Apps. Remove an existing installation before running
setup again. Uninstall preserves application profiles and settings; the small
uninstaller executable can remain in the otherwise empty installation folder.
The installer is unsigned. Tesseract and Ghostscript remain separate optional
installations. PDF/AI support includes PyMuPDF, which is separately licensed
under AGPL-3.0 or a commercial license; review its terms and those of all other
bundled dependencies before public distribution. The MIT license applies to
the app's own code, not automatically to its dependencies.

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
