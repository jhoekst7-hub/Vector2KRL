"""Small, keyboard-aware help popups shared by the desktop interface."""

import tkinter as tk


SETTING_HELP = {
    "import.origin_reference": "Choose whether the artwork bounds or the source file frame defines the anchor locations.",
    "import.origin_point_x_mm": "X coordinate of the selected origin point, in millimeters.",
    "import.origin_point_y_mm": "Y coordinate of the selected origin point, in millimeters.",
    "import.fit_width_mm": "Maximum width of the fitted artwork box.",
    "import.fit_height_mm": "Maximum height of the fitted artwork box.",
    "geo.resample_step_mm": "Target spacing between points when resampling repaired contours.",
    "geo.generate_arcs": "Allow circular CIRC moves where a contour fits within the active tolerance.",
    "geo.spline_policy": "Choose how freeform geometry is emitted or rejected when it cannot be represented by lines and arcs.",
    "geo.force_corner_lines": "Preserve protected corners with straight motion near the corner.",
    "geo.minimum_line_length_mm": "Minimum accepted length for fitted straight sections.",
    "geo.line_merge_angle_deg": "Maximum angle difference considered when merging nearby straight sections.",
    "geo.spline_tolerance_mm": "Allowed deviation when fitting freeform spline candidates.",
    "geo.minimum_spline_length_mm": "Freeform sections shorter than this are not fitted as splines.",
    "geo.maximum_spline_spacing_mm": "Largest spacing allowed between spline waypoints.",
    "geo.maximum_spline_points": "Maximum number of waypoints used in a fitted spline candidate.",
    "geo.arc_tolerance_mm": "Allowed deviation for a circular fit, subject to the total shape-error limit.",
    "geo.smoothing_passes": "Number of smoothing passes applied in the repair workflow.",
    "geo.smoothing_strength": "Amount of smoothing applied per pass in the repair workflow.",
    "geo.prefer_smooth_fit": "Prefer smoother fitted motion when candidates meet the accuracy limit.",
    "geo.edge_noise_enabled": "Consider reconstructing noisy boundaries within the permitted edge shift.",
    "geo.workflow": "Preserve the source or enable the noise-repair workflow.",
    "image.mode": "Choose color regions, color centerlines, monochrome boundaries, or monochrome centerlines.",
    "image.background": "Auto excludes the edge-connected background; Keep all colors retains it.",
    "image.min_color_percent": "Minimum image coverage for a detected palette color.",
    "image.palette_colors": "Maximum number of colors used to approximate the source image.",
    "image.threshold": "Brightness threshold used by monochrome tracing.",
    "geo.total_error_mm": "Maximum sampled deviation used to accept a fitted geometry candidate.",
    "toolpath.marker_compensation": "Offset closed paths inside or outside by half the assigned tip diameter; open paths remain centered.",
    "toolpath.marker_compensation_rules": "Layer and contour overrides for the default marker-width compensation.",
    "tool.name": "Name used to identify the drawing tool.",
    "base.name": "Name used to identify the robot base.",
    "tool.ori_a": "Tool orientation A in degrees.",
    "tool.ori_c": "Tool orientation C in degrees.",
    "tool.status": "KUKA status value; use only after verifying the robot configuration.",
    "tool.turn": "KUKA turn value; use only after verifying the robot configuration.",
    "acc.plunge": "Acceleration used for the approach to the drawing surface.",
    "acc.retract": "Acceleration used when lifting off the drawing surface.",
    "acc.travel_pct": "Axis acceleration percentage for travel motion.",
    "acc.lift_pct": "Axis acceleration percentage for vertical lift motion.",
}


