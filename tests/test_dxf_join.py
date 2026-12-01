from curve_model import CurvePath, LineCurve
from vector_io import _join_dxf_contours, load, ImportSettings


def join(lines, metadata=None):
    paths = {i: CurvePath((LineCurve(*line),), layer='A', color='black') for i, line in enumerate(lines)}
    return _join_dxf_contours([list(line) for line in lines], metadata or [('black', 'A')] * len(lines), paths)


def test_power_t_is_one_closed_native_contour():
    from pathlib import Path
    from unittest import SkipTest
    source = Path(__file__).resolve().parents[1] / 'Logos' / 'POWER_T.DXF'
    if not source.exists():
        raise SkipTest('Local logo fixture is not distributed')
    result = load(source, ImportSettings(fit_to=(200, 200), close_tolerance=0.5))
    assert len(result.contours) == len(result.native_paths) == 1
    path = result.native_paths[0]
    assert path.closed and path.is_continuous()
    assert len(path.segments) == 14


def test_close_endpoints_join_with_explicit_bridge():
    contours, _, paths = join([((0, 0), (1, 0)), ((1.005, 0), (2, 0))])
    assert len(contours) == 1
    assert len(paths[0].segments) == 3
    assert paths[0].is_continuous()


def test_junction_and_different_layers_remain_separate():
    lines = [((0, 0), (1, 0)), ((1, 0), (2, 0)), ((1, 0), (1, 1))]
    assert len(join(lines)[0]) == 3
    assert len(join(lines[:2], [('black', 'A'), ('black', 'B')])[0]) == 2
    assert len(join([((0, 0), (1, 0)), ((1.02, 0), (2, 0))])[0]) == 2
