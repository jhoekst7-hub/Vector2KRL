"""Metadata for an honest marker trace of generated KRL programs.

The robot program is not modified. Matching the emitted Cartesian commands
to the exporter's in-memory move plan lets the preview identify pen-down moves
and their configured tools, including linear-only output with no comments.
"""

import math
import re

from krl_parser import _literals, _pose

_COMMAND = re.compile(r"^\s*(PTP|LIN|CIRC|SLIN|SCIRC|SPL)\s+", re.IGNORECASE)
_HEX_COLOR = re.compile(r"^#[0-9a-fA-F]{6}$")
_BASE_ASSIGNMENT = re.compile(
    r"^\s*(?:\$BASE\s*=\s*BASE_DATA\s*\[\s*(\d+)\s*\]|"
    r"BAS\s*\(\s*#BASE\s*,\s*(\d+)\s*\))", re.IGNORECASE)


def referenced_base_numbers(text):
    """Find literal BASE_DATA/BAS base selections without interpreting code."""
    result = set()
    for raw in text.splitlines():
        match = _BASE_ASSIGNMENT.match(raw.split(";", 1)[0])
        if match:
            result.add(int(match.group(1) or match.group(2)))
    return result


def preview_ink_color(color, invert=False):
    """Return a display-only RGB complement for a dark preview background."""
    if not invert:
        return color
    if not _HEX_COLOR.fullmatch(color):
        raise ValueError("Marker preview colors must use #RRGGBB")
    return "#" + "".join(f"{255 - int(color[i:i + 2], 16):02x}" for i in (1, 3, 5))


def generated_trace_metadata(text, program, profile):
    """Return line-to-tool metadata, or None if the emitted program cannot match.

    Only positions with explicit XYZ coordinates are matched; axis-space HOME
    and tool-change poses have no known Cartesian line in this preview.
    """
    if not text or program is None or profile is None or not hasattr(program, "moves"):
        return None
    lines = []
    for line_number, raw in enumerate(text.splitlines(), 1):
        code = raw.split(";", 1)[0]
        match = _COMMAND.match(code)
        if match and any(_pose(literal) is not None for literal in _literals(code)):
            lines.append((line_number, match.group(1).upper()))
    moves = [move for move in program.moves if not move.is_axis_move]
    if len(lines) != len(moves):
        return None
    metadata = {}
    for (line, kind), move in zip(lines, moves):
        if kind != move.interp.value:
            return None
        tool = profile.tool_library.get(move.tool_id)
        if tool is None:
            return None
        diameter = float(tool.tip_diameter_mm)
        if not math.isfinite(diameter) or diameter <= 0:
            return None
        color = str(tool.color_hex).strip()
        color_known = bool(_HEX_COLOR.fullmatch(color))
        if not color_known:
            color = "#1f2937"
        metadata[line] = {"purpose": move.kind.value.upper(), "tool_id": move.tool_id,
                          "tool_name": tool.name, "width_mm": diameter, "color": color,
                          "base_number": tool.base_number, "color_known": color_known}
    return metadata


