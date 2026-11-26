"""Compare local ARW preview bytes with the existing Crush Catalog extractor.

Byte equality matters because the HTTP fallback must satisfy the same receipt.
This check is independent of model inference and does not modify source files.
"""

import argparse
import json
import shutil
import subprocess
import tempfile
from pathlib import Path

from wild_catalog.conversion.sony_preview import extract_sony_preview

LUA_SCRIPT = """
local module = assert(loadfile(arg[1]))()
local preview, reason = module.extract(arg[2])
if not preview then
    io.stderr:write(reason or 'unknown')
    os.exit(2)
end
io.write(preview.bytes)
"""


def baseline_files(directory: Path) -> list[Path]:
    report = json.loads((directory / "crush-preview-validation-v3.json").read_text())
    names = {frame["filename"] for frame in report["frames"]}
    matches = {}
    with (directory / "frozen/catalog-photos.jsonl").open() as source:
        for line in source:
            row = json.loads(line)
            if row["filename"] in names and row["master_id"] is None:
                matches.setdefault(row["filename"], []).append(Path(row["source_path"]))
    if set(matches) != names or any(len(paths) != 1 for paths in matches.values()):
        raise SystemExit("Missing or ambiguous frozen source filenames.")
    return [matches[name][0] for name in sorted(names)]


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("files", nargs="*", type=Path)
    parser.add_argument("--baseline-dir", type=Path)
    parser.add_argument(
        "--module", type=Path,
        default=Path(__file__).resolve().parents[2] / "crush-catalog"
        / "crush-catalog.lrplugin/Core/RawPreview.lua",
    )
    parser.add_argument("--lua", default=shutil.which("luajit") or "/opt/homebrew/bin/luajit")
    args = parser.parse_args()
    files = list(args.files)
    if args.baseline_dir is not None:
        files.extend(baseline_files(args.baseline_dir))
    if not files:
        parser.error("Supply RAW files or a baseline directory.")
    if not args.module.is_file():
        parser.error("Crush Catalog preview module is unavailable.")
    matches = 0
    declined = 0
    mismatches = 0
    with tempfile.TemporaryDirectory() as directory:
        helper = Path(directory) / "extract.lua"
        helper.write_text(LUA_SCRIPT)
        for path in files:
            try:
                with path.open("rb") as stream:
                    size = stream.seek(0, 2)
                    actual = extract_sony_preview(stream, size)
                reference = subprocess.run(
                    [args.lua, str(helper), str(args.module), str(path)],
                    capture_output=True, timeout=30, check=True,
                ).stdout
                if actual == reference:
                    matches += 1
                else:
                    mismatches += 1
                    print(f"{path.name}: encoded preview mismatch", flush=True)
            except Exception as exc:
                declined += 1
                print(f"{path.name}: {type(exc).__name__}", flush=True)
    print(json.dumps({
        "total": len(files), "byte_match": matches,
        "declined": declined, "mismatches": mismatches,
    }, indent=2))
    if declined or mismatches:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
