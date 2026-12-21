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
