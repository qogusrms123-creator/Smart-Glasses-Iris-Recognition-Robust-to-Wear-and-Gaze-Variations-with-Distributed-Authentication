"""Build a portable source/manifest bundle. Does not upload or include images/venv/checkpoints."""
import argparse
import hashlib
import zipfile
from pathlib import Path


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", default="outputs/iris-ai-cloud.zip")
    args = parser.parse_args()
    root = Path(__file__).resolve().parents[1]
    output = (root / args.output).resolve()
    output.parent.mkdir(parents=True, exist_ok=True)
    files = [root / "pyproject.toml", root / "README.md", root / ".gitignore"]
    local_lock = root / "requirements-local-cpu-lock.txt"
    if local_lock.is_file():
        files.append(local_lock)
    for directory, extensions in (("src", {".py"}), ("configs", {".yaml"}),
                                  ("scripts", {".py", ".sh"}), ("tests", {".py"})):
        files += [p for p in (root / directory).rglob("*") if p.suffix in extensions and p.is_file()]
    for name in ("manifest.csv", "label_mapping.json", "audit.json"):
        path = root / "manifests" / name
        if not path.is_file():
            raise FileNotFoundError(f"Prepare the dataset before packaging: {path}")
        files.append(path)
    with zipfile.ZipFile(output, "w", compression=zipfile.ZIP_DEFLATED) as archive:
        for path in sorted(files):
            archive.write(path, "ai/" + path.relative_to(root).as_posix())
    digest = hashlib.sha256(output.read_bytes()).hexdigest()
    print(f"Archive: {output}\nFiles: {len(files)}\nSHA256: {digest}")
    print("Transfer IRIS_archive separately and place it beside the ai directory.")


if __name__ == "__main__":
    main()
