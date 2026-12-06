"""Build a static SWAG site ZIP from the same frontend used by the backend.

Run: python3 swag/package.py /absolute/output/canalwatch-swag-1.3.0.zip
Only Python's standard library is required. This does not contact a server.
"""

from __future__ import annotations

import argparse
from pathlib import Path
from zipfile import ZIP_DEFLATED, ZipFile, ZipInfo

PROJECT = Path(__file__).resolve().parents[1]
VERSION = "1.3.0"


def build(output: Path) -> int:
    root = f"canalwatch-swag-{VERSION}"
    sources: list[tuple[Path, str]] = [
        (PROJECT / "swag/README.md", f"{root}/README.md"),
        (PROJECT / "UPGRADE-1.3.0.md", f"{root}/UPGRADE-1.3.0.md"),
        (PROJECT / "LICENSE", f"{root}/LICENSE"),
        (
            PROJECT / "swag/canalwatch.subdomain.conf.sample",
            f"{root}/nginx/proxy-confs/canalwatch.subdomain.conf.sample",
        ),
    ]
    static = PROJECT / "canalwatch/static"
    for path in sorted(static.rglob("*")):
        if not path.is_file() or path.is_symlink():
            continue
        relative = path.relative_to(static).as_posix()
        destination = "index.html" if relative == "index.html" else f"static/{relative}"
        sources.append((path, f"{root}/www/canalwatch/{destination}"))

    output.parent.mkdir(parents=True, exist_ok=True)
    with ZipFile(output, "w", compression=ZIP_DEFLATED, compresslevel=9) as archive:
        for source, destination in sources:
            entry = ZipInfo(destination)
            entry.compress_type = ZIP_DEFLATED
            entry.external_attr = 0o100644 << 16
            archive.writestr(entry, source.read_bytes())
    return len(sources)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    count = build(args.output)
    print(f"Wrote {count} files to {args.output.resolve()}")
