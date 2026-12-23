# Vector2KRL

Vector2KRL turns vector artwork and raster images into fitted contours, robot
toolpaths, and KUKA KRL programs. It is a desktop application built with
Python and Tkinter. Its workflow keeps artwork geometry, toolpath planning, and
robot-cell settings in separate stages so changes can be reviewed before
export.

The application source is available under the [MIT License](LICENSE).

## Help and documentation

Open **Help > User guide** or press **F1** for searchable, context-sensitive
help. Hover over a control or focus it with the keyboard for a short tooltip.
The same offline guide is available in [docs/USER_GUIDE.md](docs/USER_GUIDE.md).
It covers the artwork workflow, tracing, OCR, tool setup, export, playback,
calibration, keyboard shortcuts, and troubleshooting.

## Windows installer

Run `Vector2KRL-0.1.0-Windows-Setup.exe` to install for the current user, then
open Vector2KRL from the Start menu. Python and the Python packages are bundled.
Tesseract is needed separately for OCR and Ghostscript for EPS. The installer
is unsigned; Windows may display a publisher warning. See
[distribution notes](docs/DISTRIBUTION.md) for licensing and build details.

## What it does

- Provides built-in Tennessee Power T, Applied Engineering, Motion Lab, and ACE artwork under **File > Built-in artwork**.
- Imports SVG directly; DXF, PDF, EPS, AI, and raster formats are available
  when their optional dependencies are installed.
- Traces monochrome raster boundaries or estimates flat-color regions from
  raster images, then fits geometry within a configurable error budget.
- Plans toolpaths with ordering, fills, machine workspace limits, and tool
  settings.
- Previews the fitted geometry and planned motion, then exports KUKA KRL.
- Stores artwork and machine profiles in the user's application configuration
  directory rather than in the source tree.

Boundary and color tracing follow visible region boundaries. The separate
Centerline workflow extracts paths through monochrome strokes, so select it
for handwriting or line art where paired outlines are not wanted. Raster
tracing is an approximation; inspect the generated geometry and output before
using it on a physical robot.

## Linking strokes

In Toolpath, **Automatically link strokes** chooses stroke order, open-stroke direction,
and start points on closed loops within each tool group. Fitted loops can start at
existing primitive boundaries that also occur on the contour. The planner scores
both the arrival and departure distance for each choice. Turn linking off to use
the contour list order and original start points. The travel estimate measures
pen-up XY distance from the first artwork point.

## Inspecting fitted geometry

After fitting artwork, open **Artwork setup → Layers → Inspect deviation**.
The table lists fallback contours first, then sorts each group by its worst
sampled deviation. Select a row to zoom to that location. The gold path is the
reference and the dashed blue path is the fit. **Clear deviation overlay**
restores the normal preview and **Fit view** shows the whole drawing.

For supported SVG paths the reference comes from the transformed native curves.
The import-error column measures flattening error separately. Other inputs use
the imported polyline. These are bidirectional sampled distances in millimetres.
KUKA spline spans are displayed as waypoint polylines. The independent inspection
can flag a native-source discrepancy even when the fit passed its imported-polyline
tolerance.

## Navigating the preview

Drag the artwork to pan and use the mouse wheel to zoom around the pointer. The
preview toolbar also provides zoom buttons, **Fit**, and a grid toggle. With
the canvas focused, use the arrow keys to pan, `+` or `-` to zoom, and `Home`
to fit. The readout shows the pointer's XY position and grid spacing in mm.

The preview key labels the gold source, blue LIN, green CIRC, and amber SPL
paths. In Toolpath, dashed gray PTP lines show travel between drawing blocks
using the same tool.
Use **Layers** to show stroke starts, direction arrows, stroke numbers, and
plunge/retract locations. A white dot marks a stroke start, a green circle a
plunge, and an amber square a retract. These markers show XY locations; they
do not show the vertical motion itself. Connected strokes drawn by the same
tool share a drawing block, so their shared endpoint is not marked as a retract
and a new plunge. Travel to or from the unknown Cartesian HOME position and
tool-change motion are not represented by the connecting lines.

In the Toolpath preview, click a drawn outline to select its contour in the table.
Hatch lines are generated separately and do not select an unrelated source contour.
Choose **Layers > Zoom to selected contour** to examine it; **Fit** returns to
the whole visible job. Movement filters affect the displayed primitives, not
the generated toolpath. Dense artwork may be displayed as a screen-resolution
image for faster navigation; the accepted paths and exported geometry remain unchanged.

## Tool setup

Open **Tools > Tool setup** or select **Tool setup** on the Robot & KRL screen.
**Simple** uses the selected enabled tool for every artwork color and shows the
essential tool number, base number, tip width, and speeds. **Advanced** exposes
the tool library, color matching, offsets, and taught tool-change positions.
Switching modes retains the other tools and their settings. Save the machine
profile to apply the change. Existing profiles without a saved mode open in
Advanced mode so their color assignments retain their previous behavior.

The generated multi-tool KRL can move to a taught change position and select a
tool number, but it does not operate changer I/O or pause for a manual swap.
The cell-specific change sequence must be integrated and validated separately.

## KRL export and playback

On **Robot & KRL**, choose a machine profile and program name, then review the
export checks and tools. The generated-file selector shows a read-only preview
of each output file. **Preview motion** opens the generated program in playback;
**Export KRL** saves the files using the machine profile's encoding and line endings.

Playback supports XY, XZ, and YZ views, motion-type filters, zoom, pan, and
step-by-step or slider navigation. The code pane can be hidden to enlarge the
path view. Opening another KRL file keeps that file in playback until you choose
**Generated program**. Filters affect the preview only. The motion time and path
are estimates, and playback rate is illustrative; validate the generated program
in a matching KUKA simulator before operating the robot.

