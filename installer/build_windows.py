"""Build a per-user Windows installer using this interpreter and its packages.

Run from an environment containing all of requirements.txt. Python itself and
its installed dependency licenses are included. Build only from a trusted venv.
"""
from pathlib import Path
import argparse
import hashlib
import importlib
import shutil
import subprocess
import sys
import tempfile
import tomllib
import zipfile

ROOT = Path(__file__).resolve().parents[1]
CSC = Path(r"C:\Windows\Microsoft.NET\Framework64\v4.0.30319\csc.exe")


def ignored(directory, names):
    result = {name for name in names if name == '__pycache__' or name.endswith(('.pyc', '.pyo', '.whl')) or name in {'test', 'tests'}}
    if Path(directory) == Path(sys.base_prefix) / 'Lib':
        result.add('site-packages')
    return result


def compile_exe(output, source, extra=()):
    subprocess.run([str(CSC), '/nologo', '/target:winexe', '/optimize+', f'/out:{output}',
                    '/r:System.Windows.Forms.dll', '/r:System.IO.Compression.dll',
                    '/r:System.IO.Compression.FileSystem.dll', '/r:Microsoft.CSharp.dll',
                    *extra, str(source)], check=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--allow-current-runtime', action='store_true',
                        help='Permit a trusted, self-contained Python runtime instead of a venv')
    parser.add_argument('--output', type=Path, help='Installer path (default: dist/Vector2KRL-VERSION-Windows-Setup.exe)')
    args = parser.parse_args()
    if sys.platform != 'win32' or not CSC.exists():
        raise RuntimeError('Windows and the .NET Framework C# compiler are required')
    if sys.version_info[:2] != (3, 13):
        raise RuntimeError('This build currently requires Python 3.13')
    for name in ('tkinter', 'shapely', 'ezdxf', 'fitz', 'PIL', 'numpy', 'scipy', 'skimage', 'fontTools', 'pytesseract'):
        importlib.import_module(name)
    meta = tomllib.loads((ROOT / 'pyproject.toml').read_text(encoding='utf-8'))
    version = meta['project']['version']
    base = Path(sys.base_prefix)
    site = Path(sys.prefix) / 'Lib' / 'site-packages'
    if not site.is_dir() or (sys.prefix == sys.base_prefix and not args.allow_current_runtime):
        raise RuntimeError('Use a dedicated virtual environment, or explicitly allow a trusted self-contained runtime')
    out = ROOT / 'dist'
    out.mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(prefix='vector2krl-build-') as temp:
        stage = Path(temp) / 'payload'
        runtime = stage / 'runtime'
        runtime.mkdir(parents=True)
        for item in ('python.exe', 'pythonw.exe', 'python3.dll', 'python313.dll', 'vcruntime140.dll', 'vcruntime140_1.dll', 'LICENSE.txt'):
            shutil.copy2(base / item, runtime / item)
        for folder in ('DLLs', 'Lib', 'tcl'):
            shutil.copytree(base / folder, runtime / folder, ignore=ignored)
        shutil.copytree(site, runtime / 'Lib' / 'site-packages', dirs_exist_ok=True, ignore=ignored)
        app = stage / 'app'
        app.mkdir()
        for module in meta['tool']['setuptools']['py-modules']:
            shutil.copy2(ROOT / (module + '.py'), app)
        samples = app / 'vector2krl_samples'
        samples.mkdir()
        for item in ('__init__.py', 'tennessee-power-t.svg', 'ut-applied-engineering.svg',
                     'motion-lab.svg', 'ace.png'):
            shutil.copy2(ROOT / 'vector2krl_samples' / item, samples / item)
        for item in ('app_launcher.pyw', 'LICENSE', 'README.md'):
            shutil.copy2(ROOT / item, app)
        (app / 'docs').mkdir()
        for doc in ('USER_GUIDE.md', 'DISTRIBUTION.md'):
            shutil.copy2(ROOT / 'docs' / doc, app / 'docs')
        compile_exe(stage / 'Uninstall.exe', ROOT / 'installer' / 'Uninstall.cs')
        paths = sorted(p for p in stage.rglob('*') if p.is_file() and p.name != 'Uninstall.exe')
        (stage / 'installed-files.txt').write_text(''.join(p.relative_to(stage).as_posix() + '\n' for p in paths), encoding='utf-8')
        payload = Path(temp) / 'payload.zip'
        with zipfile.ZipFile(payload, 'w', zipfile.ZIP_DEFLATED, compresslevel=6) as z:
            for path in sorted(stage.rglob('*')):
                if path.is_file():
                    z.write(path, path.relative_to(stage).as_posix())
        setup = args.output.resolve() if args.output else out / f'Vector2KRL-{version}-Windows-Setup.exe'
        if setup.suffix.lower() != '.exe':
            raise ValueError('Installer output must use the .exe extension')
        setup.parent.mkdir(parents=True, exist_ok=True)
        built_setup = Path(temp) / 'setup.exe'
        compile_exe(built_setup, ROOT / 'installer' / 'Setup.cs', [f'/resource:{payload},payload.zip'])
        shutil.copy2(built_setup, setup)
    digest = hashlib.sha256(setup.read_bytes()).hexdigest()
    setup.with_suffix(setup.suffix + '.sha256').write_text(f'{digest}  {setup.name}\n', encoding='ascii')
    print(f'Created {setup}\nSHA-256: {digest}\nSize: {setup.stat().st_size / 1048576:.1f} MiB')


if __name__ == '__main__':
    main()
