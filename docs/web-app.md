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
  Pages not yet copied show their heading and the task that copies them (SEN-217 to SEN-220).
- Security: host check, HTTPS-only when the origin is HTTPS, same-origin and CSRF-token checks on
  every form post, an 8 KB form limit, a strict Content-Security-Policy (`'self'` only), HSTS,
  `X-Frame-Options: DENY`, `no-store` on every private response, and no API documentation routes.
  `Referrer-Policy` is `same-origin`: under `no-referrer` Chromium sends `Origin: null` on plain form
  posts, so the same-origin check would refuse every form (sign-out included). Other sites get no referrer.

## Database and Storage connection (SEN-214)

- The app reads the same `[viewer]` settings as the Streamlit viewer, from the hosted viewer's secrets
  TOML (`SENTRA_WEB_VIEWER_CONFIG`; other tables in the file are ignored). They are validated by the same
  `viewer_settings` code: the `sentra_viewer` database role, verified TLS with the Supabase certificate
  (written to a private `0700` temporary folder), and limits no higher than the approved ceilings.
- `allowed_emails` in that file must equal `SENTRA_WEB_TEAM_EMAILS`, so there is one team list.
- Organization rows (`org.org_users`, `org.current_consent`) are read with a reader bound to the
  signed-in, verified email, as in Streamlit. Data pages get a reader limited to the request's access
  decision (`WebData.reader`), so per-participant checks, row/byte limits and egress reservations are
  exactly the existing `ViewerReader` ones. No new database role or permission.
- The published wellness board is downloaded at most once every five minutes and shared between
  requests (Streamlit downloaded it on page loads). Each user still gets only the people their access
  allows; the download is charged to the viewer allowance like any other read.
- The viewer allowance is the ordinary monthly one (`public.sentra_reserve_viewer_egress`); the
  November-only grant was retired by migration 019. If 019/020 are not yet applied live, the new app
  has the same allowance limits as Streamlit (SEN-175).
- Without `SENTRA_WEB_VIEWER_CONFIG`, organization accounts get a "not connected yet" message and no
  page; team operators can still sign in to the page shell.

## Team data explorer (SEN-216)

Daily activity, Sleep, Workouts and Data availability (`src/sentra/webapp/explorer.py`) copy the
Streamlit explorer (`viewer_app.main`, `readable_view`, `audit_view`) and reuse its code for the data:
`curate`, `curated_csv`, `measurement_csv`, `sampling_summary`, `fetch_status`, `latest_available_day`.

- **Team operators only.** Officers and reviewers get a "These pages are for Sentra team operators."
  notice and no data read; the download endpoint refuses them too. This is a deliberate difference
  from Streamlit, where organization users could open the readable views of individually shared
  participants (without downloads); SEN-216 restricts the pages to the team.
- **Selection in the address.** Participant, provider, Beirut dates, audit dataset/metric/search and
  "Load selected data" are query parameters, so a page can be reloaded or moved between explorer pages
  with the same selection. Defaults match Streamlit: the latest available week, a new participant or
  provider starting on its own latest week, at most 31 days with the final date included. Changing a
  filter clears loaded results. Nothing is read until "Load selected data" (or "Load audit details").
- **Reuse.** The catalog, metric list, loaded overview and audit details are kept in server memory for
  10 minutes per signed-in email (at most 32 entries), so moving between the four pages does not repeat
  the same bounded reads. "Refresh catalog and clear results" and signing out drop them.
- **Downloads** (readable CSV, filtered CSV, original response) are form posts with the session's CSRF
  token, rebuilt from the submitted selection after re-checking it against the catalog, and sent as
  attachments with `no-store`. Files, names, row/size limits and error messages are the Streamlit ones;
  an over-limit selection stops with the same message and no partial file. An original response must
  belong to the current filtered selection.
- **Charts** are drawn on the server as inline SVG (`charts.py`) with the same points as the Altair
  charts: every selected day on the axis, missing days left empty, no lines or interpolation, value axis
  from zero. No chart library or CDN script is loaded, so the Content-Security-Policy stays `'self'`.
  A small same-origin script (`static/web.js`) reloads the form when a participant, provider, dataset
  or chart metric is chosen; without it, the buttons do the same.
- Style and script addresses carry the deployed commit, so a deploy is never shown with a stale cache.

## Wellness board and Reviewer (SEN-217)

