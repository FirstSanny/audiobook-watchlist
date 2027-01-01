# OIDC setup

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

## Listening history identity mapping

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