The grid is labeled in program BASE coordinates in millimeters. Choose XY, XZ,
or YZ to inspect the matching axes. **Origin** centers the projected zero point;
**Fit** returns to the program. Dragging the view pauses playback.

For generated programs, **Marker trace** draws the sampled XY pen-down path
using each assigned tool's configured diameter and color. **Motion** shows the
planned path and travel; the motion-type filters do not alter the ink trace.
The playback background follows the app theme. In dark mode, marker colors are
inverted for visibility in the preview only; tool settings and KRL are unchanged.
The preview uses a circular nominal tip and does not model pressure, ink spread,
or the controller's exact interpolation. Marker trace is unavailable when
external KRL lacks verified tool data, or when multiple BASE frames cannot be
transformed into one view. The speed control adjusts an illustrative review rate;
larger programs target about 30 seconds at 1x while retaining every traced segment.

## Requirements

- Python 3.10 or newer
- Tkinter (included with most Windows Python installations; on Linux it may
  need a separate `python3-tk` system package)

Install the Python dependencies from the project folder:

```powershell
py -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install --upgrade pip
python -m pip install -r requirements.txt
```

For a standard editable installation with a `vector2krl` Windows GUI command,
install the project metadata and all optional features instead:

```powershell
py -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install --upgrade pip
python -m pip install -e ".[all]"
vector2krl
```

Use `.[vector]`, `.[raster]`, or `.[text]` to install only those optional
features. EPS import still needs the separate Ghostscript application.

Run the application:

```powershell
.\launch.bat
```

You can also double-click `launch.bat` in File Explorer. On first run it
creates a project-local `.venv` and installs `requirements.txt`, including
Shapely for marker compensation. The first setup requires internet access.
Later runs use that same environment and launch without a console window.
If startup fails, details are saved to
`%LOCALAPPDATA%\Vector2KRL\startup-error.log`. OCR and EPS still require
separate Tesseract and Ghostscript installations respectively.

To prepare a clean Windows source ZIP, run `py -3 build_release.py` using
Python 3.11 or newer. The package requires Python on the recipient's computer;
see [distribution notes](docs/DISTRIBUTION.md) for contents and release checks.

Optional dependencies enable specific formats and workflows:

- `ezdxf` for DXF.
- `PyMuPDF` (`fitz`) for PDF; `PyMuPDF` and Ghostscript for EPS;
  `PyMuPDF` for modern, PDF-compatible AI files. Legacy PostScript AI files
  are not supported. Ghostscript is a separate Windows installation and must
  be available on PATH or in its standard Program Files folder.
- `Pillow`, `numpy`, `scipy`, and `scikit-image` for raster tracing.
- `Shapely` for inside/outside marker-width compensation. It is included in
  `requirements.txt`; install the requirements in the same Python environment
  used to launch the app. Marker compensation can be set for all artwork, a
  layer, or an individual contour, with contour overrides taking priority.
- `fonttools` and `pytesseract` for text/font tools. OCR also requires the
  separately installed Tesseract executable.

The bundled `requirements.txt` and `requirements_text.txt` list these
dependencies. Missing optional packages disable the related import or workflow.

## Controls that affect the result

- **Image interpretation** selects flat color regions or a monochrome
  threshold. The threshold is shown only in monochrome mode; palette and
  background controls are shown only in color mode.
- **Artwork size** and **Total sampled shape error** control the physical size
  and the maximum accepted fitting deviation. Smaller error values can take
  longer and produce more robot commands. High quality vector mode uses its
  fixed 0.01 mm sampled fitting limit.
- **Optimize fitted motion** tries alternate fits, including optional edge
  reconstruction, and can take substantially longer on dense contours. Turn it
  off when the initial fit is already acceptable. Only the repair workflow
  exposes smoothing and resampling controls.
- In **Toolpath > Marker width**, choose **Center** (default), **Inside**, or
  **Outside**. Inside/outside moves each closed contour by half the diameter of
  its assigned marker tool. Open strokes remain centered. Set the marker tip
  diameter in Machine settings. Preview the resulting path before export;
  narrow closed contours can disappear with inside compensation.
- Moving the artwork **origin** or changing its X/Y offset translates the
  cached geometry and toolpath without retracing or refitting. Changes to size,
  trace interpretation, or fitting controls still rebuild the relevant stage.

Use **File** to open or save a project and export KRL; the **Robot & KRL**
screen also has an export button. **Job presets** saves and loads artwork and
fitting settings, separately from machine profiles. After running the artwork
workflow, **Tools > OCR / Replace text** opens the text replacement workspace.
Save the project to reopen approved text replacements later.

## Tests

Run the unit and integration tests from the project folder:

```powershell
python -m unittest discover -s tests -t . -v
```

Some end-to-end raster tests require the raster dependencies above. The tests
exercise geometry, image workflows, toolpaths, and KRL parsing/export; they do
not certify a specific robot cell or replace simulation and physical safety
checks.
See [tests/README.md](./tests/README.md) for additional integration-script commands.

## Project layout

- `launch.bat` - Windows double-click launcher; creates and maintains a local
  `.venv` for the source checkout.
- `pyproject.toml` - install metadata, optional feature groups, and the
  `vector2krl` GUI entry point.
- `Vector_2_Robot.py` and the root Python modules - desktop UI and runtime engine.
- `tests/` - automated tests.
- `docs/` - user guide and distribution notes.
- `ros2/vector2krl_job_bridge/` - optional ROS 2 accepted-job preview package.

## Safety

Generated code is a starting point for review. Verify the robot model, work
envelope, tool and base data, clearances, speeds, controller version, and
program in the applicable offline simulator. Use a controlled dry run and
follow the machine manufacturer's procedures before operating equipment.