Both pages (`src/sentra/webapp/embedded.py`) show the same documents as Streamlit, built by the same code
(`sentra.processing.board.render`, `sentra.reviewer.live.payload`/`render`), with the same captions.

- **Who is shown.** The board lists only people the signed-in user may see individually. The Reviewer's
  rows are individually visible people in the group scope (team view: current consent plus pilot
  participants with no consent record; withdrawn or closed consent is left out). Its group figures are
  computed on the server from group contributors and leave suppressed below k. Consent is re-read on
  every request, so a withdrawal applies without a reload. Officers and reviewers are told that
  minute-level detail stays with the Sentra team, since the explorer pages are team-only.
- **No height limit.** Streamlit embeds them in a fixed-height iframe. Here the page shell embeds
  `/p/<slug>/view` in a same-origin frame that `static/web.js` sizes to its content, also as the
  Reviewer moves between its own views.
- **Their own policy.** Only `/p/<slug>/view` has a different Content-Security-Policy: a nonce, new for
  every response, on the one inline script; the pinned Chart.js file from cdnjs for the board; Google
  Fonts; `frame-ancestors 'self'` and `X-Frame-Options: SAMEORIGIN`. Embedded data escapes every `<`,
  so it cannot add a script. Every other response keeps the strict `'self'` policy plus
  `frame-src 'self'`.
- **Reload.** "Reload board" / "Reload reviewer" download the published board again; otherwise the
  board is shared between requests for five minutes and the catalog is kept per user, as on the
  explorer pages.

## Organization overview, Profiles and Trends (SEN-218)

`src/sentra/webapp/orgpages.py` copies `organization_overview`, `profiles_page` and `trends_page` and reuses
`sentra.organization`, `sentra.observations` and `sentra.trends` unchanged, so counts, suppression below k,
device separation (Fitbit and WHOOP never pooled), the team-only pilot note, observation wording, trend
values, personal baselines and the publishable end date are the Streamlit ones.

- Every signed-in role sees these pages, as in Streamlit. Profiles and one-person trends list only people
  the user may see individually; a participant ID in the address that is not permitted shows the first
  permitted person instead. Group figures come from group contributors only.
- Choices (period, participant, view, measure, days) are in the address; unknown values fall back to the
  Streamlit defaults. Trend charts are server-drawn SVG (`charts.trend`): one dot per daily value, grey
  ticks for the person's usual value, one colour per device, empty days left empty.
- "Reload overview/profiles/trends" downloads the published board again and re-reads the catalog.

## Sites overview (SEN-264)

**Sites** (`webapp/sites.py`, `templates/sites.html`) is the home page, shown right after sign-in: the
status tiles, then one simple box per site with its name, number of people and recent signals. A box opens
that site's Wellbeing Insights, `/hse/insights?site=<id>` (the HSE sites use the same ids), for people who
can open them and when the HSE store is set up; otherwise it opens the dashboard for that site,
`/p/dashboard?site=<id>`, which shows only that site's people, connections, group charts and signals
("← All sites" returns). The city map was removed at the HSE merge (2026-12-07); no script runs on the page.

There is no site field in the data yet, so a site is a wearable device for now: **Riverside Plant** is the
Fitbit group and **Harbor Depot** the WHOOP group. That keeps 5 people per device at each site, so the group
charts still work. The names are demonstration values in `sites.SITES`, and the page says so; nothing is
written to the database. Headcounts follow the k rule for organization users, and signal counts cover only
people the user may see individually.

To go back to the dashboard as the home page, revert the SEN-264 pull request.

## Main dashboard (SEN-232)

