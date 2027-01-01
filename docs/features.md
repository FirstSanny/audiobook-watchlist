# Features

audiobook-watchlist watches the Audible catalogue for new releases, matches them
against Audiobookshelf and coordinates who buys which title. It does not download
anything. See [Using the app](usage.md) for the page-by-page behaviour.

## Watches and catalogue scans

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
- Marks preorders on cover grids and clears the preorder flag on the release
  date; newly available titles trigger the same digest mail and ntfy push as new
  and arrived titles.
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
- Records scan errors per watch and per scan, and sends an error email after
  three consecutive failed runs (`FAILURE_ALERT_AFTER`).

## Audiobookshelf and purchase tracking

- Matches titles against an Audiobookshelf library by `media.metadata.asin`,
  falling back to normalized title plus author.
- Marks titles found in Audiobookshelf on cover grids and detail pages and links
  them to the Audiobookshelf item using `ABS_PUBLIC_URL` (falling back to
  `ABS_BASE_URL`).
- Opens the Audible and Audiobookshelf mobile apps directly from the detail-page
  buttons on iOS/Android (`audible://`, `audiobookshelf://` deep links and Android
  intents) and falls back to the web URL when the app is not installed or on a
  desktop browser.
- Sends one HTML digest email (with cover images and a plain-text fallback) when
  there are new titles, titles now available or titles that arrived in
  Audiobookshelf. It sends no mail when nothing changed. Optional ntfy push
  notifications cover the same events.
- Adds roles (`admin`/`user`) and an admin-only `/settings` page for users,
  Audiobookshelf, mail, ntfy push, recommendations and Audible/scan settings.

## Discover, recommendations and ignore list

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
- Discover can also be browsed without a search: top-level category tiles from
  the Audible category tree, category pages with subcategory chips, sorting
  (bestsellers, new releases, top rated) and paging, plus cover shelves for
  bestsellers, new releases and top-rated titles on the landing page.
- Recommends titles at the top of Discover: shelves for the most-listened
  author and genre (real catalogue titles not yet in Audiobookshelf or on the
  watchlist), plus an optional free-text wish — "fantasy with fights, but not
  too combat-heavy" — answered by a configurable OpenAI-compatible LLM endpoint
  (for example the Hermes API server or LiteLLM). The model receives the
  listening history, the Audible category tree and real catalogue candidates;
  it only ever picks ASINs from that candidate list, so it cannot invent titles.
- Keeps an **Ignore list** in each user's **Settings** (`/preferences`, tab
  **Ignore list**, `?tab=ignore`; old `/ignored` URL redirects there): search the
  catalogue or your watchlist, tick one or more titles and choose why — **Already
  read/listened** (hides only that title from the recommendation panel) or
  **Didn't like it** (also ignores the whole series). Authors and series can be
  ignored directly: on the title detail page (title, author and series buttons),
  on their author and series pages, or as one-click chips in the ignore search
  results. Recommendations, history shelves and the Audiobookshelf shelf skip
  ignored titles, authors and series; the Ignore list tab in Settings shows all
  three groups and lets you remove entries again. Cover grids have no ignore
  controls; every cover opens the title detail page first (also on Discover and
  in the Audiobookshelf shelf), where Audiobookshelf is linked separately.
- Provides a dark, Audible-style server-rendered UI with cover grids for new
  titles, watch management, shelf lists, search, author/narrator/series pages and
  title detail pages.

## Catalogue API notes

The Audible catalogue API is undocumented and can change or rate-limit without
notice. Requests use retries with exponential backoff, and failures are stored in
the database and shown on the page instead of being swallowed.