class RasterPlayback:
    """Render a sampled motion preview and accumulated nominal ink to images."""

    def __init__(self, samples, screen_points, sample_metadata, visible_kinds,
                 width, height, pixels_per_mm, pending_colors, completed_colors,
                 show_motion=True, show_trace=False, margin=128,
                 background_color=None, reference_lines=(), invert_ink=False):
        from PIL import Image, ImageDraw

        self.Image, self.ImageDraw = Image, ImageDraw
        self.samples = samples
        self.points = screen_points
        self.metadata = sample_metadata
        self.visible_kinds = visible_kinds
        self.pending_colors = pending_colors
        self.completed_colors = completed_colors
        self.show_motion = bool(show_motion)
        self.show_trace = bool(show_trace)
        self.invert_ink = bool(invert_ink)
        self._ink_colors = {}
        self.margin = margin
        self.size = (max(1, width) + 2 * margin, max(1, height) + 2 * margin)
        self.supersample = 2 if self.size[0] * self.size[1] <= 1_500_000 else 1
        self.render_size = (self.size[0] * self.supersample, self.size[1] * self.supersample)
        self.pixels_per_mm = pixels_per_mm
        self.pending = self._blank()
        self.motion = self._blank()
        self.trace = self._blank()
        self.motion_output = self.empty_image()
        self.trace_output = self.empty_image()
        self.frame = 0
        if self.show_motion and len(samples) > 1:
            self._draw_range(self.pending, 1, len(samples) - 1, "pending")
        self.base = None
        self.composite = None
        if background_color is not None:
            self.base = self.Image.new("RGB", self.size, background_color)
            base_draw = self.ImageDraw.Draw(self.base)
            for coordinates, color, line_width in reference_lines:
                shifted = [(coordinates[i] + self.margin, coordinates[i + 1] + self.margin)
                           for i in range(0, len(coordinates), 2)]
                if len(shifted) >= 2:
                    base_draw.line(shifted, fill=color, width=max(1, int(line_width)))
            pending = self.pending_image()
            self.base.paste(pending, (0, 0), pending)
            self.composite = self.base.copy()

    def _blank(self):
        return self.Image.new("RGBA", self.render_size)

    def _point(self, index):
        x, y = self.points[index]
        return ((x + self.margin) * self.supersample,
                (y + self.margin) * self.supersample)

    def _output(self, image):
        if self.supersample == 1:
            return image
        return image.resize(self.size, self.Image.Resampling.BOX)

    def pending_image(self):
        return self._output(self.pending)

    def empty_image(self):
        return self.Image.new("RGBA", self.size)

    def _draw_range(self, image, first, last, mode):
        if first > last:
            return None
        draw = self.ImageDraw.Draw(image)
        current_key = None
        points = []
        dirty = None

        def flush():
            nonlocal dirty
            if current_key is None or len(points) < 2:
                return
            color, width = current_key
            draw.line(points, fill=color, width=width, joint="curve")
            if mode == "trace":
                radius = width / 2
                for x, y in (points[0], points[-1]):
                    draw.ellipse((x-radius, y-radius, x+radius, y+radius), fill=color)
            pad = width / 2 + 2
            xs, ys = zip(*points)
            bounds = (math.floor(min(xs) - pad), math.floor(min(ys) - pad),
                      math.ceil(max(xs) + pad), math.ceil(max(ys) + pad))
            dirty = (bounds if dirty is None else
                     (min(dirty[0], bounds[0]), min(dirty[1], bounds[1]),
                      max(dirty[2], bounds[2]), max(dirty[3], bounds[3])))

        for index in range(first, last + 1):
            sample = self.samples[index]
            if mode == "trace":
                meta = self.metadata[index]
                if meta and meta["purpose"] == "DRAW":
                    diameter = meta["width_mm"] * self.pixels_per_mm * self.supersample
                    limit = max(self.render_size) * 2
                    color = meta["color"]
                    if color not in self._ink_colors:
                        self._ink_colors[color] = preview_ink_color(color, self.invert_ink)
                    key = (self._ink_colors[color], max(1, min(limit, round(diameter))))
                else:
                    key = None
            elif self.visible_kinds.get(sample.kind, False):
                colors = self.pending_colors if mode == "pending" else self.completed_colors
                key = (colors.get(sample.kind, "#7b8794"), 2 * self.supersample)
            else:
                key = None
            if key != current_key:
                flush()
                current_key = key
                points = [self._point(index - 1), self._point(index)] if key else []
            elif key is not None:
                points.append(self._point(index))
        flush()
        return dirty

    def _update_output(self, source, target, bounds):
        if bounds is None:
            return None
        factor = self.supersample
        left = max(0, bounds[0] // factor)
        top = max(0, bounds[1] // factor)
        right = min(self.size[0], math.ceil(bounds[2] / factor))
        bottom = min(self.size[1], math.ceil(bounds[3] / factor))
        if right <= left or bottom <= top:
            return None
        region = source.crop((left * factor, top * factor, right * factor, bottom * factor))
        if factor > 1:
            region = region.resize((right - left, bottom - top), self.Image.Resampling.BOX)
        target.paste(region, (left, top))
        return (left, top, right, bottom)

    def _update_composite(self, bounds):
        if self.composite is None or bounds is None:
            return
        left, top, right, bottom = bounds
        region = self.base.crop(bounds)
        for layer, enabled in ((self.motion_output, self.show_motion),
                               (self.trace_output, self.show_trace)):
            if enabled:
                overlay = layer.crop(bounds)
                region.paste(overlay, (0, 0), overlay)
        self.composite.paste(region, (left, top))

    def advance(self, frame):
        """Return changed progress images; backward scrubbing rebuilds the trace."""
        frame = max(0, min(frame, len(self.samples) - 1))
        reset = frame < self.frame
        if reset:
            self.motion = self._blank()
            self.trace = self._blank()
            self.motion_output = self.empty_image()
            self.trace_output = self.empty_image()
            if self.base is not None:
                self.composite = self.base.copy()
            self.frame = 0
        first = self.frame + 1
        motion_dirty = trace_dirty = None
        if first <= frame:
            if self.show_motion:
                motion_dirty = self._draw_range(self.motion, first, frame, "completed")
                motion_dirty = self._update_output(self.motion, self.motion_output, motion_dirty)
            if self.show_trace:
                trace_dirty = self._draw_range(self.trace, first, frame, "trace")
                trace_dirty = self._update_output(self.trace, self.trace_output, trace_dirty)
        if motion_dirty and trace_dirty:
            dirty = (min(motion_dirty[0], trace_dirty[0]), min(motion_dirty[1], trace_dirty[1]),
                     max(motion_dirty[2], trace_dirty[2]), max(motion_dirty[3], trace_dirty[3]))
        else:
            dirty = motion_dirty or trace_dirty
        self._update_composite(dirty)
        changed = reset or frame != self.frame
        self.frame = frame
        if not changed:
            return None, None
        return (self.motion_output if self.show_motion and (reset or motion_dirty) else None,
                self.trace_output if self.show_trace and (reset or trace_dirty) else None)