Signing in opens **Dashboard**, a navy page for the 7 December demo (`webapp/dashboard.py`,
`templates/dashboard.html`). It is the reviewer redesign overview (#169, walkthrough 1) reduced to the
medical advisor's consultation notes; the other pages stay reachable through **All pages**.

- **Status strip:** latest measurement day, board publication time, participants, and connected
  participants per device. Organization users see small connection counts as `<k`. The Data through tile shows how recent the data is; there is no separate
  staleness banner.
- **Data collected:** one row per individually visible participant code (no names) and one cell per day for
  the last 30 days. A cell is filled when the board has any processed reading that day; missing days stay
  empty. Group-only participants never appear as rows.
- **Group trends:** sleep (hours), resting heart rate, heart rate during sleep and blood oxygen at night, as
  daily medians per device (Fitbit and WHOOP are never pooled), with the median of contributors' own usual
  level as grey ticks. A device-day with fewer than k contributors is left out, and a device that never
  reaches k is not drawn. The value axis fits the data instead of starting at zero.
  Heart rate during sleep is the one exception: it needs 4 contributors per device and day instead of k
  (team decision, 2026-12-06). It comes only from Fitbit minute heart rate, which 4 of the 5 Fitbit
  participants provide (one account has returned no minute heart rate since 9 Oct), and WHOOP does not
  provide it. The card and the footer say so; every other group figure keeps k.
  Each card has an **Expand** link (`/p/dashboard?expand=<measure>&days=14`) that draws the same group
  chart large over the last 14 or 30 days ending on the dashboard's last day, with the same k rule; any
  other period falls back to 14 days. The expanded view starts with **What this measures**: two plain-language lines per
  measure for managers (what the reading is and why a change from someone's usual can matter), in wellness
  wording with no reference ranges or medical claims (`dashboard.EXPLAIN`).
- **Recent signals** (shown first, right under the status strip): the board's own signals (`f`) on the
  latest two days with data (the latest measurement day and the day before, so a board running a day behind
  still shows its newest signals) for individually visible people, with the reading and usual value, marked
  provisional, followed by the response path (recheck and talk, suggest a
  physician review). Older signals in the page window stay in a collapsed "Earlier signals" archive at the
  end of the page. Signals from a board under older rules are not shown. The page computes no new rule and
  changes no threshold.

Blood pressure and ECG/rhythm, which the advisor listed as priorities, are not collected and are not shown.

## Navy app and Raw data (SEN-234)

The navy layout (`templates/navy.html`) has one sidebar: **Dashboard**, **Wellness board**, **Follow-ups**
and **Reports** (`pages.MAIN`), then a **Raw data** button. Raw data opens the other pages (`pages.RAW`:
Daily activity, Sleep, Workouts, Data availability, Reviewer, Organization overview, Profiles, Trends) in
the original layout (`templates/page.html`), whose sidebar lists only them and links back to the main
dashboard. No page was removed and access per page is unchanged. Pages that are not built yet use
`templates/placeholder.html` in their section's layout.

## Follow-ups (SEN-219)

**Follow-ups** (`webapp/followups.py`, `templates/follow_ups.html`) is the Streamlit `follow_ups_page` in the
navy app, with the same rules from `sentra.follow_ups`: officers record and update, the assignee updates their
own, reviewers and the team read; a follow-up about someone who stopped sharing is shown closed. Reads use
`ViewerReader.follow_up_rows` with scope and status applied before the page limit; each filter (Open and
ongoing, Resolved, All) is its own read. Writes post to `/p/follow-ups/record` and
`/p/follow-ups/<id>/update`: the session token is checked, access is resolved again, and the write goes
through the follow-up role (`FollowUpWriter`, migration 010), which re-checks every rule. The role's user and
password come from the `[followups]` table of the same viewer settings file; without it the page says
recording is not configured. Notes are plain text. Each signal line on the dashboard links to
Follow-ups with that person preselected.

The page opens with a **Follow-up stages** board: Signal flagged → Recheck readings → Talk with the person →
Suggest physician review → Resolved, each with one line on what it means. It is display only; stored
follow-ups keep the database statuses (open, ongoing, resolved) until a stage field is added.

## Reports (SEN-220)

**Reports** (`webapp/reportpage.py`, `templates/reports.html`) is the Streamlit `reports_page` in the navy
app. The report is built by `sentra.reports.build` unchanged, from the same inputs: the overview's group data,
the individually scoped board, the follow-ups this user may read and, for a demonstration copy, only people
who agreed to demonstrations (in group figures too). Choose a period (7, 14 or 28 days), the demonstration
copy and which permitted people get individual sections; the preview and both files come from the same
`reports.blocks`. Downloads post to `/p/reports/download` with the session token and `kind=pdf` or `kind=md`;
the report is rebuilt from the current access decision, so a withdrawal applies to the next download. Only
people the user may see individually are offered or included. The Docker image installs `reportlab` and
`pillow` for the PDF.

The page is kept short: one **Create a report** card holds the period and people (as pill toggles), the
demonstration copy under "More options", and the downloads (PDF, or Markdown). The preview groups the report
by section in collapsible blocks; Participation and Group summary start open, the others closed. Only the
page is grouped; the downloaded files keep the full layout.

## Navy Wellness board (SEN-237)

Inside the navy app the Wellness board takes the app's colors: `embedded.NAVY_BOARD` is added after the
board's own stylesheet and overrides its color variables, which the cards, day grid, charts and tables all
read. Only colors change; the statuses keep their meaning. `board/board.html`, the Streamlit viewer and the
Reviewer keep their own design.

## Views fitted to the days with data (SEN-241)

The dashboard's grid and group trends, and the Wellness board's day-by-day view and trends in the web app,
start on the first day on which at least k people have processed readings (`embedded.collecting_since`), and
never show fewer than 14 days on the dashboard. A caption says so and points to Raw data for earlier days. The board
reads the start from `data-from` on its `<html>` element; without it (Streamlit) it is unchanged, and its cards
still count every day. Group trend points on consecutive days are joined by lines; a missing day breaks the
line. No reading is dropped, filled in or changed.

## Email and password sign-in (SEN-250)

Registered emails can sign in with a password as well as with Google. The password only proves who is signing
in; access is then resolved exactly as after Google sign-in, so an email that is not on the team list or an
active organization account is refused even with a correct password.

Safeguards:
- Passwords are set only by the team on the instance; there is no self sign-up or reset link.
- Only salted scrypt hashes are stored, in `/etc/sentra-web/passwords/passwords.json` (folder 700, file 600,
  owned by the container user), mounted read-only. Nothing is in the repository, the image or the database.
- Five failed attempts in 15 minutes lock that email and that client address for 15 minutes.
- The error message is the same for an unknown email, a wrong password and a refused account, and unknown
  emails take as long to check as known ones.
- The form carries a session token and must come from the Sentra address; sessions end after 8 hours as before.

Setting passwords (in the Lightsail browser terminal):

```text
sudo python3 /opt/sentra/src/sentra/webapp/passwords.py set someone@example.org          # prints a new password once
sudo python3 /opt/sentra/src/sentra/webapp/passwords.py set someone@example.org --type   # type your own (12+ characters)
sudo python3 /opt/sentra/src/sentra/webapp/passwords.py remove someone@example.org
sudo python3 /opt/sentra/src/sentra/webapp/passwords.py list
```

Send a printed password to the person privately (not in a shared channel). Changes apply at the next
attempt, without a restart. Removing someone's access still means removing them from the team list or their
organization account; removing the password only turns off this way in.

## Settings

All settings are environment variables; nothing secret is committed. See `.env.example`.

| Variable | Meaning |
|---|---|
| `SENTRA_WEB_ORIGIN` | The exact address users open, e.g. `https://viewer.example.org`. HTTP is accepted only for `localhost`. |
| `SENTRA_WEB_SESSION_SECRET` | 32+ random characters that sign the session cookie. Changing it signs everyone out. |
| `SENTRA_WEB_GOOGLE_CLIENT_ID` / `SENTRA_WEB_GOOGLE_CLIENT_SECRET` | A Google OAuth web client whose redirect URI is `<origin>/auth/callback`. |
| `SENTRA_WEB_TEAM_EMAILS` | Comma-separated team operator emails (up to 20), the same list as the Streamlit `allowed_emails`. |
| `SENTRA_WEB_COMMIT` | Optional deployed commit, shown by `/health`. |
| `SENTRA_WEB_VIEWER_CONFIG` | Path inside the container to the viewer secrets TOML. Docker Compose mounts `SENTRA_WEB_VIEWER_CONFIG_FILE` there read-only. |
| `SENTRA_WEB_PASSWORDS_FILE` | Optional path inside the container to the hashed-password file for email sign-in (#250). Unset: only Google sign-in is offered. |
| `SENTRA_WEB_DISPLAY_NAMES` | Optional `code=name` list (`p01=p1,p100=p3`). Pages, the board and report downloads show the name in place of the stored code; form values, links, page scripts, raw-data CSVs and the database keep the stored code. Set in `deploy/lightsail/docker-compose.yml`. Unset: stored codes are shown. |

## Run locally

```text
docker compose -f docker-compose.web.yml up -d --build
```

Then open `http://localhost:8020`. The Google client must list `http://localhost:8020/auth/callback`.
`/health` returns `{"status": "ok", "commit": ...}` and nothing private; it is the only route that
answers on any host, so container health checks work. Hosting on AWS: [aws-hosting.md](aws-hosting.md).

Behind a reverse proxy, uvicorn must trust the proxy's forwarded headers, otherwise every request is
seen as plain HTTP and refused: set `FORWARDED_ALLOW_IPS` to the proxy's address (SEN-215).
