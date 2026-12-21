"""Prepare the source download. The portable release skips this script."""
from hashlib import sha256
from pathlib import Path
import shutil
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[1]
BACK = ROOT / "backend"
FRONT = ROOT / "frontend"
ENV = BACK / ".venv"
PY = ENV / "Scripts" / "python.exe"
REQ = BACK / "requirements.txt"
STAMP = ENV / ".codelens-requirements"
RELEASE = "https://github.com/Harish0789/CodeLens-AI/releases/latest"


def works(*args):
    try:
        return subprocess.run([PY, *args], cwd=BACK, stdout=subprocess.DEVNULL,
                              stderr=subprocess.DEVNULL, timeout=45).returncode == 0
    except (OSError, subprocess.TimeoutExpired):
        return False


def ready():
    return works("-c", "import uvicorn, pytest, anthropic, app.main") and works("-m", "pip", "check")


def prepare_python():
    if not works("-c", "import sys; sys.exit(sys.version_info < (3, 11))"):
        print("Preparing the project's private Python environment...", flush=True)
        subprocess.run([sys.executable, "-m", "venv", ENV], check=True)
    digest = sha256(REQ.read_bytes()).hexdigest()
    if STAMP.exists() and STAMP.read_bytes() == digest.encode() and ready():
        return
    if not works("-m", "pip", "--version"):
        subprocess.run([PY, "-m", "ensurepip", "--upgrade"], check=True)
    # Only mark a setup complete after pip AND imports have succeeded.
    STAMP.unlink(missing_ok=True)
    print("Installing or repairing Python packages. Slow downloads will retry automatically.", flush=True)
    args = [PY, "-m", "pip", "install", "--disable-pip-version-check", "--timeout", "120",
            "--retries", "5", "-r", REQ]
    subprocess.run(args, check=True)
    if not ready():
        print("Repairing incomplete package files...", flush=True)
        subprocess.run([*args, "--force-reinstall"], check=True)
        if not ready():
            raise RuntimeError("The installed packages failed validation. Extract a fresh copy.")
    STAMP.write_bytes(digest.encode())


def prepare_frontend():
    if (FRONT / "dist" / "index.html").is_file():
        return
    npm = shutil.which("npm.cmd")
    if not npm or not shutil.which("node.exe"):
        raise RuntimeError("The source download needs Node.js 22.12+ with npm to build the interface.")
    print("Building the interface. This step needs internet access.", flush=True)
    subprocess.run([npm, "ci", "--no-fund", "--no-audit", "--fetch-timeout=120000",
                    "--fetch-retries=5"], cwd=FRONT, check=True)
    subprocess.run([npm, "run", "build"], cwd=FRONT, check=True)


if __name__ == "__main__":
    stage = "web interface"
    try:
        prepare_frontend()
        stage = "Python packages"
        prepare_python()
    except (OSError, RuntimeError, subprocess.CalledProcessError) as exc:
        print(f"\nCould not prepare {stage}. {exc}")
        print("Check the internet connection and folder permissions, then run start.bat again.")
        print(f"For offline setup, download CodeLens-AI-Windows-x64.zip from {RELEASE}")
        sys.exit(1)
