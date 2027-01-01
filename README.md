# audiobook-watchlist

A small self-hosted web app that watches the Audible catalogue for new releases by
author or series, matches them against an Audiobookshelf library, and coordinates
who buys which title before a release. Login is via OpenID Connect; signed-in users
are recorded locally with a role (`admin` or `user`).

It does not download anything. It reports new titles and tracks the path from
`new` to `reserved` to `bought` to `present` in Audiobookshelf.

## What it does

- Watches an author (name, optional Audible author ASIN), a narrator (name) or a
  series (name and series ASIN) in one Audible marketplace region.
- Watchlists are per user: every watch and every manually tracked title belongs to
  the signed-in user. `/watched`, the New page, the Lists shelves, local search
  results and the local titles on author/narrator/series pages only include the
  current user's watchlist, and other users cannot edit, pause or delete someone
  else's watches. Reserved/bought/present/ignored status stays shared per title so
  the double-buy protection keeps working across users; a title that two users
  follow is stored once with one membership per user. Existing watches from an
  older database are assigned to the first admin on migration.
- Scans once a day (or from an external cron) through the unofficial Audible
  catalogue JSON API, paginates backwards in release date, and applies language,
  author ASIN and series ASIN filters on the client side.
- Fetches product details for new ASINs: title, subtitle, authors, narrators,
  series/sequence, language, release date, preorder flag, cover, runtime, publisher,
  description and the Audible rating (average stars, number of ratings and reviews
  from the `rating` response group). Cards and Discover results show `★ 4.5 (666)`;
  the title detail page shows `4.5 / 5 · 666 ratings · 11 reviews`.
- Matches titles against an Audiobookshelf library by `media.metadata.asin`,
  falling back to normalized title plus author.
- Marks titles found in Audiobookshelf on cover grids and detail pages and links
  them to the Audiobookshelf item using `ABS_PUBLIC_URL` (falling back to
  `ABS_BASE_URL`).
- Opens the Audible and Audiobookshelf mobile apps directly from the detail-page
  buttons on iOS/Android (`audible://`, `audiobookshelf://` deep links and Android
  intents) and falls back to the web URL when the app is not installed or on a
  desktop browser.
- Marks preorders on cover grids and clears the preorder flag on the release
  date; newly available titles trigger the same digest mail and ntfy push as new
  and arrived titles.
- Recommends titles at the top of Discover: shelves for the most-listened
  author and genre (real catalogue titles not yet in Audiobookshelf or on the
  watchlist), plus an optional free-text wish — "fantasy with fights, but not
  too combat-heavy" — answered by a configurable OpenAI-compatible LLM endpoint
  (for example the Hermes API server or LiteLLM). The model receives the
  listening history, the Audible category tree and real catalogue candidates;
  it only ever picks ASINs from that candidate list, so it cannot invent titles.
- Sends one HTML digest email (with cover images and a plain-text fallback) when
  there are new titles, titles now available or titles that arrived in
  Audiobookshelf. It sends no mail when nothing changed. Optional ntfy push
  notifications cover the same events.
- Records scan errors per watch and per scan, and sends an error email after
  three consecutive failed runs (`FAILURE_ALERT_AFTER`).
- Provides a dark, Audible-style server-rendered UI with cover grids for new
  titles, watch management, shelf lists, search, author/narrator/series pages and
  title detail pages.
- Shows a live **New on Audible** row on the home page with the newest already
  released catalogue titles (covers, title, author, release date), and falls
  back gracefully with a note when the catalogue is unreachable.
- Offers a **Discover** search across the live Audible catalogue: matching titles
  plus clickable author, narrator and series entities with follow buttons, and
  local watchlist titles the catalogue search did not return. One search card
  holds both modes behind a segmented switch — **Catalogue** (instant keyword
  search) and **AI recommendation** (free-text wish, answered by the LLM) — and
  the header search looks the same on every page and submits to Discover; on
  `/discover` itself it jumps to the search card on the page (the mobile search
  icon scrolls there and focuses the field) instead of opening a second field.
