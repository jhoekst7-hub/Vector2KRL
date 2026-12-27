"""Parity and validation checks for the browser's shared-engine adapter."""
import base64
import json
import math
import re
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "web"))

import bridge
from export_engine import export
from machine import MachineProfile, ToolDefinition
from motion_cost import MotionCostProfile
from reconstruction import primitive_points
from toolpath_engine import OrderStrategy, ToolpathEngine, ToolpathOptions
from vector_io import ImportSettings, load
from workflow_options import direct_vector_geometry

MOTION = json.loads((ROOT / "web" / "lite-settings.json").read_text(encoding="utf-8"))

RECT_AND_LINE = '''<svg xmlns="http://www.w3.org/2000/svg" width="100mm" height="50mm" viewBox="0 0 100 50">
  <rect x="10" y="5" width="60" height="30"/>
  <path d="M20 20 L50 30"/>
</svg>'''
CURVES = '''<svg xmlns="http://www.w3.org/2000/svg" width="4in" height="2in" viewBox="0 0 100 50">
 <g transform="translate(4,3)"><path d="M 5 25 C 15 2, 36 2, 46 25 S 78 48, 89 25"/>
 <circle cx="50" cy="25" r="8"/></g><text x="5" y="20">Ignored</text>
</svg>'''


def desktop(svg, settings, scale):
    """Invoke the actual desktop APIs independently of bridge helper functions."""
    with tempfile.TemporaryDirectory() as directory:
        path = Path(directory) / "fixture.svg"
        path.write_text(svg, encoding="utf-8")
        imported = load(path, ImportSettings(
            curve_tolerance=0.0025, unit_scale=scale, flip_y=True,
            origin_reference="Artwork bounds", origin_anchor=settings["origin"],
            origin_offset=(settings["offset_x_mm"], settings["offset_y_mm"]),
            rotation_deg=settings.get("rotation_deg", 0),
            optimize_order=False))
        machine = MachineProfile(name="Vector2KRL Lite")
        machine.workspace.z_min, machine.workspace.z_max = -5000, 5000
        machine.workspace.draw_z = settings["draw_z_mm"]
        machine.workspace.standoff_z = settings["standoff_z_mm"]
        machine.workspace.clearance_z = settings["clearance_z_mm"]
        machine.motion_limits.max_axis_velocity_pct = MOTION["travel_speed_pct"]
        machine.motion_limits.max_axis_accel_pct = MOTION["axis_acceleration_pct"]
        machine.motion_limits.payload_kg = MOTION["payload_kg"]
        for number in range(1, 7):
            machine.home.values[f"A{number}"] = MOTION[f"home_a{number}"]
        for name in ("max_cp_velocity_ms", "max_cp_accel_ms2", "apo_cdis_mm",
                     "apo_cvel_pct", "apo_cptp_pct", "advance_run"):
            setattr(machine.motion_limits, name, MOTION[name])
        machine.controller.program_name = settings["program_name"]
        machine.controller.curve_mode = "auto"
        machine.tool_library.mode = "simple"
        tool = ToolDefinition(
            tool_id="marker", name="MARKER", tool_number=settings["tool_number"],
            base_number=settings["base_number"], draw_speed_ms=MOTION["draw_speed_ms"],
            plunge_speed_ms=MOTION["plunge_speed_ms"], retract_speed_ms=MOTION["retract_speed_ms"],
            draw_accel_ms2=MOTION["draw_accel_ms2"], plunge_accel_ms2=MOTION["plunge_accel_ms2"],
            retract_accel_ms2=MOTION["retract_accel_ms2"])
        tool.offset.a, tool.offset.b, tool.offset.c = (MOTION["orientation_a"],
                                                      MOTION["orientation_b"],
                                                      MOTION["orientation_c"])
        machine.tool_library.add(tool)
        geometry, report = direct_vector_geometry(
            imported.contours, output_profile=MotionCostProfile.from_controller(machine.controller))
        planned = ToolpathEngine(ToolpathOptions(order_strategy=OrderStrategy.AS_IMPORTED,
            allow_reverse=False, rotate_closed_starts=False, group_by_tool=False)).plan(geometry, machine)
        output = export(planned, machine)
        return imported, report, planned, output


