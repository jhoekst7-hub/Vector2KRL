"""Smoke-test an assembled site and its packaged Python modules locally."""

from __future__ import annotations

import functools
import http.server
import json
import subprocess
import sys
import threading
import urllib.request
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
SITE = Path(sys.argv[1]).resolve() if len(sys.argv) > 1 else ROOT / "dist" / "web"


class PagesHandler(http.server.SimpleHTTPRequestHandler):
    """Serve a built site under the project's Pages subpath."""

    def do_GET(self):
        prefix = "/Vector2KRL/"
        if not self.path.startswith(prefix):
            self.send_error(404)
            return
        self.path = "/" + self.path[len(prefix):]
        super().do_GET()

    def log_message(self, format, *args):
        pass


def main() -> None:
    names = json.loads((SITE / "engine" / "manifest.json").read_text(encoding="utf-8"))
    bundle = json.loads((SITE / "engine" / "bundle.json").read_text(encoding="utf-8"))
    if bundle["bridge"] != (SITE / "bridge.py").read_bytes().decode("utf-8"):
        raise AssertionError("Bundled bridge does not match the packaged bridge")
    if bundle["motion_preset"] != json.loads((SITE / "lite-settings.json").read_text(encoding="utf-8")):
        raise AssertionError("Bundled motion preset does not match the packaged preset")
    if set(bundle["modules"]) != set(names):
        raise AssertionError("Bundled engine module list differs from the manifest")
    for name in names:
        if bundle["modules"][name] != (SITE / "engine" / name).read_bytes().decode("utf-8"):
            raise AssertionError(f"Bundled engine module differs from {name}")
    handler = functools.partial(PagesHandler, directory=str(SITE))
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    try:
        base = f"http://127.0.0.1:{server.server_port}/Vector2KRL/"
        paths = ["index.html", "app.js", "styles.css", "worker.js", "bridge.py", "lite-settings.json", "engine/manifest.json", "engine/bundle.json"]
        paths.extend(f"samples/{name}" for name in
                     ("tennessee-power-t.svg", "ut-applied-engineering.svg", "motion-lab.svg"))
        paths.extend(f"engine/{name}" for name in names)
        for path in paths:
            with opener.open(base + path, timeout=10) as response:
                if response.read() != (SITE / path).read_bytes():
                    raise AssertionError(f"Unexpected response for {path}")
        for path, version in (("app.js", 4), ("styles.css", 3), ("worker.js", 3), ("engine/bundle.json", 3)):
            with opener.open(base + path + f"?v={version}", timeout=10) as response:
                if response.read() != (SITE / path).read_bytes():
                    raise AssertionError(f"Unexpected versioned response for {path}")
        print(f"HTTP subpath: {len(paths)} assets served correctly")
    finally:
        server.shutdown()
        server.server_close()
        thread.join()

    # -I removes the repository root and PYTHONPATH from sys.path; -S excludes
    # installed extras that are not bundled in the browser runtime.
    check = r'''
import sys
from pathlib import Path
site = Path(sys.argv[1])
sys.path[:0] = [str(site), str(site / "engine")]
import bridge
svg = '<svg xmlns="http://www.w3.org/2000/svg" width="100mm" height="50mm" viewBox="0 0 100 50"><rect x="1" y="2" width="20" height="10"/><path d="M1 2 L30 40"/></svg>'
for action in ("inspect", "generate"):
    result = bridge.run({"action": action, "svg": svg})
    assert result.get("ok"), result
    assert result["artwork"]["contour_count"] == 2, result
    if action == "generate":
        assert result["files"] and result["strokes"] and result["moves"], result
for name in ("vector_io", "geometry_engine", "toolpath_engine", "export_engine"):
    assert Path(sys.modules[name].__file__).resolve().parent == site / "engine", name
print("Isolated package: SVG import and KRL generation passed")
'''
    subprocess.run([sys.executable, "-I", "-S", "-B", "-c", check, str(SITE)], check=True)


if __name__ == "__main__":
    main()
