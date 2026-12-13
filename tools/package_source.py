"""Export repository source without application data or downloaded dependencies."""
import argparse
from pathlib import Path
import zipfile

ROOT = Path(__file__).resolve().parents[1]
EXCLUDED = {'.git', '.venv', 'venv', 'work', 'dist', 'build', 'data', 'downloads',
            'printer downloads', 'engines', 'vendor-source', '__pycache__', '.pytest_cache'}
SUFFIXES = {'.py', '.md', '.txt', '.json', '.yml', '.yaml', '.toml', '.ini', '.cfg', '.png', '.ico'}
NAMES = {'LICENSE', 'NOTICE', '.gitignore', '.gitattributes', '.editorconfig'}


def source_files(root=ROOT):
    root = Path(root)
    for path in sorted(root.rglob('*')):
        relative = path.relative_to(root)
        if path.is_symlink() or any(part.lower() in EXCLUDED for part in relative.parts):
            continue
        if path.is_file() and (path.suffix.lower() in SUFFIXES or path.name in NAMES):
            if path.name == 'settings.json' or path.name.startswith('.env'):
                continue
            yield path


def package_source(destination, root=ROOT):
    root = Path(root); destination = Path(destination)
    destination.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(destination, 'x', zipfile.ZIP_DEFLATED) as archive:
        for path in source_files(root):
            archive.write(path, Path('ResinLink')/path.relative_to(root))
    return destination


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('destination', type=Path)
    args = parser.parse_args()
    print(package_source(args.destination))
