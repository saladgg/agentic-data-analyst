# Web app

Ask questions, run investigations, and follow any figure in a report back to
its query and rows. Next.js; the API stays the only backend. How it is put
together, and its limits: [docs/architecture.md](../docs/architecture.md#web-app).

## Run it

```bash
make web-install                 # once; needs Node 24+ and pnpm
make web-dev API_KEY=<a key the API accepts>    # http://localhost:3000
```

Or `make docker-up` for the whole stack.

## Settings

Read when the server starts; a missing or unsafe one stops it.

| Variable                                              | Default                 | Purpose                                                   |
| ----------------------------------------------------- | ----------------------- | --------------------------------------------------------- |
| `API_KEY`                                             | required                | The API client the app acts as. Never sent to the browser |
| `API_BASE_URL`                                        | `http://localhost:8000` | Where the API is                                          |
| `ENV`                                                 | a deployment            | Only `development` runs without sign-in                   |
| `WEB_BASE_URL`                                        | for sign-in             | Where users reach the app; `https` outside development    |
| `OIDC_ISSUER`, `OIDC_CLIENT_ID`, `OIDC_CLIENT_SECRET` | for sign-in             | The OpenID Connect client                                 |
| `SESSION_SECRET`                                      | for sign-in             | Encrypts the session cookie; 32+ characters               |
| `SESSION_HOURS`                                       | `8`                     | How long a sign-in lasts, at most 24                      |

### Keycloak

Create a confidential OpenID Connect client with the standard flow, PKCE
`S256`, the redirect URI `<WEB_BASE_URL>/auth/callback` and the post-logout
redirect URI `<WEB_BASE_URL>/sign-in`. `OIDC_ISSUER` is
`https://<host>/realms/<realm>`. Everyone the realm lets sign in to this
client can use the app, so restrict it there.

## Work on it

```bash
make web-check    # format, types, lint, unit tests with coverage, build
make web-e2e      # Playwright and axe against the real API (Docker)
make web-types    # after an API change
```

- `src/server/`: settings, sessions, sign-in, forwarding. Never bundled.
- `src/lib/`: typed API calls, and how values, steps and charts read.
- `src/components/`, `src/app/`: the screens.
- `e2e/api_server.py`: the API with recorded model answers, for the browser
  tests.
