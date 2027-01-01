# Configuration

All settings come from environment variables. Copy [`.env.example`](../.env.example)
and adjust it. Settings saved on the admin `/settings` page are stored in the
`meta` table as `setting.<field>` and take precedence over environment variables
for the UI, default watch values, scans, mail and push.

## Environment variables

| Variable | Default | Required | Description |
|---|---|---|---|
| `PUBLIC_URL` | `http://localhost:8000` | yes in practice | External base URL without trailing slash. Used for links in mails and the OIDC callback. |
| `SECRET_KEY` | — | yes | Signs the session cookie. At least 16 characters; use a long random value. |
| `DATABASE_PATH` | `/data/watchlist.db` | no | SQLite database file (WAL mode). Parent directory is created. |
| `AUDIBLE_REGION` | `de` | no | Default marketplace region for new watches. Maps to `api.audible.<domain>` (for example `de` → `audible.de`, `us` → `audible.com`). |
| `AUDIBLE_LANGUAGES` | `german,english` | no | Default comma-separated language filter for new watches. Matches the catalogue's `language` value case-insensitively. |
| `AUDIBLE_MAX_PAGES` | `4` | no | Maximum pages of 50 catalogue products fetched per watch and scan. |
| `AUDIBLE_TIMEOUT` | `15.0` | no | HTTP timeout in seconds for Audible requests. |
| `AUDIBLE_RETRY_BACKOFF` | `1.0` | no | Base seconds for exponential backoff; up to 3 attempts for network errors, 429 and 5xx. |
| `CATALOG_CACHE_SECONDS` | `900` | no | In-memory TTL in seconds for live catalogue lookups (New on Audible, Discover, author/narrator/series pages and catalogue title details). Set to `0` to disable caching. |
| `ABS_BASE_URL` | empty | no | Audiobookshelf base URL used by the app for API calls, for example `http://audiobookshelf:80` inside Docker or `https://audiobookshelf.example.com`. Matching is disabled unless both this and `ABS_API_KEY` are set. |
| `ABS_PUBLIC_URL` | empty | no | Browser-facing Audiobookshelf URL used for "Open in Audiobookshelf" links, for example `https://books.example.com`. Falls back to `ABS_BASE_URL` when empty. Set this when `ABS_BASE_URL` is an internal Docker address. |
| `ABS_API_KEY` | empty | no | Audiobookshelf API key with read access to the library. |
| `ABS_LIBRARY` | empty | no | Library name or id. Empty selects the first book library returned by `/api/libraries`. |
| `SMTP_HOST` | empty | no | SMTP host. Mail is disabled unless this, `SMTP_FROM` and `MAIL_TO` are set. |
| `SMTP_PORT` | `587` | no | SMTP port. Port 465 uses implicit TLS; all other ports use STARTTLS. |
| `SMTP_USER` | empty | no | SMTP username; login is skipped when empty. |
| `SMTP_PASSWORD` | empty | no | SMTP password. |
| `SMTP_FROM` | empty | no | Sender address for digests and error mails. |
| `MAIL_TO` | empty | no | Comma-separated recipient addresses. |
| `SMTP_TIMEOUT` | `20.0` | no | SMTP timeout in seconds. |
| `OIDC_ISSUER` | empty | yes for login | OIDC issuer URL. Discovery is read from `<issuer>/.well-known/openid-configuration`. |
| `OIDC_CLIENT_ID` | empty | yes for login | OIDC client id. |
| `OIDC_CLIENT_SECRET` | empty | yes for login | OIDC client secret (confidential client, Authorization Code flow). |
| `OIDC_SCOPES` | `openid profile email` | no | Requested scopes. |
| `OIDC_USERNAME_CLAIM` | `preferred_username` | no | Claim used as display name. Login fails if it is missing. |
| `SESSION_COOKIE_SECURE` | `true` | no | Adds the `Secure` attribute to the session cookie. Set to `false` only for plain-HTTP local development. |
| `SESSION_MAX_AGE` | `604800` | no | Session lifetime in seconds. |
| `SCAN_ENABLED` | `false` | no | Starts the in-process daily scheduler. The example compose file sets it to `true`. |
| `SCAN_TIME` | `06:30` | no | Daily scan time as `HH:MM` (24-hour). |
| `SCAN_TIMEZONE` | `UTC` | no | IANA timezone for `SCAN_TIME`, for example `Europe/Berlin`. |
| `FAILURE_ALERT_AFTER` | `3` | no | Consecutive failures before an error email is sent. |
| `ADMIN_USERS` | empty | no | Comma-separated usernames (case-insensitive) that become `admin` on their first login. The first user ever to log in is always an admin. |
| `NTFY_ENABLED` | `false` | no | Send ntfy push notifications after a scan with new or arrived titles. Can also be set on `/settings`. |
| `NTFY_URL` | empty | no | ntfy server base URL, for example `https://ntfy.sh`. |
| `NTFY_TOPIC` | empty | no | ntfy topic name. |
| `NTFY_TOKEN` | empty | no | Optional ntfy access token sent as `Authorization: Bearer <token>`. |
| `LLM_ENABLED` | `false` | no | Enables wish-based recommendations at the top of Discover. Requires `LLM_BASE_URL` and `LLM_MODEL`. |
| `LLM_BASE_URL` | empty | no | OpenAI-compatible base URL ending in `/v1`, for example the Hermes API server (`http://<host>:8642/v1`) or a LiteLLM proxy. The app calls `<base>/chat/completions`. |
| `LLM_MODEL` | empty | no | Model name sent to the endpoint, for example `hermes-agent` or `nemotron-3-ultra`. |
| `LLM_API_KEY` | empty | no | Bearer token for the endpoint, sent as `Authorization: Bearer <key>` when set. |
| `LLM_TIMEOUT` | `60.0` | no | Timeout in seconds per chat completion call. |

