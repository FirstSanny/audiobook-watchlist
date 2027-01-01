# Scan operation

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

## Watch matching rules

A watch starts with the current catalogue as baseline: only titles with a release
date on or after the watch creation date (with one day of grace) are recorded.
Preorders with future release dates are included and marked as preorder. A title
with no usable release date is skipped. Author watches filter on the author ASIN
when one is configured; if the catalogue entry exposes no author ASINs at all,
the exact author name is used as fallback. Narrator watches compare the narrator
name case-insensitively (accents and punctuation normalized). Series watches
compare the series ASIN and do not fall back to the name.
