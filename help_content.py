"""Offline, user-facing guide shared by the Help window and documentation."""

TOPICS = (
    ("start", "Start here", """Vector2KRL converts artwork into fitted drawing paths and KUKA KRL.

1. In Artwork setup, choose an image or vector file, set its size and orientation, and run the selected import.
2. Review the source and fitted geometry. Raster artwork also has a separate contour-fit stage. Continue to Toolpath after review.
3. In Toolpath, set the work origin, enabled contours, marker-width rules, fill, and linking options. Generate and inspect the toolpath.
4. In Robot & KRL, check the machine profile, tools, program name, and export warnings. Preview motion or export the KRL files.
5. Validate the program in an offline simulator matching the target controller and in the actual cell before robot use.

Hover over a control, or focus it with the keyboard, for a short tooltip. Press F1 for context-sensitive help."""),
    ("artwork", "Artwork setup", """Choose artwork with File > Choose artwork or the button in Artwork setup. Selecting a file stages a preview; import, tracing, and fitting begin when you run the selected workflow.

For vectors, Direct vector keeps the supplied paths for review; Vector cleanup & fitting exposes cleanup and geometry fitting. Raster files use the image workflow: trace, fit contours, then fit robot geometry.

Set physical size using the file's dimensions, raster width, or a fit box. For a fit box, Artwork bounds uses the visible content, while File frame includes the full source frame when available. Rotation and mirror settings are here; the robot work origin and placement offsets are set later in Toolpath. The preview is fitted to the view independently of the robot origin. Source Y conversion changes coordinate convention; it is separate from mirroring the design.

Changing upstream settings marks later results out of date. Re-run the required stage and review the preview before continuing."""),
    ("raster", "Raster tracing and colors", """Image interpretation selects how raster pixels become paths.

• Color layers follows boundaries of detected colors. In Color layers you can choose Boundary or Centerline separately for each selected color.
• Color centerlines thins selected color regions to center paths.
• Monochrome follows dark-region boundaries; Centerline thins dark regions to paths.

Auto background excludes the edge-connected background. Palette size, minimum coverage, blur, and threshold change what is traced. Select colors before tracing and inspect small details and unwanted branches.

After tracing, fit the contours to reduce pixel jaggedness, review Raw trace against Contour fit, then fit robot geometry. Selecting colors for tracing does not by itself choose physical tools."""),
    ("fitting", "Fitting and deviation", """Geometry fitting converts reviewed contours into straight LIN, circular CIRC, and supported spline motion candidates.

The sampled shape-error limit constrains accepted fits. Smaller tolerances can increase computation and output size. Repair, smoothing, resampling, and corner settings can change candidate geometry; compare the result with the source.

Use the Artwork preview's Layers menu to inspect deviation and review fallback contours. The reported deviations are sampled checks, not a continuous mathematical guarantee. Controller spline behavior can differ from the displayed waypoint approximation."""),
    ("preview", "Artwork and toolpath preview", """Drag the canvas to pan, or use the mouse wheel to zoom around the pointer. Use the zoom buttons and Fit to return to the whole artwork. With the canvas focused, arrow keys pan, + and - zoom, and Home fits the view.

The grid and coordinate readout use millimeters. The origin marker is a placement reference, not a reachability check. Compare source, fitted geometry, and generated toolpath using the preview choices.

Movement and layer controls change what is displayed, not the exported program. In Toolpath, click a visible contour to select it; the Layers menu offers zoom to the selected contour and display options for starts, directions, travel, and plunge/retract locations."""),
    ("toolpath", "Toolpath and marker width", """Set Work origin before generating. Anchor reference chooses the artwork bounds or file frame; the nine position buttons select a point on that reference. Alternatively, choose Pick point on geometry and select a point in the preview. X and Y offsets set the chosen anchor's final coordinates. Keep file origin retains the original file origin and does not apply the offsets.

Generate a toolpath only after reviewing the fitted artwork. Use the Contours tab to enable, disable, reverse, or reorder contours. The size filter changes the table view; inspect which contours are enabled before generating.

Automatically link strokes chooses order, eligible directions, and loop starts to reduce pen-up travel. Turn it off to follow the contour list.

Marker width can be centered, inside, or outside for closed contours. The offset uses half the assigned tool's tip diameter; open strokes remain centered. Rules can apply to the whole artwork, a layer, or a contour, with contour rules taking priority. Hatch fill uses enabled closed contours and can be limited to a selection."""),
    ("tools", "Simple and Advanced tools", """Open Tools > Tool setup, or choose Tool setup on Robot & KRL.

Simple uses one selected enabled tool for every artwork color. It shows the tool and base numbers, tip diameter, and drawing, plunge, and retract speeds.

Advanced exposes the tool library, tool colors, offsets, speeds, contact settings, and taught tool-change positions. Source colors match an enabled tool by its color name or exact hex value; unmatched colors fall back to the active tool with a warning.

Switching modes retains the other tool definitions. Save the machine profile to apply changes; dependent toolpaths must be rebuilt. Existing profiles without a saved mode remain Advanced.

Generated multi-tool KRL can move to a taught change pose and select a tool number. It does not operate changer I/O or pause for a manual swap; integrate and validate the cell-specific change sequence."""),
    ("machine", "Machine profiles and coordinates", """A machine profile contains the workspace, HOME pose, motion limits, controller settings, and tool library. It is separate from a job preset.

Set the workspace envelope and draw, standoff, and clearance heights in the intended robot base. Set HOME in axis coordinates. Verify TOOL_DATA, BASE_DATA, tool orientation, payload, and motion limits against the actual cell.

Machine Settings edits a working copy. Save or Save and close validates and applies it; Cancel discards unsaved edits. The Validation tab lists errors and warnings. A profile check cannot establish reachability or collision clearance."""),
    ("ocr", "OCR and text replacement", """Run the artwork workflow first, then open Tools > OCR / Replace text. The controls appear beside the normal artwork preview.

Detect text and select one or more lines, or Shift-drag a custom region. Read the region, correct the wording, and continue to lettering. Compare local fonts or choose a font file; inspect the preview before approving a replacement.

Selected lines can share a font family while keeping individual sizes. Letter fitting, arc sweep, tracking, bold, italic, underline, and strikethrough adjust the replacement. Undo last or Undo all removes approved replacements. Save a project to reopen approved replacements.

To keep approved replacements during a reimport or retrace, enable Keep approved OCR when reimporting or retracing. Review the result after changing the artwork or its settings.

Font matching is approximate. OCR requires the optional Python dependencies and a separately installed Tesseract executable."""),
    ("export", "KRL export", """After generating a toolpath, open Robot & KRL. Choose the machine profile and program name, review Export checks and the tools used, and inspect the read-only generated-file preview.

Preview motion opens generated KRL in playback. Export KRL writes the generated files to a selected folder using the controller encoding and line endings. The program name field is validated when applied, previewed, or exported.

Read all export warnings. Multi-tool output does not include hardware-specific changer actuation or a manual-swap pause. Check tool and base assignments, taught poses, placement, clearances, and controller compatibility before operation."""),
    ("playback", "KRL playback", """Playback displays an approximate path parsed from generated or opened KRL. Use XY, XZ, or YZ view, zoom and pan, motion-type filters, the position slider, and previous/next move controls. Hide code gives the path more room; the source pane follows the active line.

Open KRL loads an external source file. Generated program returns to the current job's KRL. Preview warnings identify unsupported or approximate motion. Filters affect the view only.

Grid displays labeled BASE coordinates in millimeters. Origin centers the projected zero point; Fit restores the program view. Dragging pauses playback.

Marker trace shows the nominal XY footprint of generated drawing moves, using each assigned tool's diameter and color. The background follows the app theme. In dark mode, marker colors are inverted for visibility in the preview only; tool settings and exported KRL are unchanged. Motion shows the planned path; disabling a motion type does not erase the marker trace. External KRL without verified tool data and programs using multiple unresolved BASE frames cannot show a reliable marker trace. Larger programs target about 30 seconds at 1x; the speed slider changes that review rate.

The path and estimated motion time are approximations; preview rate is illustrative. Playback does not simulate the controller, robot reachability, fixtures, or collisions. Validate in the matching KUKA offline simulator."""),
    ("calibration", "Tool calibration", """Tools > Tool calibration creates a labeled KRL coupon for speed samples, fill-spacing samples, or both.

Choose the coupon origin, sample size, gap, and the minimum, maximum, and number of values to test. The generator uses the active machine profile and tool. Review its workspace, heights, speed limits, and output warnings before using the program.

After inspecting the coupon, enter suitable values in the tool or fill settings. Validate the calibration program in the matching offline simulator and the actual cell."""),
    ("files", "Projects and presets", """File > Save project stores the artwork, job settings, machine profile, approved text replacements, and workflow choices in a .v2krl file. Opening it rebuilds the saved workflow as needed.

Job presets store artwork and fitting settings separately from machine profiles. Machine profiles store cell, controller, and tool settings. Export KRL writes robot program files; it is not a project save.

The app asks before replacing or closing a session with unsaved project changes. Keep source artwork and profile backups appropriate for your workflow."""),
    ("shortcuts", "Keyboard shortcuts", """F1 — Open Help for the current workspace.
Ctrl+O — Choose artwork.
Ctrl+Shift+O — Open project.
Ctrl+Shift+S — Save project.
Ctrl+S — Export KRL.
Ctrl+G — Generate toolpath.
Ctrl+M — Open machine settings.
Ctrl+P — Open KRL playback when available.
Ctrl+R — Fit the artwork or toolpath view.

With an artwork or toolpath canvas focused: arrow keys pan, + / - zoom, and Home fits the view. Hover or focus supported controls to show tooltips."""),
    ("troubleshooting", "Troubleshooting", """A later workspace tab is unavailable: complete and review the previous stage, then generate the required result.

An image trace is incomplete or noisy: check image interpretation, background, threshold or palette settings, physical size, and excluded colors. Review the raw trace before fitting.

An imported format or OCR is unavailable: check the optional dependencies listed in the README. EPS also needs Ghostscript; OCR needs Tesseract.

Colors use the wrong tool: check whether Tool setup is Simple or Advanced, whether the desired tool is enabled, and whether its color name or hex matches the source. Review toolpath and export warnings.

The playback differs from the controller: playback is an approximate parser, not a KUKA controller or collision simulator. Review its warnings and verify with a matching offline controller."""),
)


def markdown_guide():
    parts = ["# Vector2KRL User Guide", ""]
    for _key, title, body in TOPICS:
        parts.extend((f"## {title}", "", body, ""))
    return "\n".join(parts)