Login is configured separately — see [OIDC setup](oidc.md).

## Roles and admin settings

The first user to log in becomes an admin. Further users get the `user` role
unless their username is listed in `ADMIN_USERS` (comma-separated,
case-insensitive) at first login; existing rows keep their role when they log in
again. Roles are stored in the `users` table and can be changed on `/settings`.

Only admins see the **Admin settings** link and can open `/settings`;
other users get `403`. The page manages:

- Users and roles (the last admin cannot be demoted).
- Audiobookshelf URL, public browser URL, API key and library.
- SMTP host, port, user, password, sender and recipients, with a **Send test
  mail** button that sends a sample digest built from the latest watchlist
  titles.
- ntfy push (enabled, URL, topic, token) with a **Send test push** button.
- Recommendations (LLM): enabled switch, base URL, model, API key and timeout,
  with a **Test connection** button that asks the model for a short answer.
- Audible defaults, maximum catalogue pages and scan time/timezone. The scan
  scheduler on/off switch stays a deployment setting (`SCAN_ENABLED`).

Settings saved on the page are stored in the `meta` table as `setting.<field>`
and take precedence over environment variables for the UI, default watch
values, scans, mail and push. Secret inputs are never rendered back into the
page; leaving them blank keeps the stored value, and a **clear stored key**
checkbox removes it. Values are validated with the same `Settings` model used
for environment configuration.

## Languages and user settings

The UI is English by default. Every signed-in user can open `/preferences`
(**Settings**, linked from the account menu next to **Admin settings** for
admins) and has two tabs: **Language settings** and **Ignore list**. Language
settings let them choose:

- the app language: **English** or **Deutsch**. It is stored per user in
  `users.language` and applied to every page, server-generated label, flash
  message and the HTML `lang` attribute for that user.
- preferred audiobook languages from a checkbox list (German, English, French,
  Spanish, Italian, Dutch, Polish, Swedish, Japanese). They are stored as a
  sorted comma-separated list in `users.audiobook_languages`.

The preferred audiobook languages are the defaults for new watches, follow
buttons on author/narrator/series pages and Discover, the **Add a watch** form,
and watches created without a `languages` field. When unset they fall back to
`AUDIBLE_LANGUAGES` (or the stored Audible settings override). An existing
database gets the two columns through an idempotent migration on startup.

UI translations live in `app/i18n.py`. Keys are the exact English source
strings and values are the German renderings; templates call the Jinja global
`t('English text')` and Python code calls `translate(text, lang)`. English is
always the fallback and the default, so untranslated strings render in English.
To add another UI language, add a `dict[str, str]` with the same English keys,
register it in `TRANSLATIONS_BY_LANGUAGE`, add its code to
`SUPPORTED_LANGUAGES`, and add an entry to `APP_LANGUAGE_OPTIONS` in
`app/main.py`. User and catalogue content (titles, authors, narrators, series
names, descriptions) is never translated.

The **Ignore list** tab is described in [Using the app](usage.md#pages-and-flow).