- Keeps an **Ignore list** in each user's **Settings** (`/preferences`, tab
  **Ignore list**, `?tab=ignore`; old `/ignored` URL redirects there): search the catalogue or your watchlist,
  tick one or more titles and choose why — **Already read/listened** (hides only
  that title from the recommendation panel) or **Didn't like it** (also ignores
  the  whole series). Authors and series can be ignored directly: on the title
  detail page (title, author and series buttons), on their author and series
  pages, or as one-click chips in the ignore search results. Recommendations,
  history shelves and the Audiobookshelf shelf skip ignored titles, authors and
  series; the Ignore list tab in Settings shows all three groups and lets you
  remove entries again. Cover grids have no ignore controls; every cover opens
  the title detail page first (also on Discover and in the Audiobookshelf shelf),
  where Audiobookshelf is linked separately.
- Discover can also be browsed without a search: top-level category tiles from
  the Audible category tree, category pages with subcategory chips, sorting
  (bestsellers, new releases, top rated) and paging, plus cover shelves for
  bestsellers, new releases and top-rated titles on the landing page.
- Supports follow/unfollow directly on author, narrator and series pages
  (creating, pausing, resuming or deleting the matching watch), with inline
  follow state in Discover chips. Duplicate follows are rejected.
- Merges live catalogue results into author, narrator and series pages, lets
  local tracked titles win by ASIN, and opens untracked ASINs as catalogue-only
  detail pages with links to their author, narrator and series pages.
- Catalogue-only detail pages can add a title to the watchlist manually; it is
  stored under a hidden manual watch (not shown under Watched, not scanned) and
  then supports reserving, ignoring, buying, lists and Audiobookshelf matching
  like any watched title.
- Adds roles (`admin`/`user`) and an admin-only `/settings` page for users,
  Audiobookshelf, mail, ntfy push and Audible/scan settings.

The Audible catalogue API is undocumented and can change or rate-limit without
notice. Requests use retries with exponential backoff, and failures are stored in
the database and shown on the page instead of being swallowed.

## Progressive web app

The UI is a PWA and can be installed from the browser ("Add to home screen" /
"Install app"):

- `GET /manifest.webmanifest` — app manifest (standalone, dark theme, 192/512 px
  and maskable icons, shortcuts for Discover, Watched and Lists).
- `GET /sw.js` — service worker at the root scope: precaches the static shell plus
  an offline page; navigations are network-first, static assets
  stale-while-revalidate. Private pages are never cached.
- `GET /offline` — public fallback page shown when a navigation fails offline.
- `GET /favicon.ico`, `/static/icons/*` — icons generated from the same
  dark/orange waveform mark.
- `app/static/pwa.js` registers the service worker after load.

## Pages and flow

- `GET /` (**New**) shows a cover grid of titles in state `new`, followed by a
  **New on Audible** row from the live general catalogue sorted newest first.
  Pages that only contain preorders or future releases are skipped, titles are
  filtered by the configured default languages and by `release_date <= today`,
  and the row has a **Discover more** link.
- `GET /titles/{asin}` is the product-style detail page: cover, series/sequence,
  titles, authors, narrators, release date (preorder marked), length, language,
  publisher, description, links to Audible and Audiobookshelf, the current status
  and the action buttons. Author, narrator and series names link to their pages.
  For an ASIN that is not tracked locally, the page is loaded from the live
  Audible catalogue and shown in catalogue mode (no status actions, with a note
  that it is not tracked by a watch); unknown ASINs return `404`.
