# Using the app

Page-by-page behaviour, routes and request flow. For configuration see
[Configuration](configuration.md); for what the app can do in the abstract see
[Features](features.md).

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
