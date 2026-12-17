"""Assemble only the signed package inputs, never the working tree or keys."""
import argparse
import json
import os
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent
MODULES = ('main', 'store', 'graph', 'runner', 'processes')
UI = 'ui/aih.flow.ui'


def inputs(target):
    manifest = json.loads((ROOT / 'plugin.json').read_text(encoding='utf-8'))
    if target == 'windows':
        manifest['exec']['argv'][0] = 'python.exe'
        manifest['targets'] = ['win32-arm64', 'win32-x64']
    files = {'plugin.json': (json.dumps(manifest, indent=2) + '\n').encode()}
    for module in MODULES:
        name = f'backend/{module}.py'
        files[name] = (ROOT / name).read_bytes()
        compile(files[name], name, 'exec')
    size = 0
    for name in ('main.js', 'main.css'):
        source = ROOT / 'web' / 'dist' / name
        if not source.is_file() or source.is_symlink():
            raise SystemExit('Build web/dist/main.js and main.css first.')
        size += source.stat().st_size
        if not source.stat().st_size or size > 4 * 1024 * 1024:
            raise SystemExit('Empty UI asset or combined size exceeds 4 MiB.')
        files[f'{UI}/{name}'] = source.read_bytes()
    return files


def assemble(target, output):
    files = inputs(target)
    dest = output.resolve()
    if output.is_symlink() or dest == ROOT or ROOT in (dest, *dest.parents) and (
        dest.relative_to(ROOT).parts[0] in ('web', 'backend', '.git')
    ):
        raise SystemExit('Choose a dedicated output directory.')
    dest.parent.mkdir(parents=True, exist_ok=True)
    # Never include a stale file, local database or signing key in a rebuild.
    if dest.exists():
        for folder in ('', 'backend', 'ui', UI):
            base = dest / folder
            if base.exists():
                for path in base.iterdir():
                    rel = path.relative_to(dest).as_posix()
                    known = rel in files if path.is_file() else rel in ('backend', 'ui', UI)
                    if path.is_symlink() or not known:
                        raise SystemExit('Output contains unrelated entries; use a fresh directory.')
    with tempfile.TemporaryDirectory(dir=dest.parent) as temp:
        for name, data in files.items():
            path = Path(temp) / name
            path.parent.mkdir(exist_ok=True, parents=True)
            path.write_bytes(data)
        if not dest.exists():
            os.replace(temp, dest)
        else:
            for name in reversed(files):
                (dest / name).parent.mkdir(exist_ok=True, parents=True)
                os.replace(Path(temp) / name, dest / name)
    print(f'Flow: {target}, {len(files)} package inputs ready (not signed).')


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--target', choices=('windows', 'macos'),
                        default='windows' if sys.platform == 'win32' else 'macos')
    parser.add_argument('--output', type=Path)
    args = parser.parse_args()
    try:
        assemble(args.target, args.output or ROOT / 'dist' / args.target)
    except (OSError, ValueError, SyntaxError):
        raise SystemExit('Cannot assemble Flow; check inputs and output permissions.') from None