MACHINE_HELP = {
    "Profile name": "Name used to save and identify this machine profile.",
    "Robot model": "Robot and controller description recorded with the profile.",
    "Description": "Optional description of the cell or its intended use.",
    "Max CP velocity": "Upper limit for commanded continuous-path velocity.",
    "Max CP accel": "Upper limit for commanded continuous-path acceleration.",
    "Code target": "Controller language used for generated programs.",
    "Primitive fit tolerance": "Tolerance used for fitting motion primitives, in millimeters.",
    "Header note": "Optional comment included in the generated program header.",
    "Name": "Descriptive name for this tool.",
    "Type": "Physical tool category, such as marker, pen, brush, or scribe.",
    "TOOL_DATA index": "Controller tool number used in TOOL_DATA and BAS(#TOOL,n).",
    "BASE_DATA index": "Controller base number used in BASE_DATA and BAS(#BASE,n).",
    "Colour name": "Optional color name used to match a source layer to this tool in Advanced mode.",
    "Colour hex": "Exact source-layer color in #RRGGBB form for Advanced tool assignment.",
    "Tip diameter": "Physical tip diameter used for marker-width compensation.",
    "Draw speed": "Commanded tool speed while drawing on the surface.",
    "Draw accel": "Commanded acceleration for drawing; the machine limit can cap it.",
    "Plunge speed": "Controlled approach speed to the drawing surface.",
    "Retract speed": "Speed for the first move away from the drawing surface.",
    "Contact Z offset": "Adjusts the contact plane for this tool relative to the machine draw Z.",
    "Overtravel": "Additional downward travel for a compliant or spring-loaded holder.",
    "Use tool-change pose": "Use this tool's taught axis-space change pose when a change is needed. Changer I/O is not generated.",
    "Change dwell": "Wait time after reaching the tool-change position.",
    "Enabled": "Allow this tool to be selected for toolpaths.",
    "Draw (contact)": "Drawing-surface contact plane in the selected robot base.",
    "Standoff": "Approach height above the contact plane.",
    "Clearance (pen up)": "Travel height between drawing blocks; verify clearance in the actual cell.",
    "Edge margin": "Keep artwork inside the workspace envelope by this margin.",
    "Program name": "KRL program identifier: start with a letter and use up to 24 letters, digits, or underscores.",
    "Target KSS version": "Controller software version recorded in the program; validate with a matching simulator.",
    "Path output": "Select spline blocks, conventional line/arc output, or linear-only output.",
    "Payload (kg)": "Configured payload used by robot motion planning.",
    "Inline literals (no .dat)": "Write poses in the source program rather than in a separate data file.",
    "Emit FOLD blocks": "Include KUKA FOLD comments that organize code on the pendant.",
    "Coordinate decimals": "Number of decimal places written for coordinates.",
    "Write S/T on first point": "Pin the robot configuration on the first point; verify the real Status and Turn values.",
    "Status (S)": "KUKA status value used when S/T output is enabled.",
    "Turn (T)": "KUKA turn value used when S/T output is enabled.",
}