SETTINGS = {"width_mm": 120, "height_mm": 60, "origin": "Center",
            "offset_x_mm": 10, "offset_y_mm": -5, "tool_number": 4, "base_number": 7,
            "draw_z_mm": -2, "standoff_z_mm": 3, "clearance_z_mm": 20,
            "program_name": "TEST_DRAW"}


class BridgeParityTests(unittest.TestCase):
    def test_reuses_fitted_geometry_only_for_matching_artwork_placement(self):
        bridge._geometry_cache = None
        self.addCleanup(setattr, bridge, "_geometry_cache", None)
        with patch.object(bridge, "direct_vector_geometry", wraps=direct_vector_geometry) as fit:
            first = bridge.run({"action": "generate", "svg": RECT_AND_LINE, "settings": SETTINGS})
            changed_machine = dict(SETTINGS, tool_number=8)
            second = bridge.run({"action": "generate", "svg": RECT_AND_LINE, "settings": changed_machine})
            self.assertTrue(first["ok"] and second["ok"])
            self.assertEqual(fit.call_count, 1)
            self.assertIn("BAS(#TOOL, 8)", second["files"][0]["content"])
            self.assertIn(f"V_DRAW    = {MOTION['draw_speed_ms']:.4f}", second["files"][0]["content"])
            rotated = bridge.run({"action": "generate", "svg": RECT_AND_LINE,
                                  "settings": dict(SETTINGS, rotation_deg=90)})
            self.assertTrue(rotated["ok"], rotated.get("error"))
            self.assertEqual(fit.call_count, 2)
            self.assertAlmostEqual(rotated["artwork"]["width_mm"], 60)
            self.assertAlmostEqual(rotated["artwork"]["height_mm"], 120)
            resized = dict(SETTINGS, width_mm=180, height_mm=90)
            third = bridge.run({"action": "generate", "svg": RECT_AND_LINE, "settings": resized})
            self.assertTrue(third["ok"])
            self.assertEqual(fit.call_count, 3)
            self.assertAlmostEqual(third["artwork"]["width_mm"], 180)

    def test_bundled_vector_artwork_generates_krl(self):
        for name in ("tennessee-power-t.svg", "ut-applied-engineering.svg", "motion-lab.svg"):
            with self.subTest(artwork=name):
                source = (ROOT / "vector2krl_samples" / name).read_text(encoding="utf-8")
                result = bridge.run({"action": "generate", "svg": source})
                self.assertTrue(result["ok"], result.get("error"))
                self.assertGreater(result["artwork"]["contour_count"], 0)
                self.assertTrue(result["files"])
                self.assertTrue(result["strokes"])

    def assert_matches_desktop(self, svg, settings, scale):
        result = bridge.run({"action": "generate", "svg": svg, "settings": settings})
        self.assertTrue(result["ok"], result.get("error"))
        imported, report, plan, output = desktop(svg, settings, scale)
        self.assertEqual(result["artwork"]["contour_count"], len(imported.contours))
        for actual, expected in zip(result["artwork"]["bounds_mm"], imported.bounds):
            self.assertAlmostEqual(actual, expected, places=7)
        self.assertEqual(result["contours"], [list(map(list, c)) for c in imported.contours])
        self.assertEqual(result["report"]["stroke_count"], len(plan.strokes))
        self.assertAlmostEqual(result["report"]["draw_length_mm"], plan.report.draw_length_mm)
        self.assertAlmostEqual(result["report"]["travel_length_mm"], plan.report.travel_length_mm)
        self.assertEqual(result["strokes"], [
            {"order": s.order, "points": list(map(list, primitive_points(s.contour.primitives, 0.01))),
             "closed": s.contour.closed} for s in plan.strokes])
        self.assertEqual([(m["kind"], m["interp"], m["x"], m["y"], m["z"], m["axis"])
                          for m in result["moves"]],
                         [(m.kind.value, m.interp.value, m.x, m.y, m.z, m.axis)
                          for m in output.program.moves])
        for warning in imported.warnings + report.warnings + plan.report.warnings + output.warnings:
            self.assertIn(warning, result["warnings"])
        file = result["files"][0]
        desktop_text = output.files[file["name"]]
        # The emitter timestamps programs to the minute.
        clean = lambda s: re.sub(r"; Created : .*", "; Created : <time>", s)
        self.assertEqual(clean(file["content"]), clean(desktop_text))
        self.assertEqual(base64.b64decode(file["bytes_base64"]), file["content"].encode("cp1252"))
        self.assertNotIn(b"\n", base64.b64decode(file["bytes_base64"]).replace(b"\r\n", b""))
        self.assertIn(f"V_TRAVEL = {MOTION['travel_speed_pct']}", file["content"])
        return result

    def test_preset_motion_reaches_krl_and_cannot_be_overridden(self):
        result = bridge.run({"action": "generate", "svg": RECT_AND_LINE, "settings": SETTINGS})
        self.assertTrue(result["ok"], result.get("error"))
        text = result["files"][0]["content"]
        self.assertIn(f"V_TRAVEL = {MOTION['travel_speed_pct']}", text)
        self.assertIn(f"V_LIFT   = {min(40, MOTION['travel_speed_pct'])}", text)
        self.assertIn(f"A_TRAVEL = {MOTION['axis_acceleration_pct']}", text)
        for name, field in (("V_DRAW", "draw_speed_ms"), ("V_PLUNGE", "plunge_speed_ms"),
                            ("V_RETRACT", "retract_speed_ms")):
            self.assertRegex(text, rf"{name}\s*= {MOTION[field]:.4f}")
        for name in ("travel_speed_pct", "axis_acceleration_pct", "draw_speed_ms",
                     "plunge_speed_ms", "retract_speed_ms", "apo_cdis_mm"):
            with self.subTest(name=name):
                attempted = bridge.run({"action": "generate", "svg": RECT_AND_LINE,
                                        "settings": dict(SETTINGS, **{name: 1})})
                self.assertFalse(attempted["ok"])
                self.assertIn("Robot settings are fixed", attempted["error"])

    def test_artwork_rotation_preserves_size_and_places_rotated_bounds(self):
        rotated = dict(SETTINGS, rotation_deg=90)
        result = self.assert_matches_desktop(RECT_AND_LINE, rotated, 2)
        for actual, expected in zip(result["artwork"]["bounds_mm"], [-20, -65, 40, 55]):
            self.assertAlmostEqual(actual, expected, places=6)
        for angle in (-45, 45):
            with self.subTest(angle=angle):
                result = bridge.run({"action": "inspect", "svg": RECT_AND_LINE,
                                     "settings": dict(SETTINGS, rotation_deg=angle)})
                self.assertTrue(result["ok"], result.get("error"))
                extent = (120 + 60) / math.sqrt(2)
                self.assertAlmostEqual(result["artwork"]["width_mm"], extent, places=6)
                self.assertAlmostEqual(result["artwork"]["height_mm"], extent, places=6)

    def test_rect_and_line_with_placement_and_settings(self):
        result = self.assert_matches_desktop(RECT_AND_LINE, SETTINGS, 2)
        self.assertEqual(result["source"]["width_mm"], 100)
        self.assertEqual(result["source"]["height_mm"], 50)
        self.assertTrue(result["source"]["unit_confident"])
        self.assertEqual(result["artwork"]["bounds_mm"], [-50, -35, 70, 25])
        self.assertIn("BAS(#TOOL, 4)", result["files"][0]["content"])
        self.assertIn("BAS(#BASE, 7)", result["files"][0]["content"])

    def test_curves_and_import_warnings(self):
        settings = dict(SETTINGS, width_mm=None, height_mm=None)
        result = self.assert_matches_desktop(CURVES, settings, 1)
        self.assertEqual(result["source"]["units"], "in")
        self.assertTrue(any("text" in w.lower() for w in result["warnings"]))
        self.assertTrue(any(m["interp"] == "CIRC" for m in result["moves"]))

    def test_unitless_and_invalid_dimension_warning(self):
        unitless = '<svg viewBox="0 0 100 100"><path d="M0 0L100 100"/></svg>'
        result = bridge.run({"action": "inspect", "svg": unitless})
        self.assertTrue(result["ok"])
        self.assertFalse(result["source"]["unit_confident"])
        self.assertTrue(any("96 dpi" in w for w in result["warnings"]))
        percent = unitless.replace('<svg ', '<svg width="100%" height="100%" ')
        result = bridge.run({"action": "inspect", "svg": percent})
        self.assertIsNone(result["source"]["width_mm"])
        self.assertTrue(any("unsupported" in w for w in result["warnings"]))

    def test_vertical_line_scales_from_height(self):
        svg = '<svg width="100mm" height="100mm" viewBox="0 0 100 100"><line x1="20" y1="10" x2="20" y2="50"/></svg>'
        result = bridge.run({"action": "generate", "svg": svg,
                             "settings": {"width_mm": 0, "height_mm": 80}})
        self.assertTrue(result["ok"], result.get("error"))
        self.assertEqual(result["artwork"]["width_mm"], 0)
        self.assertAlmostEqual(result["artwork"]["height_mm"], 80)

    def test_offset_is_not_silently_clamped_by_desktop_config(self):
        result = bridge.run({"action": "inspect", "svg": RECT_AND_LINE,
                             "settings": {"offset_x_mm": 8000, "offset_y_mm": -8000}})
        self.assertTrue(result["ok"], result.get("error"))
        self.assertEqual(result["artwork"]["bounds_mm"][:2], [8000, -8000])

    def test_preset_home_orientation_and_load_reach_krl(self):
        result = bridge.run({"action": "generate", "svg": RECT_AND_LINE, "settings": SETTINGS})
        self.assertTrue(result["ok"], result.get("error"))
        home = result["moves"][0]
        self.assertEqual(home["kind"], "home")
        self.assertEqual(home["axis"], {f"A{i}": MOTION[f"home_a{i}"] for i in range(1, 7)})
        draw = next(m for m in result["moves"] if m["kind"] == "draw")
        self.assertEqual((draw["a"], draw["b"], draw["c"]),
                         tuple(MOTION[f"orientation_{axis}"] for axis in "abc"))
        text = result["files"][0]["content"]
        self.assertIn(",".join(f"A{i} {MOTION[f'home_a{i}']:.3f}" for i in range(1, 7)), text)
        self.assertIn(",".join(f"{axis.upper()} {MOTION[f'orientation_{axis}']:.3f}" for axis in "abc"), text)
        if MOTION["payload_kg"]:
            self.assertIn(f"$LOAD.M = {MOTION['payload_kg']:.3f}", text)
        for name in [*(f"home_a{i}" for i in range(1, 7)),
                     *(f"orientation_{axis}" for axis in "abc"), "payload_kg"]:
            with self.subTest(name=name):
                attempted = bridge.run({"action": "generate", "svg": RECT_AND_LINE,
                                        "settings": dict(SETTINGS, **{name: 1})})
                self.assertFalse(attempted["ok"])
                self.assertIn("Robot settings are fixed", attempted["error"])

    def test_zero_payload_explicitly_warns_no_load_is_set(self):
        with patch.dict(bridge.SITE_PRESET, {"payload_kg": 0}):
            result = bridge.run({"action": "generate", "svg": RECT_AND_LINE})
        self.assertTrue(result["ok"], result.get("error"))
        self.assertNotIn("$LOAD.M =", result["files"][0]["content"])
        self.assertTrue(any("does not set $LOAD.M" in w for w in result["warnings"]))

    def test_validation_rejects_unsafe_or_invalid_requests(self):
        cases = [
            {"action": "inspect", "svg": '<!DOCTYPE svg [<!ENTITY a "x">]><svg>&a;</svg>'},
            {"action": "inspect", "svg": "<svg>"},
            {"action": "generate", "svg": RECT_AND_LINE, "settings": {"draw_z_mm": 10}},
            {"action": "generate", "svg": RECT_AND_LINE, "settings": {"travel_speed_pct": 80}},
            {"action": "generate", "svg": RECT_AND_LINE, "settings": {"draw_speed_ms": 0}},
            {"action": "generate", "svg": RECT_AND_LINE, "settings": {"program_name": "1BAD"}},
            {"action": "generate", "svg": RECT_AND_LINE, "settings": {"width_mm": 120, "height_mm": 20}},
            {"action": "generate", "svg": RECT_AND_LINE, "settings": {"home_a1": 361}},
            {"action": "generate", "svg": RECT_AND_LINE, "settings": {"orientation_c": -181}},
            {"action": "generate", "svg": RECT_AND_LINE, "settings": {"payload_kg": float("nan")}},
            {"action": "inspect", "svg": '<svg><line x1="nan" y1="0" x2="1" y2="1"/></svg>'},
        ]
        for case in cases:
            with self.subTest(case=case):
                result = bridge.run(case)
                self.assertFalse(result["ok"], result)
                self.assertTrue(result["error"])


if __name__ == "__main__":
    unittest.main()