- **Reserve (I'll buy it)** moves a `new` title to `reserved` with an atomic SQL
  update (`WHERE state = 'new'`). A second user sees who reserved it.
- **Release reservation** and **Mark as bought** are only available to the user
  who reserved the title. Marking as bought expects the title to appear in
  Audiobookshelf later (for example through a separate purchase-to-library
  import); the next scan moves it to `present`.
- **Ignore** moves a `new` title to `ignored`; ignored titles are never reported
  again.
- `GET /watched` lists the signed-in user's author, narrator and series watches
  as cards grouped by kind with a "Following N authors, N narrators, N series"
  count line, edit, pause/resume, delete and an **Add a watch** form. Each card has an
  **Edit** link to `GET /watches/{id}/edit`; saving posts to
  `POST /watches/{id}/update` with the same validation as adding a watch and
  leaves the pause state and scan history untouched. Deleting a watch also
  deletes its titles.
- `GET /history` (**Listening**) shows the signed-in user's Audiobookshelf
  listening sessions, matched to the login identity by OIDC email first and
  username second (both case-insensitive). It supports a full-text search over
  title, subtitle, author, narrators, series, ASIN and publisher, plus filters
  for time range (7/30/90/365 days), media type, device and sort order, with a
  summary line (sessions, total listening time, different titles) and
  50-per-page navigation. Every Audiobookshelf session page is fetched (large
  pages, safety ceiling 20,000 sessions), so older listening history is not
  cut off. `GET /history/cover/{itemId}` proxies cover images
  from Audiobookshelf with a private one-day cache. The page needs
  `ABS_BASE_URL` and `ABS_API_KEY` configured (on `/settings` or in the
  environment); without a matching Audiobookshelf user it explains which email
  and username were looked up.
- Discover starts with a recommendation panel: an HTML fragment from
  `GET /recommendations?wish=` loaded asynchronously (`recs.js`) into
  `#discover-recs`, so the page paints first. While it loads, an animated
  skeleton panel with a spinner and rotating progress steps (history, catalogue,
  AI picks for wishes) is shown; the fragment fades in when it arrives. The
  panel only exists on the Discover landing view — not on search or category pages
  and no longer on `/history`. Without a wish it shows history shelves: "Because you listened to
  <author>" (catalogue titles by the most-listened author) and "More <genre>"
  (top-rated titles in the Audible category matching the top genre), skipping
  titles already in Audiobookshelf, on the watchlist or already listened. With
  a wish (AI mode of the search switch: `GET /discover?q=<text>&mode=ai`, or the
  `?wish=` deep link) and a configured LLM the panel calls the model twice: first to plan the search (category ids from the
  Audible category tree, keywords, authors), then with up to 40 real catalogue
  candidates to pick at most 8 titles with a one-sentence reason, shown as cards
  with the reason. An empty wish asks the model to recommend from the listening
  history alone. Results are cached for ten minutes per user, wish and history;
  LLM errors are shown in the panel and the history shelves stay visible.
- The same panel carries an **In Audiobookshelf, not listened yet** shelf: titles
  from the configured Audiobookshelf library that have no listening session for
  this user. Series the listener is already into come first, then the most
  recently added titles; the heading shows how many unlistened titles the
  library holds. Library items live in a five-minute cache, covers link to the
  title detail page (`/titles/<asin>`) like everywhere else, and use
  the existing `/history/cover/<itemId>` proxy. Catalogue picks and history
  shelves skip titles that the shelf already shows (same normalized title and
  author), so a book the listener owns never appears twice.
- `GET /discover` shows the search card **first** (under the recommendation
  panel): a segmented switch between **Catalogue** and **AI recommendation**, one
  text field, one button, a mode hint and the example chips (catalogue only).
  The switch is plain HTML — a hidden `mode` field plus `GET /discover?q=…` — and
  `app/static/discover-search.js` only swaps label, placeholder, button, hint and
  chips and remembers the last mode in `localStorage`. `mode=ai` makes the server
  treat `q` as a wish (wish text up to 500 chars), `mode=catalog` (default) as a
  catalogue query; a wish never triggers a catalogue search. The old separate
  "Audible catalogue search" form and the "What do you want to listen to next?"
  box are gone.
- `GET /discover?q=` searches the live Audible catalogue (titles, authors,
  narrators, series). Results show a title grid and entity chips for authors,
  narrators and series linking to their pages, each with a small follow/unfollow
  control. Watchlist titles the catalogue search did not return are appended to
  the results (same matching as `/search`), so the catalogue can no longer hide a
  tracked title. An empty query makes no catalogue request.
- `GET /authors/{name}`, `GET /narrators/{name}` and `GET /series/{asin}?name=`
  merge local tracked titles with live catalogue results (local rows win by ASIN;
  series ordered numerically by sequence, with the series name taken from the
  `name` query parameter, a matching watch or local titles). Each page has a
  **Follow** button or a **Following** pill with pause/resume and **Unfollow**.
  Author pages add a language filter (`?language=english`) as chips with counts,
  built from the languages of the merged local and catalogue titles. Catalogue
  results are walked across all Audible result pages (no 24-title cut-off);
  author results only keep titles credited to the author with exactly this name
  and, when Audible lists several contributor ASINs for that name, only the
  dominant ASIN (most titles), so namesakes do not appear.
- A **Follow** creates a watch for the current user's defaults
  (`AUDIBLE_REGION`/`AUDIBLE_LANGUAGES` or the stored settings overrides); an
  identical watch (same kind, case-insensitive name and ASIN) is not created
  twice and flashes "Already following.".
- `GET /lists` groups titles into the shelves Reserved, Bought, Available in
  Audiobookshelf and Ignored.
- **Settings** (`/preferences`) has two tabs: **Language settings**
  (`?tab=language`, the default) for app and audiobook languages and **Ignore
  list** (`?tab=ignore`) for the per-user ignore list: search titles from the
  Audible catalogue and your watchlist, tick titles and pick a reason
  (**Already read/listened** or **Didn't like it**), or ignore authors and
  series directly from the search-result chips; the tab lists ignored titles,
  ignored authors and ignored series with remove buttons. Titles (and, for
  "Didn't like it", whole series) plus ignored authors are hidden from the
  recommendation panel, including the LLM picks and the unlistened
  Audiobookshelf shelf; tables `ignored_titles`, `ignored_series` (optional
  `series_asin`) and `ignored_authors` are per user. Author and series pages
  carry an ignore/undo button, the title detail page has the ignore options
  (title, author, series) and links to `/preferences?tab=ignore`; cover grids
  carry no ignore controls. `GET /ignored` redirects to `/preferences?tab=ignore`;
  `POST /ignored/add`, `/ignored/remove`, `/ignored/authors/add|remove` and
  `/ignored/series/add|remove` back the forms.
- `GET /search?q=&sort=` searches your titles (title, subtitle, authors, series,
  ASIN, publisher; sortable by newest, oldest, title or author) and also asks the
  live Audible catalogue for matches, shown as a second "From the Audible
  catalogue" grid. Since the header search was pointed at `/discover` (0.17.0)
  this page is no longer linked from the UI, only reachable by URL; Discover's
  `?q=` search covers the same catalogue titles plus local watchlist matches.
- `GET /search/suggest?q=` backs the typeahead in every search box from three
  characters on: it returns titles, authors, narrators and series (JSON; local
  matches first, then catalogue hits) that link to their pages.
- Action forms carry a `next` field so redirects return to the page the form was
  submitted from; only local paths starting with a single `/` are accepted.
- All routes except `/healthz` and the OIDC login/callback routes require a
  session. Every POST form carries a CSRF token stored in the signed session
  cookie.

## Roles and settings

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

## Languages and settings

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

A watch starts with the current catalogue as baseline: only titles with a release
date on or after the watch creation date (with one day of grace) are recorded.
Preorders with future release dates are included and marked as preorder. A title
with no usable release date is skipped. Author watches filter on the author ASIN
when one is configured; if the catalogue entry exposes no author ASINs at all,
the exact author name is used as fallback. Narrator watches compare the narrator
name case-insensitively (accents and punctuation normalized). Series watches
compare the series ASIN and do not fall back to the name.

## Quick start

The repository ships a [docker-compose.yml](docker-compose.yml) example:

```bash
cp .env.example .env
# edit .env: at least PUBLIC_URL, SECRET_KEY and the OIDC settings
docker compose up -d
```

The image is published to GitHub Container Registry:

- `ghcr.io/firstsanny/audiobook-watchlist:latest` — latest version tag
- `ghcr.io/firstsanny/audiobook-watchlist:edge` — build from `main`
- `ghcr.io/firstsanny/audiobook-watchlist:X.Y.Z` — release tag

Images run as an unprivileged user (`uid 10001`) and listen on port 8000. The
example compose file uses a named volume for `/data`; if you bind-mount a host
directory instead, make sure that uid can write to it.

Put the app behind an HTTPS reverse proxy and set `PUBLIC_URL` to the external
base URL. The app trusts `X-Forwarded-*` headers from the proxy (uvicorn
`--proxy-headers --forwarded-allow-ips *`), so terminate TLS only at the proxy.

## Configuration

All settings come from environment variables. Copy `.env.example` and adjust it.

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
| `NTFY_TOKEN` | empty | no | Optional ntfy access token sent as `Authorization: Bearer *** |
| `LLM_ENABLED` | `false` | no | Enables wish-based recommendations at the top of Discover. Requires `LLM_BASE_URL` and `LLM_MODEL`. |
| `LLM_BASE_URL` | empty | no | OpenAI-compatible base URL ending in `/v1`, for example the Hermes API server (`http://<host>:8642/v1`) or a LiteLLM proxy. The app calls `<base>/chat/completions`. |
| `LLM_MODEL` | empty | no | Model name sent to the endpoint, for example `hermes-agent` or `nemotron-3-ultra`. |
| `LLM_API_KEY` | empty | no | Bearer token for the endpoint, sent as `Authorization: Bearer <key>` when set. |
| `LLM_TIMEOUT` | `60.0` | no | Timeout in seconds per chat completion call. |

## OIDC setup

Create a confidential OIDC client (Authorization Code flow) with:

- Redirect URI: `<PUBLIC_URL>/auth/callback`
- Scopes: `openid profile email`
- A user claim named `preferred_username` (or set `OIDC_USERNAME_CLAIM` to your
  provider's claim). The app uses this name for reservations and purchases and
  for the local user/role table. New users get the `user` role; the first user
  becomes admin, and `ADMIN_USERS` can bootstrap additional admins. Admins can
  manage roles on `/settings`.

Set `OIDC_ISSUER`, `OIDC_CLIENT_ID` and `OIDC_CLIENT_SECRET`. Without them, pages
redirect to `/auth/login`, which answers `503 OIDC is not configured.`

Login uses Authlib's Authorization Code flow against the issuer's discovery
document. Logout clears the local session and redirects to `/`.

### Listening history identity mapping

`GET /history` links the signed-in watchlist user to an Audiobookshelf user by
looking up `GET /api/users` with the configured Audiobookshelf admin token:

1. The OIDC `email` claim stored in the session is compared
   case-insensitively with each Audiobookshelf user's email. This is the
   preferred match, because the watchlist login name can differ from the
   Audiobookshelf username (for example `FirstSanny` vs `akadmin`).
2. If no email matches, the session username (`OIDC_USERNAME_CLAIM`) is
   compared case-insensitively with each Audiobookshelf username.
3. If neither matches, the page names the email and username that were looked
   up and asks an admin to align the OIDC identity with the Audiobookshelf
   account (same email or same username).

The OIDC client must therefore request the `email` scope (`OIDC_SCOPES` defaults
to `openid profile email`). User lists are cached for 5 minutes and listening
sessions for 2 minutes per user.

## Scan operation

The scan can run in two ways:

1. **Scheduler in the app container** (`SCAN_ENABLED=true`): one asyncio task
   computes the next local `SCAN_TIME` and runs the scan in a worker thread.
   Run a single app worker; multiple replicas would scan multiple times.
2. **External cron** (`SCAN_ENABLED=false`):

   ```bash
   docker compose exec -T watchlist python -m app.scan
   ```

   The CLI prints a one-line summary and exits `1` on a scan-level failure
   (for example Audiobookshelf unreachable or misconfigured), so cron can alert
   on the exit code. Per-watch failures are stored and mailed by the app.

Each run:

1. Loads the Audiobookshelf library index once, if configured.
2. Scans every active watch through the Audible catalogue API.
3. Fetches details for ASINs not seen before and stores them as `present` when
   they already exist in Audiobookshelf, otherwise as `new`.
4. Reconciles `new`, `reserved` and `bought` titles against Audiobookshelf and
   records arrivals. The Audiobookshelf library snapshot is stored in the
   database for cover-grid and detail-page markers.
5. Clears the preorder flag on titles whose release date has arrived and queues
   them once as "Now available" for the digest and push.
6. Sends one digest email for pending `new`, newly available and pending arrival
   titles, then marks them notified. If SMTP fails, titles stay pending and the
   error is shown on the page; the next successful run sends the digest. When
   ntfy push is enabled and configured, a short push with counts and up to five
   titles is sent as well; push failures are recorded as `last_push_error` and
   never abort the scan.
7. Sends an error email when a watch reaches `FAILURE_ALERT_AFTER` consecutive
   failures, or when the scan itself fails that many runs in a row.

The database is SQLite in WAL mode. An interrupted scan simply leaves
`notified_at` unset and the next run retries.

## Development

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

CI (`.github/workflows/ci.yml`) runs ruff, pytest and a Docker build. A push to
`main` publishes the `edge` image; a tag like `v0.1.0` publishes `0.1.0` and
`latest`.

## License

MIT — see [LICENSE](LICENSE).