ACTION_HELP = {
    "Choose artwork…": "Select artwork and stage its preview without starting import or tracing.",
    "Choose image or vector artwork...": "Select artwork and stage its preview without starting import or tracing.",
    "Change artwork...": "Choose different artwork. Unsaved project changes are checked first.",
    "Import direct paths": "Import and review the source's direct vector paths.",
    "Import vector": "Import vector paths for cleanup and robot-geometry fitting.",
    "Trace image": "Trace the staged image with the current image and color settings.",
    "Continue to toolpath": "Approve the current fitted artwork and open Toolpath.",
    "Refresh geometry": "Rebuild the pending geometry or toolpath after settings change.",
    "Auto refresh": "Rebuild pending results automatically after settings change.",
    "Automatically link strokes": "Choose stroke order, direction, and closed-loop starts to reduce pen-up travel.",
    "Outline only (ignore inner contours)": "Suppress nested inner contours when planning the toolpath.",
    "Fill closed contours with hatch strokes": "Generate hatch lines inside enabled closed contours.",
    "Crosshatch second pass at 90 deg": "Add a second hatch pass perpendicular to the first.",
    "Alternate direction on adjacent lines": "Alternate hatch direction to reduce pen-up travel.",
    "Keep contour outlines": "Keep the original outline strokes along with hatch fill.",
    "Fill selected contours only": "Limit hatch fill to the enabled contours selected in the Contours tab.",
    "Apply setting": "Apply the selected marker-width rule to the chosen artwork, layer, or contour.",
    "Clear overrides": "Remove layer and contour compensation overrides.",
    "Apply to selected": "Apply the selected compensation rule to the selected contours.",
    "Clear selected overrides": "Remove compensation overrides from selected contours.",
    "Select shown": "Select all contours currently visible in the filtered table.",
    "Clear selection": "Clear the contour selection without disabling contours.",
    "Toggle selected": "Switch the enabled state of selected contours.",
    "Turn selected off": "Exclude the selected contours from the generated toolpath.",
    "Turn selected on": "Include the selected contours when generating the toolpath.",
    "Reverse selected": "Reverse the direction of the selected contour.",
    "Move up": "Move the selected contour earlier in the contour list.",
    "Move down": "Move the selected contour later in the contour list.",
    "Generate  (Ctrl+G)": "Generate a toolpath from the approved artwork and current options.",
    "Save accepted plan JSON": "Save the accepted geometry and toolpath as a JSON interchange file.",
    "Photo overlay": "Show the source image beneath the artwork geometry.",
    "Grid": "Show or hide the coordinate grid in the artwork and toolpath views.",
    "Fit": "Fit the current drawing or path into the preview.",
    "−": "Zoom out from the preview center.",
    "-": "Zoom out from the preview center.",
    "+": "Zoom in toward the preview center.",
    "Layers": "Choose preview layers and inspection tools; these options do not change the exported geometry.",
    "Raw source": "Show the imported paths before geometry fitting.",
    "Raw imported": "Show the imported paths before geometry fitting.",
    "Cleaned": "Show the processed contours before final motion fitting.",
    "Raw trace": "Show the raw paths traced from the source image.",
    "Contour fit": "Show the cleaned image contours before motion fitting.",
    "Geometry fit": "Show the fitted robot-motion geometry.",
    "Fitted primitives": "Show the fitted lines, arcs, and spline candidates.",
    "Generated toolpath": "Show the generated drawing and travel moves.",
    "PTP": "Show or hide PTP travel moves in the preview.",
    "LIN": "Show or hide linear drawing moves in the preview.",
    "CIRC": "Show or hide circular drawing moves in the preview.",
    "SPL": "Show or hide spline drawing moves in the preview.",
    "← Previous": "Return to the previous artwork workflow stage.",
    "Settings...": "Open the machine profile editor.",
    "Manage": "Duplicate, delete, or set the default machine profile.",
    "Apply name": "Validate and apply the KRL program name.",
    "More": "Open additional playback actions.",
    "Origin": "Center the playback view on the program origin.",
    "Motion": "Show or hide motion paths without changing the program.",
    "Preview motion": "Open the generated KRL in the approximate playback preview.",
    "Export KRL...": "Save the generated KRL files to a selected folder.",
    "Tool setup...": "Choose a simple single-tool or advanced multi-tool machine setup.",
    "Tool calibration...": "Generate a labeled speed and fill-spacing calibration program.",
    "Detect text": "Find candidate text lines or curved lettering in the loaded artwork.",
    "Whole artwork": "Select the entire artwork as the text-recognition region.",
    "Select all lines": "Select all detected text lines for a shared-font operation.",
    "Use one font for selected lines": "Use the same font family for selected lines while retaining individual line sizes.",
    "Read selected region": "Run OCR on the selected region; review and correct the recognized wording.",
    "Compare fonts after OCR": "Start comparing local fonts after the selected region is read.",
    "Find font & preview": "Search local fonts for the wording and preview the fit on the artwork.",
    "Compare local fonts": "Rank installed fonts against the selected text region.",
    "Choose font file": "Choose a local font file instead of using an automatic recommendation.",
    "Screen fonts by first distinctive letter": "Reject poor font candidates early using a representative letter.",
    "Fit each letter to its source position": "Adjust letter positions to follow the detected source lettering.",
    "Preview lettering": "Show the selected font and adjustments on the artwork without approving replacement.",
    "Clear preview": "Remove the unapproved lettering preview.",
    "Approve replacement": "Replace the selected source vectors with the reviewed lettering.",
    "Undo last": "Remove the most recently approved text replacement.",
    "Undo all": "Remove all approved text replacements after confirmation.",
    "Zoom to selection": "Fit the selected text region into the artwork preview.",
    "Open KRL...": "Open an external KUKA source file in the approximate playback viewer.",
    "Generated program": "Switch playback back to the KRL generated from the current job.",
    "Hide code": "Hide the source pane to give the motion preview more room.",
    "Show code": "Show the source pane beside the motion preview.",
    "Motion types": "Choose which motion types are visible; this does not change exported KRL.",
    "Previous move": "Pause playback and move to the previous parsed motion.",
    "Next move": "Pause playback and move to the next parsed motion.",
    "Play": "Play the approximate parsed path; preview speed is illustrative.",
    "Pause": "Pause the current playback.",
    "Reset": "Pause playback and return to its first position.",
    "Preview warnings (0)": "Show parsing warnings that may affect the displayed path.",
    "Zoom +": "Zoom in on the path preview.",
    "Zoom -": "Zoom out of the path preview.",
    "Simple — one tool": "Use one selected tool for every artwork color; retain other tool definitions for Advanced mode.",
    "Advanced — multiple tools": "Assign artwork colors to different tools and configure their tool-change positions.",
    "Apply to tool": "Apply the edited fields to this tool in the working machine profile.",
    "Save and close": "Validate and save this machine profile, then close the settings window.",
    "Generate calibration KRL": "Create a KRL coupon using the current calibration settings and machine profile.",
}


