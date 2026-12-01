"""Basic synthetic comparison of the built-in tracer and VTracer.

This is an opt-in integration test: VTracer is intentionally not a mandatory
application dependency. The test also sends both outputs through the normal
geometry, toolpath, KRL export, and parser stages.
"""

from __future__ import annotations

import importlib.util
import math
import tempfile
import unittest
from pathlib import Path

from PIL import Image, ImageDraw

import vector_io
from config import Config, build_geometry_options
from export_engine import export
from geometry_engine import GeometryEngine
from image_trace import available as raster_available
from krl_parser import parse_krl
from machine import factory_profiles
from toolpath_engine import ToolpathEngine
from vector_io import ImportSettings


HAS_VTRACER = importlib.util.find_spec("vtracer") is not None


def make_basic_images(folder: Path) -> dict[str, Path]:
    """Create fixed, high-contrast 512 px fixtures with known topology."""
    cases: dict[str, Path] = {}

    disk = Image.new("RGB", (512, 512), "white")
    ImageDraw.Draw(disk).ellipse((120, 120, 392, 392), fill="black")
    cases["disk"] = folder / "disk.png"
    disk.save(cases["disk"])

    ring = Image.new("RGB", (512, 512), "white")
    ring_draw = ImageDraw.Draw(ring)
    ring_draw.ellipse((100, 100, 412, 412), fill="black")
    ring_draw.ellipse((170, 170, 342, 342), fill="white")
    cases["ring"] = folder / "ring.png"
    ring.save(cases["ring"])

    stroke = Image.new("RGB", (512, 512), "white")
    ImageDraw.Draw(stroke).line((100, 256, 412, 256), fill="black", width=20)
    cases["thick_open_stroke"] = folder / "thick_open_stroke.png"
    stroke.save(cases["thick_open_stroke"])

    return cases


def trace_with_vtracer(image_path: Path, svg_path: Path) -> None:
    import vtracer

    if hasattr(vtracer, "convert_image_to_svg_py"):
        # Stable 0.6.x Python bindings.
        vtracer.convert_image_to_svg_py(
            str(image_path),
            str(svg_path),
            colormode="binary",
            hierarchical="cutout",
            mode="spline",
            filter_speckle=0,
            path_precision=3,
        )
        return

    # 1.0.x bindings use a reusable Config object and expose presets.
    config = vtracer.Config.bw()
    config.hierarchical = "cutout"
    config.mode = "spline"
    config.filter_speckle = 0
    config.path_precision = 3
    config.convert_file(str(image_path), str(svg_path))


def load_with_current_tracer(image_path: Path):
    return vector_io.load(
        image_path,
        ImportSettings(
            image_mode="Monochrome",
            image_width_mm=100.0,
            image_threshold=128.0,
            image_blur_px=0.0,
            origin_offset=(10.0, 10.0),
            min_contour_length=0.1,
            close_tolerance=0.05,
        ),
    )


def load_vtracer_svg(svg_path: Path):
    return vector_io.load(
        svg_path,
        ImportSettings(
            fit_to=(100.0, 100.0),
            curve_tolerance=0.05,
            origin_offset=(10.0, 10.0),
            min_contour_length=0.1,
            close_tolerance=0.05,
        ),
    )


def run_downstream(contours):
    cfg = Config()
    infos, geometry_report = GeometryEngine().process(
        contours, build_geometry_options(cfg)
    )
    if not infos:
        raise AssertionError(
            f"geometry stage returned no contours: {geometry_report.warnings}"
        )

    profile = factory_profiles()[1]
    toolpath = ToolpathEngine().plan(infos, profile)
    result = export(toolpath, profile)
    simulation = parse_krl(result.primary_text, sample_step_mm=1.0)
    if not simulation.samples:
        raise AssertionError(
            f"KRL parser produced no samples: {simulation.warnings}"
        )
    max_fit_error = max(info.measured_error_mm for info in infos)
    if max_fit_error > cfg["geo.total_error_mm"] + 1e-9:
        raise AssertionError(
            f"fitted error {max_fit_error:.6f} mm exceeds "
            f"budget {cfg['geo.total_error_mm']:.6f} mm"
        )
    outside_workspace = [
        sample.xyz[:2]
        for sample in simulation.samples
        if not profile.workspace.contains_xy(*sample.xyz[:2])
    ]
    if outside_workspace:
        raise AssertionError(
            f"KRL simulation has {len(outside_workspace)} samples outside "
            "the selected profile workspace"
        )
    return {
        "geometry_contours": len(infos),
        "draw_moves": sum(len(stroke.contour.primitives) for stroke in toolpath.strokes),
        "simulation_samples": len(simulation.samples),
        "max_fit_error_mm": max_fit_error,
        "workspace_ok": True,
        "geometry_warnings": list(geometry_report.warnings),
        "simulation_warnings": list(simulation.warnings),
        "krl_characters": len(result.primary_text),
    }


