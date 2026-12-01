"""Calibration coupon validation and output checks."""

import math
import unittest
from dataclasses import replace

from calibration_engine import CalibrationOptions, generate_calibration_krl
from machine import factory_profiles


class CalibrationAuditTests(unittest.TestCase):
    def setUp(self):
        self.profile = factory_profiles()[0]
        self.options = CalibrationOptions()

    def test_rejects_nonfinite_options_and_bad_program_names(self):
        for field in ("origin_x_mm", "speed_min_ms", "spacing_min_mm",
                      "sample_width_mm", "sample_gap_mm"):
            with self.subTest(field=field):
                options = replace(self.options, **{field: math.nan})
                with self.assertRaisesRegex(ValueError, "finite number"):
                    generate_calibration_krl(self.profile, options)
        with self.assertRaisesRegex(ValueError, "Program name"):
            generate_calibration_krl(self.profile, replace(self.options, program_name="A" * 25))
        with self.assertRaisesRegex(ValueError, "supported calibration mode"):
            generate_calibration_krl(self.profile, replace(self.options, mode="invalid"))

    def test_coupon_respects_workspace_margin(self):
        self.profile.workspace.margin_mm = 10
        with self.assertRaisesRegex(ValueError, "workspace and margin"):
            generate_calibration_krl(self.profile, replace(self.options, origin_x_mm=5))

    def test_adjusted_draw_height_must_fit_workspace(self):
        self.profile.tool_library.active.contact_z_offset_mm = 1000
        with self.assertRaisesRegex(ValueError, "adjusted draw Z"):
            generate_calibration_krl(self.profile, self.options)

    def test_active_tool_must_be_enabled(self):
        self.profile.tool_library.active.enabled = False
        with self.assertRaisesRegex(ValueError, "active tool is disabled"):
            generate_calibration_krl(self.profile, self.options)

    def test_output_uses_the_controller_line_endings(self):
        self.profile.controller.line_ending = "\r\n"
        text = generate_calibration_krl(self.profile, self.options)
        self.assertTrue(text.endswith("\r\n"))
        self.assertNotIn("\r\r\n", text)
        self.assertIn("; SAMPLE R1 C1", text)


if __name__ == "__main__":
    unittest.main()
