# Hosting the viewer web app on AWS Lightsail

Task: [SEN-215](https://github.com/han33-dotcom/Sentra/issues/215), part of
[SEN-212](https://github.com/han33-dotcom/Sentra/issues/212). The app runs on one always-on Lightsail
instance with Docker Compose. Caddy in front of it provides HTTPS with automatic certificates. The
instance follows `main`: every 5 minutes it fetches the public repository, and if `main` changed it
builds and starts the new commit, checks `/health` reports that commit, and otherwise returns to the
previous one. GitHub holds no server credentials and the instance needs no inbound SSH for deploys.

Files: `deploy/lightsail/` (`docker-compose.yml`, `Caddyfile`, `deploy.sh`, `setup.sh`, the systemd
timer and service, `web.env.example`).

## Hosting record

Fill these in when the instance is created; they are part of SEN-215's acceptance.

| Item | Value |
|---|---|
| AWS account owner | Mohamad Nasrallah (personal AWS account, promotional credits) |
| Who takes over the account after the project (SEN-198) | _to record_ |
| Team access | IAM group `sentra-admins` (Lightsail full access, cost and credit view, change own password): users `mohamad` and `hasan`. No AWS-wide administrator rights. |
| Region | `eu-central-1` (Frankfurt), the same region as the Supabase project |
| Instance | `sentra-web`, Ubuntu 24.04 LTS, bundle `small_3_0` (2 vCPU, 2 GB RAM, 60 GB disk, public IPv4), US$12/month list price; tag `project=sentra` |
| Static IP | `sentra-web-ip` |
| Firewall | 80 and 443 open; 22 only from Lightsail browser SSH |
| Snapshots | automatic daily snapshot at 01:00 UTC (small extra storage charge) |
| Paid by | AWS promotional credits until _expiry date to record_; then _who pays_ |
| Web address | `https://18-153-144-142.sslip.io` (free wildcard DNS that maps the name to the static IP; no domain to buy or renew). If the static IP changes, the address changes, and the Google redirect URI and `SENTRA_WEB_ORIGIN` must change with it. |

## One-time setup (needs the AWS account and a domain)

1. **Instance** (done on 2026-12-03, see the record above). Lightsail → Create instance → Linux/Unix → OS only → Ubuntu 24.04 LTS → the 2 GB
   plan → name `sentra-web`. Turn on **automatic snapshots** (daily) in its Snapshots tab.
2. **Static IP** (done). Networking → Create static IP → attach to `sentra-web`.
3. **Firewall** (done; instance → Networking → IPv4 firewall): allow HTTP 80 and HTTPS 443. For SSH 22,
   choose **Restrict to Lightsail browser SSH** (or the team's fixed IPs). No other ports.
4. **Web address** (done). `18-153-144-142.sslip.io` already resolves to the static IP, so no DNS
   record is needed. With an own domain later, add an `A` record to the static IP and update the
   Google redirect URI, `SENTRA_WEB_DOMAIN` and `SENTRA_WEB_ORIGIN`.
5. **Google sign-in.** In the Google Cloud project used for sign-in, create an OAuth client of type
   *Web application* with redirect URI `https://<address>/auth/callback`. Do not reuse the Streamlit
   client; the two apps should be revocable separately.
6. **Private settings** (browser SSH into the instance):
   ```text
   sudo install -d -m 700 /etc/sentra-web
   sudo nano /etc/sentra-web/web.env        # from deploy/lightsail/web.env.example
   sudo nano /etc/sentra-web/viewer.toml    # the hosted viewer's secrets TOML (its [viewer] table)
   ```
   `SENTRA_WEB_TEAM_EMAILS` must equal `allowed_emails` in `viewer.toml`. Both files are mode 600;
   `setup.sh` gives `viewer.toml` to the app's container user (uid 10001), which must read it, and
   keeps `web.env` root-only (Docker reads it). Without that, the app stops at start-up and the deploy
   rolls back.
7. **Install and start:**
   ```text
   curl -fsSLO https://raw.githubusercontent.com/han33-dotcom/Sentra/main/deploy/lightsail/setup.sh
   sudo bash setup.sh
   ```
   The script installs Docker, adds 1 GB swap, clones the repository to `/opt/sentra`, installs the
   deploy timer and starts the app.
8. **Check:** open `https://<address>/health` — it shows `{"status":"ok","commit":"<main commit>"}`.
   `http://` redirects to `https://`. Sign in with a team account.

## Which branch the instance follows

By default the instance follows `main` (released work only). While the web app is still being copied
from Streamlit and nobody relies on it, it follows `develop` (decided 2026-12-03), so every merged task
appears within 5 minutes without a release. This is set by a systemd drop-in on the instance:

```text
sudo mkdir -p /etc/systemd/system/sentra-web-deploy.service.d
printf '[Service]
Environment=BRANCH=develop
' | sudo tee /etc/systemd/system/sentra-web-deploy.service.d/branch.conf
sudo systemctl daemon-reload
```

To follow `main` again (planned before officers use the app, SEN-221): remove that file, run
`sudo systemctl daemon-reload`, then `sudo systemctl start sentra-web-deploy`. When run by hand,
`setup.sh` and `deploy.sh` take the same `BRANCH=` variable.

## Operating

- **Deploys:** merge into the followed branch (see above); the instance picks it up within 5 minutes.
  Only one deploy runs at a time; an overlapping run is skipped. To deploy now:
  `sudo systemctl start sentra-web-deploy`. Logs: `journalctl -u sentra-web-deploy`.
- **App logs:** `sudo docker compose -f /opt/sentra/deploy/lightsail/docker-compose.yml logs --tail 100 web`.
- **Roll back:** a failed health check rolls back by itself. To pin an older release, revert it on
  `main` through a PR; the instance follows `main`.
- **Change settings:** edit `/etc/sentra-web/*`, then `sudo /usr/local/bin/sentra-web-deploy --force`.
- **Update the deploy script itself:** after a change under `deploy/lightsail/` reaches `main`, run
  `sudo bash /opt/sentra/deploy/lightsail/setup.sh` again.
- **Rebuild from nothing:** create a new instance from the latest snapshot, or repeat the setup above;
  the app holds no data of its own (everything is in Supabase).
- **Reboot:** Docker restarts both containers, and the timer resumes 1 minute after boot.

Collection is not part of this deployment and stays paused.
