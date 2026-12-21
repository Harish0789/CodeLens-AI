"""Build the Windows x64 portable archive from a clean checkout and a fresh Vite build."""
import argparse
from hashlib import sha256
from pathlib import Path, PurePosixPath
import subprocess
from zipfile import ZipFile, ZIP_DEFLATED

ROOT = Path(__file__).resolve().parents[1]
PYTHON = "python-3.13.17-embed-amd64.zip"
DIGEST = "9e35319bffedab8b36ad44d8f377cb4f1733bcec257a0b6d04d94f01486ddb38"
FILES = """start.bat dev.bat tools/windows-env.bat backend/launch_windows.py backend/.env.example
LICENSE README.md SECURITY.md CHANGELOG.md CONTRIBUTING.md docs/lesson.md docs/screenshots/loop.png
docs/ARCHITECTURE.md datasets/README.md""".split()


def inputs(folder):
    runtime = folder / PYTHON
    if sha256(runtime.read_bytes()).hexdigest() != DIGEST:
        raise ValueError("Invalid Python runtime checksum")
    wheels = {sha256(p.read_bytes()).hexdigest(): p for p in (folder / "win-wheels").glob("*.whl")}
    for line in (ROOT / "tools/windows-runtime.txt").read_text().splitlines():
        if not line or line.startswith("#"):
            continue
        package, digest = line.split(" --hash=sha256:")
        if digest not in wheels:
            raise ValueError(f"Missing or incorrect wheel for {package}")
        yield wheels[digest], "runtime/packages/"
    yield runtime, "runtime/"


def build(folder, output):
    dist = ROOT / "frontend/dist"
    for file in ("index.html", "THIRD-PARTY.md"):
        if not (dist / file).is_file():
            raise ValueError("Build the frontend first")
    tracked = subprocess.check_output(["git", "ls-files", "backend/app"], cwd=ROOT, text=True)
    source = [name for name in tracked.splitlines() if name.endswith((".py", ".mjs", ".java"))]
    archives = list(inputs(folder))
    output.parent.mkdir(parents=True, exist_ok=True)
    with ZipFile(output, "w", ZIP_DEFLATED) as out:
        def add(name, data):
            if ".." in PurePosixPath(name).parts or name.startswith("/") or "\\" in name:
                raise ValueError(name)
            if name.endswith(".bat"):
                data = data.replace(b"\r\n", b"\n").replace(b"\n", b"\r\n")
            out.writestr("CodeLens-AI/" + name, data)

        for name in FILES + source:
            add(name, (ROOT / name).read_bytes())
        add("START-HERE.txt", (ROOT / "tools/START-HERE.txt").read_bytes())
        for path in sorted(dist.rglob("*")):
            if path.is_file() and path.suffix in (".html", ".js", ".css", ".svg", ".ttf", ".woff2", ".md", ".wasm"):
                add(path.relative_to(ROOT).as_posix(), path.read_bytes())
        for archive, prefix in archives:
            with ZipFile(archive) as z:
                for member in z.infolist():
                    if member.is_dir():
                        continue
                    if ".data/" in member.filename:
                        raise ValueError("Only flat runtime wheels are supported")
                    data = z.read(member)
                    if member.filename == "python313._pth":
                        data = b"python313.zip\r\n.\r\npackages\r\n"
                    add(prefix + member.filename, data)
    print(output, output.stat().st_size, sha256(output.read_bytes()).hexdigest())


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--inputs", type=Path, default=Path("build"))
    parser.add_argument("--output", type=Path, default=Path("build/CodeLens-AI-Windows-x64.zip"))
    args = parser.parse_args()
    build(args.inputs, args.output)
