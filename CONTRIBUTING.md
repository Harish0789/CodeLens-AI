# Contributing to CodeLens AI

Try the [loop exercise](docs/lesson.md) first. A useful first contribution is a small
program that shows a confusing trace, with a test for the value that should appear.

## Verify your setup

Follow [the installation guide](README.md#run-locally). In the project root, activate
the environment with `backend\.venv\Scripts\activate.bat` in Windows Command Prompt
or `. backend/.venv/bin/activate` on macOS and Linux.
On Windows, run `call tools\windows-env.bat` in that same Command Prompt for JDK discovery.

```sh
cd backend
python -m scripts.doctor
python -m pytest tests -q -rs
cd ../frontend
npm ci
npm run build
```

The diagnostic runs a short example for each installed tracer. Each should print 42 and
record at least one step. Use `python -m scripts.doctor --require-all` to require all five.
The test suite skips unavailable toolchains. Include any skips in your pull request.

## Make a change

1. Fork the repo and create a branch for one change.
2. Reproduce the behavior with short, trusted sample code. Keep student records,
   secrets, generated traces and personal files out of your commit.
3. For a tracer change, add a test under `backend/tests` for the output and an intermediate
   state. For an interface change, test light and dark themes and attach a cropped example.
4. Run the checks above and describe the result. Open a pull request with the reason for
   the change and how a reviewer can try it.

Use [GitHub Issues](https://github.com/Harish0789/CodeLens-AI/issues) for ordinary bugs
and requests. Follow [SECURITY.md](SECURITY.md) for sensitive findings.
Only submit material you have permission to distribute under the MIT license.

## Refresh the example catalog

After editing `backend/app/data/samples.py`, run `python -m scripts.export_examples` from
`backend` and commit the generated `frontend/src/examples.json`. Rebuild the frontend.
The catalog tests compare all entries with the API and check the reference outputs.

## Build the portable release

Use a clean checkout, Windows x64, Python 3.13 and Node 24. Run these PowerShell commands
from the repository root. The packager checks the embedded runtime and the 23 Python wheel
hashes before writing the archive. Review the pinned versions and hashes when upgrading.

```powershell
npm.cmd --prefix frontend ci
npm.cmd --prefix frontend run build
node --test frontend/tests/updates.test.js
python -m pip download --only-binary=:all: --require-hashes -r tools/windows-runtime.txt -d build/win-wheels
Invoke-WebRequest https://www.python.org/ftp/python/3.13.17/python-3.13.17-embed-amd64.zip -OutFile build/python-3.13.17-embed-amd64.zip
python tools/build_windows.py
python -m zipfile -e build/CodeLens-AI-Windows-x64.zip build/smoke
.\build\smoke\CodeLens-AI\start.bat --check
```

Publish the tested archive under the exact name `CodeLens-AI-Windows-x64.zip` on a stable
GitHub release tagged `vMAJOR.MINOR.PATCH`. Keep the backend and frontend versions in sync.
