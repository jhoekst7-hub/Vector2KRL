# Vector2KRL Lite deployment

The Lite site is a static application: the browser downloads Pyodide and the
Python conversion modules, then processes the SVG locally. Artwork is not
uploaded by the application. An internet connection is required to download
the site and the Pyodide runtime on first use.
The artwork selector includes the Tennessee Power T, Applied Engineering
challenge coin, and Motion Lab logo. The raster ACE logo is available in the
desktop application.

## Build and preview locally

From the repository root, run with Python 3.10 or newer:

```sh
python scripts/build_web.py --out dist/Vector2KRL
python scripts/check_web_build.py dist/Vector2KRL
python -m http.server 8000 --directory dist
```

Open `http://localhost:8000/Vector2KRL/`. This checks the same subpath used by
the project site. The build also accepts its default output, `dist/web`.
It only replaces directories it created itself. The explicit source module
list is `scripts/web_engine_manifest.json`; update it when the browser bridge
or the desktop engine gains a local import. The build copies it to
`engine/manifest.json`, copies those modules to `engine/`, and bundles the
modules and bridge into `engine/bundle.json` for faster browser startup.
The browser loads NumPy and Shapely to accelerate geometry checks, and falls
back to the standard-library implementation if those packages cannot load.

## Publisher-controlled robot settings

The Lite site uses the values in `web/lite-settings.json` for every generated
job. The page displays the preset speeds, HOME, tool orientation, and payload,
but visitors cannot edit them in the form. They can still enter their tool and
base numbers, heights, and artwork placement and rotation. The initial preset
matches the saved desktop profile selected when this site was configured.

To change the preset, edit `web/lite-settings.json` in the repository and push
the reviewed change to `main`; GitHub Actions validates and deploys it. The
important fields are `travel_speed_pct` (axis travel speed limit),
`axis_acceleration_pct`, and `draw_speed_ms`, `plunge_speed_ms`, and
`retract_speed_ms` (Cartesian speeds in m/s). The remaining fields control the
Cartesian acceleration and motion limits, blending, advance run, HOME axis
angles (`home_a1` through `home_a6`, in degrees), drawing tool orientation
(`orientation_a`/`b`/`c`, in degrees), and payload (`payload_kg`). Lift
speed is the lower of 40% and the travel speed limit. Review the generated KRL
after changes and test it in the correct KUKA simulator.

Artwork rotation is counterclockwise around the artwork center, followed by
placing the selected point of its rotated bounds at the requested offsets.
Width and height describe the unrotated artwork so rotating does not resize it.
Do not run a program when its preset HOME, orientation, or payload does not
match the cell.

The application runs on the visitor's computer. These settings lock the normal
website workflow; they cannot prevent someone from modifying a local copy or
the generated KRL.

## GitHub Pages

1. In repository **Settings > Pages**, select **GitHub Actions** as the source.
2. Commit and push the reviewed changes to `main`. The workflow builds and
   publishes the site after its checks pass. It can also be run manually under
   **Actions > Build and deploy Lite to GitHub Pages**.
3. Check the build and deploy jobs, then open
   `https://jhoekst7-hub.github.io/Vector2KRL/` and repeat the smoke test.

The `github-pages` environment may require repository administrator setup or
approval. GitHub Pages is publicly accessible after deployment. The built
artifact contains the Lite assets and listed engine modules, not the desktop
installer or repository's full contents. External dependencies are fetched
from their configured CDN; they are not an artwork processing service.

Review every generated program and validate it in a matching KUKA simulator
before physical operation.
