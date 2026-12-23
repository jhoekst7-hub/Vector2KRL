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
`engine/manifest.json`, copies those modules to `engine/`, and copies the
browser bridge to `bridge.py`. It does not change the desktop application.

## GitHub Pages

After the owner approves making the site public:

1. Commit and push the reviewed changes to `main`.
2. In repository **Settings > Pages**, select **GitHub Actions** as the source.
3. Under **Actions**, run **Build and deploy Lite to GitHub Pages** on `main`.
4. Check the build and deploy jobs, then open
   `https://jhoekst7-hub.github.io/Vector2KRL/` and repeat the smoke test.

The workflow is manually triggered so a normal push cannot publish the site.
The `github-pages` environment may require repository administrator setup or
approval. GitHub Pages is publicly accessible after deployment. The built
artifact contains the Lite assets and listed engine modules, not the desktop
installer or repository's full contents. External dependencies are fetched
from their configured CDN; they are not an artwork processing service.

Review every generated program and validate it in a matching KUKA simulator
before physical operation.