def setting_help(setting):
    text = setting.help or SETTING_HELP.get(setting.key, "")
    if not text and setting.key.startswith("robot.home_"):
        text = "Axis-space HOME position for this robot axis, in degrees."
    return text


def machine_field_help(label, group="", help_text=""):
    if help_text:
        return help_text
    if label in MACHINE_HELP:
        return MACHINE_HELP[label]
    if label in ("A1", "A2", "A3", "A4", "A5", "A6"):
        return f"{label} axis position in degrees for {group or 'this pose'}."
    if label in ("X", "Y", "Z", "A", "B", "C") and "TCP offset" in group:
        return f"{label} component of the tool offset relative to the mounting flange."
    if label in ("X min", "X max", "Y min", "Y max", "Z min", "Z max"):
        return f"{label} boundary of the machine workspace in the selected base."
    return ""


class ToolTip:
    def __init__(self, widget, text, delay_ms=650):
        self.widget = widget
        self.text = text
        self.delay_ms = delay_ms
        self.after_id = None
        self.window = None
        widget.bind("<Enter>", self.schedule, add="+")
        widget.bind("<Leave>", self.hide, add="+")
        widget.bind("<FocusIn>", self.schedule, add="+")
        widget.bind("<FocusOut>", self.hide, add="+")
        widget.bind("<ButtonPress>", self.hide, add="+")
        widget.bind("<KeyPress-Escape>", self.hide, add="+")
        widget.bind("<Destroy>", self._destroy, add="+")

    def schedule(self, _event=None):
        self.hide()
        try:
            self.after_id = self.widget.after(self.delay_ms, self.show)
        except tk.TclError:
            self.after_id = None

    def show(self):
        self.after_id = None
        try:
            if not self.widget.winfo_exists() or not self.widget.winfo_ismapped():
                return
            message = self.text() if callable(self.text) else self.text
            if not message:
                return
            window = tk.Toplevel(self.widget)
            self.window = window
            window.withdraw()
            window.overrideredirect(True)
            window.transient(self.widget.winfo_toplevel())
            label = tk.Label(window, text=message, justify="left", wraplength=340,
                             bg="#2f3440", fg="#f0f2f6", padx=9, pady=7,
                             relief="solid", borderwidth=1, font=("Segoe UI", 9))
            label.pack()
            window.update_idletasks()
            width, height = window.winfo_reqwidth(), window.winfo_reqheight()
            x = min(max(0, self.widget.winfo_rootx()),
                    max(0, self.widget.winfo_screenwidth() - width - 8))
            y = self.widget.winfo_rooty() + self.widget.winfo_height() + 6
            if y + height > self.widget.winfo_screenheight():
                y = max(0, self.widget.winfo_rooty() - height - 6)
            window.geometry(f"+{x}+{y}")
            window.deiconify()
        except tk.TclError:
            self.hide()

    def hide(self, _event=None):
        if self.after_id is not None:
            try:
                self.widget.after_cancel(self.after_id)
            except tk.TclError:
                pass
            self.after_id = None
        if self.window is not None:
            try:
                self.window.destroy()
            except tk.TclError:
                pass
            self.window = None

    def _destroy(self, event):
        if event.widget is self.widget:
            self.hide()


def add_tooltip(widget, text, *, delay_ms=650, replace=False):
    if not text:
        return None
    existing = getattr(widget, "_tooltip", None)
    if existing is not None:
        if replace:
            existing.text = text
        return existing
    widget._tooltip = ToolTip(widget, text, delay_ms=delay_ms)
    return widget._tooltip


def apply_tooltips(parent):
    """Attach common action descriptions to controls already present below parent."""
    for widget in parent.winfo_children():
        try:
            label = widget.cget("text") if "text" in widget.keys() else ""
            description = ACTION_HELP.get(label)
            if description:
                add_tooltip(widget, description)
            apply_tooltips(widget)
        except tk.TclError:
            continue
