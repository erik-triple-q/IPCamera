# Contributing

Thanks for considering a contribution. Bug reports, camera compatibility notes, translations and pull requests are all welcome.

## Development setup

Requirements: Python 3.14+, [`uv`](https://docs.astral.sh/uv/), `ffmpeg` and [`go2rtc`](https://github.com/AlexxIT/go2rtc). On macOS, `scripts/dev.sh` downloads go2rtc into `bin/` if it is not on `PATH`.

```bash
cp .env.example .env
cp cameras.example.yaml cameras.yaml
make install                       # uv sync
make install-yamnet install-yolo   # optional ONNX models into models/
make run                           # go2rtc + uvicorn --reload on :7000
```

You do not need a physical camera to work on most of the code: the test suite uses fakes for go2rtc, FFmpeg and the classifiers.

## Make targets

| Target | Purpose |
| --- | --- |
| `make install` | Install dependencies from `uv.lock`. |
| `make run` | Start go2rtc and the dev server with auto-reload. |
| `make test` | Run the pytest suite. |
| `make lint` | `ruff check` and `mypy`. |
| `make format` | `ruff format` and auto-fixes. |
| `make check` | Lint, type check and tests (what CI runs). |
| `make probe-audio` | Print the audio codec and sample rate of enabled cameras. |
| `make help` | List all targets. |

`scripts/eval_clips.py` evaluates YAMNet and YOLO confidence on recorded clips, which is useful when tuning thresholds.

## Code guidelines

- **Architecture:** Clean Architecture with dependencies pointing inward (`delivery → application → domain`); infrastructure implements the `Protocol`s in `application/ports.py`. See [docs/architecture.md](docs/architecture.md).
- **Domain** code has no I/O. Put validation and state transitions in domain models, not in route handlers.
- **Typing:** type hints on all functions; `mypy` must pass.
- **Style:** `ruff` for linting and formatting.
- **Time:** timezone-aware `datetime` only, stored in UTC; inject the clock instead of calling `datetime.now()` in domain code.
- **Frontend:** plain HTML/CSS/JS in `src/ipcamera/delivery/static/`, no build step. Use semantic HTML and keep it keyboard-accessible.
- **Language:** code, comments and docs in English. UI text is currently Dutch; new UI strings should be added in a way that keeps future translation simple.

## Tests

- Write a failing test first for new behaviour or a bug fix.
- Tests must be fast and deterministic: no network, no real cameras, no `sleep`.
- Use placeholder data in fixtures: documentation IP ranges (`192.0.2.0/24`), generic camera names and fake credentials. **Never commit real IP addresses, hostnames, serial numbers or passwords.**
- Run `make check` before opening a pull request.

## Pull requests

1. Fork and create a branch from `main`.
2. Keep each pull request focused on one change.
3. Use imperative commit messages, for example `Add ONVIF event subscription`.
4. Describe what changed and how you tested it. Mention the camera model if the change is hardware-specific.
5. Update docs and add a line under `[Unreleased]` in [CHANGELOG.md](CHANGELOG.md) for user-visible changes.

## Reporting bugs

Open an issue with:

- What you expected and what happened.
- Version or commit, deployment type (Docker / local) and host OS/architecture.
- Camera brand/model, codec and resolution (the **Info** page shows the detected profile).
- Relevant log lines, **with credentials, IP addresses and hostnames removed.**

Security issues: follow [SECURITY.md](SECURITY.md) instead of opening a public issue.
