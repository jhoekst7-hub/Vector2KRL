"""Build a clean Windows source distribution from the declared runtime modules.

Run with Python 3.11+ from any directory: python build_release.py
The resulting ZIP requires Python and an internet connection on first launch.
"""
from pathlib import Path
import hashlib
import tomllib
import zipfile

ROOT = Path(__file__).resolve().parent


def main():
    metadata = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    version = metadata["project"]["version"]
    modules = metadata["tool"]["setuptools"]["py-modules"]
    files = [f"{name}.py" for name in modules] + [
        "app_launcher.pyw", "launch.bat", "requirements.txt", "pyproject.toml",
        "README.md", "LICENSE", "docs/USER_GUIDE.md", "docs/DISTRIBUTION.md",
        "vector2krl_samples/__init__.py", "vector2krl_samples/tennessee-power-t.svg",
        "vector2krl_samples/ut-applied-engineering.svg", "vector2krl_samples/motion-lab.svg",
        "vector2krl_samples/ace.png",
    ]
    if len(files) != len(set(files)):
        raise ValueError("Duplicate release file")
    missing = [name for name in files if not (ROOT / name).is_file()]
    if missing:
        raise FileNotFoundError(f"Missing release files: {missing}")
    output = ROOT / "dist"
    output.mkdir(exist_ok=True)
    archive = output / f"Vector2KRL-{version}-Windows-source.zip"
    with zipfile.ZipFile(archive, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=6) as package:
        for name in sorted(files):
            package.write(ROOT / name, f"Vector2KRL/{name}")
    digest = hashlib.sha256(archive.read_bytes()).hexdigest()
    checksum = archive.with_suffix(archive.suffix + ".sha256")
    checksum.write_text(f"{digest}  {archive.name}\n", encoding="ascii")
    print(f"Created {archive}\nSHA-256: {digest}\nFiles: {len(files)}")


if __name__ == "__main__":
    main()
