# audiobook-watchlist

[![CI](https://github.com/FirstSanny/audiobook-watchlist/actions/workflows/ci.yml/badge.svg?branch=main)](https://github.com/FirstSanny/audiobook-watchlist/actions/workflows/ci.yml)
[![License: MIT](https://img.shields.io/badge/license-MIT-blue.svg)](LICENSE)

A small self-hosted web app that watches the Audible catalogue for new releases by
author, narrator or series, matches them against an Audiobookshelf library, and
coordinates who buys which title before a release. Login is via OpenID Connect;
signed-in users are recorded locally with a role (`admin` or `user`).

It does not download anything. It reports new titles and tracks the path from
`new` to `reserved` to `bought` to `present` in Audiobookshelf.

## Highlights

- Per-user watchlists for authors, narrators and series, scanned once a day
  through the unofficial Audible catalogue JSON API (language and ASIN filters
  applied client-side).
- Audiobookshelf matching by ASIN (with title/author fallback), "In
  Audiobookshelf" and preorder badges on cover grids, and "Now available"
  notifications when a preorder is released.
- Double-buy protection: reserve a title, release the reservation, mark it as
  bought; status (reserved/bought/present/ignored) is shared per title across
  users.
- Discover with category browsing, live catalogue search and optional
  AI recommendations (OpenAI-compatible LLM endpoint) plus a per-user ignore list
  for titles, authors and series.
- One HTML digest mail (plain-text fallback) plus optional ntfy push for new,
  now-available and arrived titles; error mail after repeated scan failures.
- Dark, Audible-style server-rendered UI, installable progressive web app,
  English/German UI, per-user language and audiobook-language settings.

## Quick start

The repository ships a [docker-compose.yml](docker-compose.yml) example:

```bash
cp .env.example .env
# edit .env: at least PUBLIC_URL, SECRET_KEY and the OIDC settings
docker compose up -d
```

Images are published to GitHub Container Registry:

- `ghcr.io/firstsanny/audiobook-watchlist:latest` — latest release
- `ghcr.io/firstsanny/audiobook-watchlist:edge` — build from `main`
- `ghcr.io/firstsanny/audiobook-watchlist:X.Y.Z` — release tag

Images run as an unprivileged user (`uid 10001`) and listen on port 8000. The
example compose file uses a named volume for `/data`; if you bind-mount a host
directory instead, make sure that uid can write to it. Put the app behind an
HTTPS reverse proxy and set `PUBLIC_URL` to the external base URL; the app trusts
`X-Forwarded-*` headers from the proxy, so terminate TLS only at the proxy.

## Documentation

| Page | Contents |
|---|---|
| [Features](docs/features.md) | Watches, Audiobookshelf matching, Discover, recommendations, notifications, ignore list |
| [Using the app](docs/usage.md) | Pages, actions, routes and request flow, progressive web app |
| [Configuration](docs/configuration.md) | Environment variables, admin and user settings, roles, languages |
| [OIDC setup](docs/oidc.md) | OIDC client configuration, listening-history identity mapping |
| [Scan operation](docs/scanning.md) | Scheduler and cron, scan steps, matching rules, digest and failure handling |
| [Development](docs/development.md) | Local setup, tests, CI and container images |

## License

MIT — see [LICENSE](LICENSE).
