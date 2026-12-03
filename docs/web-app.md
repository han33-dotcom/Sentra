# Viewer web app (replacing Streamlit)

Tracking task: [SEN-212](https://github.com/han33-dotcom/Sentra/issues/212). The web app copies the
Streamlit viewer like for like: the same 11 pages, the same team / officer / reviewer access and the
same data connections. Any difference from the Streamlit viewer is a bug. The Streamlit viewer stays
available as the fallback until the parity check in SEN-221 passes; shutting it down is SEN-187.

## What exists now (SEN-213)

- `src/sentra/webapp/`: FastAPI app with server-rendered pages (Jinja2), no front-end build step.
- Google sign-in (OpenID Connect through Authlib). Sentra then applies the same identity checks as
  the Streamlit viewer (`verified_email`: verified Google email, Google issuer, unexpired).
- A signed, HTTP-only, `SameSite=Lax` session cookie that expires after 8 hours. It holds only the
  verified email and a per-session CSRF token.
- Access is resolved with `sentra.access.resolve` on **every** request, never cached: a removed role,
  closed membership or withdrawal applies on the next page load, and a refused account is signed out.
- The menu has the same 11 pages, in the same order, for every signed-in role, as in Streamlit.
  Each page shows its heading and the task that copies it (SEN-216 to SEN-220).
- Security: host check, HTTPS-only when the origin is HTTPS, same-origin and CSRF-token checks on
  every form post, an 8 KB form limit, a strict Content-Security-Policy (`'self'` only), HSTS,
  `X-Frame-Options: DENY`, `no-store` on every private response, and no API documentation routes.
- Organization accounts need the viewer database connection, which SEN-214 adds. Until then they
  get a "not connected yet" message and no page; team operators can sign in.

## Settings

All settings are environment variables; nothing secret is committed. See `.env.example`.

| Variable | Meaning |
|---|---|
| `SENTRA_WEB_ORIGIN` | The exact address users open, e.g. `https://viewer.example.org`. HTTP is accepted only for `localhost`. |
| `SENTRA_WEB_SESSION_SECRET` | 32+ random characters that sign the session cookie. Changing it signs everyone out. |
| `SENTRA_WEB_GOOGLE_CLIENT_ID` / `SENTRA_WEB_GOOGLE_CLIENT_SECRET` | A Google OAuth web client whose redirect URI is `<origin>/auth/callback`. |
| `SENTRA_WEB_TEAM_EMAILS` | Comma-separated team operator emails (up to 20), the same list as the Streamlit `allowed_emails`. |
| `SENTRA_WEB_COMMIT` | Optional deployed commit, shown by `/health`. |

## Run locally

```text
docker compose -f docker-compose.web.yml up -d --build
```

Then open `http://localhost:8020`. The Google client must list `http://localhost:8020/auth/callback`.
`/health` returns `{"status": "ok", "commit": ...}` and nothing private; it is the only route that
answers on any host, so container health checks work. Hosting on AWS is SEN-215.

Behind a reverse proxy, uvicorn must trust the proxy's forwarded headers, otherwise every request is
seen as plain HTTP and refused: set `FORWARDED_ALLOW_IPS` to the proxy's address (SEN-215).