def contour_summary(contours):
    if not contours:
        return {"count": 0, "closed": 0, "bounds_mm": (0.0, 0.0)}
    points = [point for contour in contours for point in contour]
    x_values = [point[0] for point in points]
    y_values = [point[1] for point in points]
    closed = sum(
        len(contour) > 2 and math.dist(contour[0], contour[-1]) <= 0.1
        for contour in contours
    )
    return {
        "count": len(contours),
        "closed": closed,
        "bounds_mm": (max(x_values) - min(x_values), max(y_values) - min(y_values)),
    }


@unittest.skipUnless(HAS_VTRACER, "install the optional vtracer package")
@unittest.skipUnless(raster_available(), "install Pillow, numpy, scipy, scikit-image")
class VTracerBasicComparisonTests(unittest.TestCase):
    def test_basic_fixtures_import_and_generate_parseable_krl(self):
        with tempfile.TemporaryDirectory(prefix="vector2krl-vtracer-") as tmp:
            folder = Path(tmp)
            images = make_basic_images(folder)

            expected_min_contours = {
                "disk": 1,
                "ring": 2,
                "thick_open_stroke": 1,
            }

            for name, image_path in images.items():
                with self.subTest(fixture=name):
                    svg_path = folder / f"{name}-vtracer.svg"
                    trace_with_vtracer(image_path, svg_path)

                    current = load_with_current_tracer(image_path)
                    candidate = load_vtracer_svg(svg_path)

                    self.assertTrue(current.contours, "current tracer returned no contours")
                    self.assertTrue(candidate.contours, "VTracer SVG imported no contours")
                    self.assertGreaterEqual(
                        len(current.contours), expected_min_contours[name]
                    )
                    self.assertGreaterEqual(
                        len(candidate.contours), expected_min_contours[name]
                    )

                    current_summary = contour_summary(current.contours)
                    candidate_summary = contour_summary(candidate.contours)
                    self.assertGreater(current_summary["bounds_mm"][0], 1.0)
                    self.assertGreater(candidate_summary["bounds_mm"][0], 1.0)
                    self.assertGreaterEqual(
                        current_summary["closed"], expected_min_contours[name]
                    )
                    self.assertGreaterEqual(
                        candidate_summary["closed"], expected_min_contours[name]
                    )

                    current_run = run_downstream(current.contours)
                    candidate_run = run_downstream(candidate.contours)
                    self.assertGreater(current_run["draw_moves"], 0)
                    self.assertGreater(candidate_run["draw_moves"], 0)
                    self.assertGreater(current_run["simulation_samples"], 0)
                    self.assertGreater(candidate_run["simulation_samples"], 0)

                    print(
                        f"{name}: current={current_summary}, "
                        f"VTracer={candidate_summary}, "
                        f"KRL chars={current_run['krl_characters']}/"
                        f"{candidate_run['krl_characters']}, "
                        f"fit error={current_run['max_fit_error_mm']:.6f}/"
                        f"{candidate_run['max_fit_error_mm']:.6f} mm, "
                        f"sim samples={current_run['simulation_samples']}/"
                        f"{candidate_run['simulation_samples']}, "
                        f"workspace={current_run['workspace_ok']}/"
                        f"{candidate_run['workspace_ok']}"
                    )


if __name__ == "__main__":
    unittest.main(verbosity=2)
