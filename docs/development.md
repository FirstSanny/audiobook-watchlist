# Development

Python 3.13 is required.

```bash
python3.13 -m venv .venv
. .venv/bin/activate
pip install -e ".[dev]"
ruff check .
ruff format --check .
pytest
```

Tests run without network access: Audible JSON fixtures cover filtering and
parsing, HTTP clients use `httpx.MockTransport`, and SMTP uses a fake server.
Mails are rendered from `app/templates/mail/` (`_layout.html`, `digest.html`,
`problem.html`) with table-based layouts and inline CSS so they hold up in mail
clients; cover images use the stored Audible cover URL and fall back to an
initial tile when a title has no cover.

To run the app locally, create a `.env`, export it, and start
`uvicorn app.main:create_app --factory --reload`; set `SESSION_COOKIE_SECURE=false`
and use `http://localhost:8000` until a TLS proxy is in front.

## CI and container images

CI (`.github/workflows/ci.yml`) runs ruff, pytest and a Docker build. A push to
`main` publishes the `edge` image; a tag like `v0.1.0` publishes `0.1.0` and
`latest`. Images are published to `ghcr.io/firstsanny/audiobook-watchlist`, run
as `uid 10001` and listen on port 8000. The Dockerfile copies `README.md` and
`pyproject.toml` for the package metadata.
