# Deployment

The System Administrator runs **beside the main Fusion app on the same domain**, behind
an nginx reverse proxy, at a sub-path — in production: **`https://fusion.iiitdmj.ac.in/sysadmin/`**.
It needs no change to the main Fusion app.

Three moving parts:

- **Backend** — a Django/DRF app served by **gunicorn on a Unix socket,
  `Backend/sysadmin.sock`** (no TCP port), managed by the **systemd unit `fusion-sysadmin`**.
  nginx forwards `/sysadmin/api/` to that socket. It talks to two Postgres databases (see below).
- **Frontend** — a **static Vite build** (`client/dist/`) served by nginx under `/sysadmin/`.
- **Backup scheduler** — `manage.py run_backup_scheduler`, the **systemd unit
  `fusion-backup-scheduler`**. It runs the schedules set on the Backups page (IST). The web
  app never runs them itself.

The mount path is a single knob — the Vite `base` (`APP_BASE_PATH`). The React Router
`basename`, the API base URL, and the auth-cookie path all derive from it.

---

## Production topology (fusion-vm)

```
https://fusion.iiitdmj.ac.in/sysadmin/        -> client/dist  (nginx static)
https://fusion.iiitdmj.ac.in/sysadmin/api/    -> unix:~/Fusion_System_Administrator/Backend/sysadmin.sock
                                                 (gunicorn, systemd: fusion-sysadmin)

Databases (Postgres):
  fusion_newui_prod   default    -> managed=False ERP tables (shared with main Fusion)
  fusion_system_db    system_db  -> this tool's own tables (operators/auth, backup logs)
```

- Repo checkout: `~/Fusion_System_Administrator`  ·  venv: `~/Fusion_System_Administrator/venv`
- The venv is **Python 3.8**. The backend must load on 3.8: no `list[int]`-style or `A | B` types
  outside annotations, and `from __future__ import annotations` wherever annotations use them.
  CI (`.github/workflows/backend-python38.yml`) checks every pull request on 3.8.
- Single root `.env` at `~/Fusion_System_Administrator/.env` (git-ignored — never edit tracked source on the server).
- Prod tracks the **`theDRB123/Fusion_System_Administrator`** remote via `git pull origin main`.

---

## Updating an existing deployment (the common case)

Run on the prod server. The golden rule:

> **Backend code changed → restart `fusion-sysadmin`, `fusion-backup-scheduler` and `fusion-log-collector`. Frontend code changed → rebuild `client/dist`.**
> A `git pull` alone changes neither the running gunicorn nor the served static bundle.

```bash
cd ~/Fusion_System_Administrator

# 0. Note the current commit for rollback
git rev-parse HEAD

# 1. Pull (ensure the commit is on the branch prod tracks — see "Fork sync" below)
git pull origin main
# If it complains about local edits to settings.py / vite.config.js (old hard-coded
# config), discard them — all config now lives in the root .env:
#   git checkout -- Backend/backend/backend/settings.py client/vite.config.js

# 2. Backend — ONLY if backend files changed
source venv/bin/activate
cd Backend/backend
python manage.py check                 # expect "0 issues"
python ../ops/check_imports.py         # every module loads on the server's Python
#   If either fails, STOP: do not restart. The running service keeps the old code
#   until a restart, and a restart onto code that does not load takes it down.
#   NO ERP migrations: the batch/ERP models are managed=False over existing tables.
#   If the tool's OWN tables changed: python manage.py migrate --database=system_db
sudo systemctl restart fusion-sysadmin fusion-backup-scheduler
sudo systemctl restart fusion-log-collector   # once installed (see "Logs dashboard")
cd ../..

# 3. Frontend — ONLY if client files changed
cd client
npm ci
npm run build                          # reads APP_BASE_PATH=/sysadmin/ from the root .env
# If nginx serves a COPIED dist path (not client/dist directly), sync it:
#   rsync -a --delete dist/ /var/www/fusion-admin/dist/
cd ..
```

Then reload the browser. nginx sends `/sysadmin/` with `Cache-Control: no-cache`, so a
normal reload fetches the new build.

**Verify** (on the server):
```bash
systemctl is-active fusion-sysadmin                                      # active
ls -l ~/Fusion_System_Administrator/Backend/sysadmin.sock                # srwxrwxrwx fusion www-data
# The API through nginx. The box may not reach its own public address, so
# go to 127.0.0.1 with the site's Host header:
curl -sk -o /dev/null -w "%{http_code}\n" -H "Host: fusion.iiitdmj.ac.in" \
  https://127.0.0.1/sysadmin/api/view-roles/                            # 401 (up; wants a login)
curl -sk -o /dev/null -w "%{http_code}\n" -H "Host: fusion.iiitdmj.ac.in" \
  https://127.0.0.1/sysadmin/login                                       # 200 (SPA)
```
There is no TCP port to curl: `127.0.0.1:8001` gives `000`. A bare `/sysadmin/api/` is a
`404` from Django (no route at the API root), not a failure; use a real endpoint as above.
A `502` from nginx means the socket is missing or gunicorn is down.
If an API call fails after a backend change, check the log: `sudo journalctl -u fusion-sysadmin -n 80 --no-pager`.

### Fork sync
Pushes go to the `vikrantwiz02` fork; prod pulls from `theDRB123`. A commit is only
deployable once it's on **`theDRB123/main`** — merge/sync it there first (the usual PR),
or pull the fork directly on prod:
`git pull https://github.com/vikrantwiz02/Fusion_System_Administrator.git main`.

### Rollback
```bash
cd ~/Fusion_System_Administrator
git reset --hard <the HEAD you noted in step 0>
sudo systemctl restart fusion-sysadmin fusion-backup-scheduler   # if backend was affected
cd client && npm ci && npm run build            # if frontend was affected (+ rsync)
```

### Faculty status decides login (one-time, with the deploy that adds it)

From this change on, a faculty member's service status decides their Fusion login:
only **In Service** and **On Lien** keep it; every other status cuts it
(`auth_user.is_active = false`, `globals_extrainfo.user_status = 'ARCHIVED'`). Archive
Faculty has a **Change status** button instead of Archive / Alumni; faculty are never
marked alumni. A change dated in the future is applied on its date at **00:05 IST** by
`fusion-backup-scheduler`, which also catches up once whenever it starts.

1. Deploy as above. The tool's own table changed, so after the pull:
   ```bash
   cd ~/Fusion_System_Administrator/Backend/backend
   python manage.py makemigrations api --merge --noinput   # the server keeps its own merge migrations
   python manage.py migrate --database=system_db
   sudo systemctl restart fusion-sysadmin fusion-backup-scheduler
   ```
   The migration marks every status already recorded on the Faculty Status page as
   applied, so **nobody's login changes on deploy**.
2. Check the scheduler ran the catch-up:
   ```bash
   sudo journalctl -u fusion-backup-scheduler -n 20 --no-pager | grep "Faculty status"
   # Faculty status: 0 account(s) changed
   ```
3. Optional, once: faculty archived earlier as "Alumni" still carry `ALUMNI` in the ERP.
   `2026-12-16-faculty-alumni-to-archived.sql` (kept with the other prod SQL) turns that
   into `ARCHIVED`; login is not changed. Paste it into an open `psql` session on the ERP:
   it starts with `BEGIN;`, prints NOTICE checks, refuses if any such account can still
   log in, and leaves the transaction open for `COMMIT;` or `ROLLBACK;`.
   Until a real status is set they show as **Status not recorded** on Archive Faculty.
4. Look for orange **Login does not match** badges on Faculty Status. Statuses recorded
   before this change (when the page was record-only) did not touch login, so a
   "Retired" may still be able to log in. Save that status again (same date) to apply it,
   or set the right one. A yellow **Not applied yet** means the date has come and the
   scheduler has not run yet (00:05 IST, or when `fusion-backup-scheduler` restarts).
   Statuses recorded earlier with a date still ahead show as Upcoming with a Cancel link,
   and are applied on their date unless cancelled.

### Role history (one-time install, then after manual restores)

The Role History page reads `sysadmin_role_history` in the ERP database. A trigger on
`globals_holdsdesignation` writes it, so role changes made outside the System Admin
(the Fusion app, Django admin, psql) are recorded too.

1. **Deploy the code first** (backend restart as above), including
   `python manage.py migrate --database=system_db` (it adds the table that holds history
   during a restore). The restart also picks up the connection's
   `application_name = fusion_sysadmin`, which is how the page tells
   "System Admin: <operator>" apart from other sources. Until step 2 the page shows
   "Role tracking is not active".
2. **Install once**, as the database user the System Admin connects as (`DB_USER` in
   the root `.env`). That user then owns the history table and the trigger function, and
   it must own `globals_holdsdesignation` to add the trigger. Use the prod SQL file
   (`2026-12-16-role-history-install.sql`, a copy of `Backend/ops/role_history.sql` with
   checks): it opens a transaction, prints the checks, and waits for you to type `COMMIT;`.
   Fusion role changes wait while it is open, so decide quickly. Running it again is safe.
   It loads everyone's current roles once, shown on the page as "Held when tracking started".
3. **Restores from the Backup page keep the history.** It is copied to `system_db` before
   `pg_restore` and merged back afterwards. Any problem with that step shows as a yellow
   note under the restore on the Backup page; the restore itself is not marked failed.
4. **After any restore done outside the System Admin** (a manual `pg_restore`, a server
   rebuild), or if the page shows **"Role tracking is not active"**, run
   `python manage.py role_history_repair` (from `Backend/backend`, venv active). It
   reinstalls the trigger, merges back any history an unfinished restore left saved in
   `system_db`, and writes the removed/assigned rows that bring history in line with the
   roles held now.

---

### Logs dashboard (one-time setup)

The Logs page (System → Logs) shows errors, requests, logins and admin actions for Fusion
and the System Admin. A small service, `fusion-log-collector`, reads the system journal
and nginx's JSON access log every 5 seconds into `system_db` (tables `logs_*`, kept 30
days). Passwords, tokens and OTPs are masked before anything is stored.

1. **Deploy the System Admin** as above, including
   `python manage.py migrate --database=system_db` (adds the `logs_*` tables), the
   backend restart and the client rebuild. Also check that Fusion's errors reach the
   journal: `sudo systemctl cat fusion-client-backend` must not send stderr elsewhere
   (no `StandardError=` and no `--error-logfile` in its `override.conf`).
2. **nginx**: apply `Backend/ops/nginx/logs-dashboard.conf` (it says where each part
   goes). Before saving, check each location you add `proxy_set_header` to: if it had
   none before, it was inheriting the server block's `Host` / `X-Forwarded-*` lines, and
   adding one line stops that inheritance — copy those lines into the location too
   (`nginx -t` does not catch this; Django would answer 400 to every request). Then:
   ```bash
   sudo cp /etc/nginx/sites-available/fusion ~/fusion.nginx.bak      # before editing
   sudo nginx -t && sudo systemctl reload nginx
   curl -s --resolve fusion.iiitdmj.ac.in:443:127.0.0.1 --max-time 10 -o /dev/null -w '%{http_code}\n' https://fusion.iiitdmj.ac.in/api/auth/me     # not 400
   curl -s --resolve fusion.iiitdmj.ac.in:443:127.0.0.1 --max-time 10 -o /dev/null -w '%{http_code}\n' https://fusion.iiitdmj.ac.in/sysadmin/api/   # not 400
   sudo tail -n 2 /var/log/nginx/fusion_access.json.log            # JSON lines arrive
   ```
   A 400 means a location lost its headers: restore `~/fusion.nginx.bak` and reload.
3. **Install the collector service**:
   ```bash
   sudo cp Backend/ops/systemd/fusion-log-collector.service /etc/systemd/system/
   sudo systemctl daemon-reload
   sudo systemctl enable --now fusion-log-collector
   systemctl is-active fusion-log-collector                       # active
   sudo journalctl -u fusion-log-collector -n 20 --no-pager        # no repeating errors
   ```
   It runs as `fusion` with the `systemd-journal` and `adm` groups, so it reads the
   journal and nginx's logs without sudo. One copy only: it holds
   `Backend/backups/.log-collector.lock`. On first start it reads the last 10 minutes of
   the journal and the whole JSON access log.
4. **Deploy the Fusion change** (structured logging, the "login failed" line and error
   logging in examination and academic procedures) with `~/deploy.sh`. Until then the
   page shows "No Fusion errors yet — Fusion structured logging is not deployed"; requests
   and health still work. After it, check `grep -n DEBUG Fusion/settings/production.py`
   in the Fusion checkout: prod should not run with `DEBUG = True`.
5. **Check the page**: every pill in the health strip is green (the nightly NAS backup is
   amber when the Dell share was not mounted), a test 404 (open
   `https://fusion.iiitdmj.ac.in/no-such-page`) shows on the Requests tab within seconds,
   and there is no "Log collector is not running" banner.

Settings (root `.env`, all optional): `LOGS_NGINX_JSON_PATH`, `LOGS_NIGHTLY_BACKUP_LOG`
(default `/home/fusion/db_backups/backup.log`), `LOGS_RETENTION_DAYS` (30),
`LOGS_SERVER_IPS` (the server's own addresses, left out of per-IP login counts) and
`LOGS_JOURNAL_UNITS` (`unit=app,...`). After a backend change, restart
`fusion-log-collector` too.

`api/migrations/0012_merge_0008_merge_20261118_2214_0011_logs.py` exists **only on the
server** (it joins a server-only migration to `0011_logs`). Keep it: deleting it breaks
`migrate`.

### User activity audit (one-time setup)

The **User activity** tab on the Logs page shows every login and every write in Fusion and
the System Admin: who, which role they used (and whether they really held it), and the
exact values each write changed in the database. A trigger on every ERP table records the
changed values, so changes made outside the website (a `manage.py` command, `psql`, a
script) are recorded too, marked "Outside the website" with the database user and address.
Data is kept on this server for a year (`AUDIT_RETENTION_DAYS`, 365), then moved to the
NAS. Just after midnight (from 00:10 IST) a "seal" email records the finished day's count
and chain hash; keep those emails, they prove the audit was not edited later (see
"Checking the audit" below).

Order matters: Fusion and its client first, so writes arrive tagged with who made them.

1. **Deploy Fusion** (branch `feat/audit-context`: tags each database connection with the
   acting user and role, logs one line per login and write) and **the Fusion client**
   (branch `feat/role-header`: sends the role the user picked) with `~/deploy.sh`.
2. **Pull the System Admin** and update its tables:
   ```bash
   cd ~/Fusion_System_Administrator && git pull
   cd Backend/backend
   python manage.py makemigrations api --merge --noinput    # joins the server-only 0012 merge to 0012_audit
   python manage.py migrate --database=system_db            # adds logs_user_action, logs_audit_change, logs_audit_seal
   python manage.py check
   sudo systemctl restart fusion-sysadmin fusion-log-collector
   ```
   Rebuild the client as in "Updating an existing deployment" (step 3).
3. **Settings** in the root `.env`, then restart `fusion-log-collector`:
   ```
   AUDIT_SEAL_EMAIL=<who receives the nightly seal email>
   AUDIT_ARCHIVE_DIR=/mnt/dell_backup/fusion-audit      # must exist on the NAS share
   ```
   Optional: `AUDIT_RETENTION_DAYS` (365), `AUDIT_ARCHIVE_TIMEOUT` (600 s for the NAS copy),
   `EMAIL_TIMEOUT` (30 s), `AUDIT_WARN_TABLE_BYTES` (2 GB),
   `AUDIT_WARN_FREE_BYTES` (5 GB), `AUDIT_EARLY_ARCHIVE_FREE_BYTES` (3 GB: below this much
   free disk the oldest month goes to the NAS early). Nothing is deleted from this server
   until its archive file has been written to the NAS and read back.
4. **Install the trigger**, as the database user the System Admin connects as (`DB_USER`
   in the root `.env`; it must own the ERP tables, as for Role history):
   ```bash
   cd ~/Fusion_System_Administrator/Backend/backend
   python manage.py audit_install
   # Audit installed. Newly covered: N table(s). Not covered: none.
   ```
   Running it again is safe. A table busy for more than 5 seconds, or one this user does
   not own, is skipped and listed under "Not covered"; fix that and run it again. Tables named in "Not covered" also show as an
   amber **Audit** pill on the Logs page.
5. **After every Fusion migrate**, new tables need the trigger too. Add this line to
   `~/deploy.sh` (and its master copy `~/Desktop/deploy.sh`) right after Fusion's
   `migrate`:
   ```bash
   (cd ~/Fusion_System_Administrator/Backend/backend && ~/Fusion_System_Administrator/venv/bin/python manage.py audit_install) \
     || echo "!!! audit_install failed: run it by hand (DEPLOYMENT.md, User activity audit)"
   ```
   The `|| echo` matters: `deploy.sh` stops on any error, and an audit problem must not
   leave Fusion half-deployed (migrated but not restarted).
6. **journald must not drop the action lines.** A bulk upload logs many lines in a second;
   journald's default rate limit would drop some. Raise it:
   ```bash
   sudo mkdir -p /etc/systemd/journald.conf.d
   printf '[Journal]\nRateLimitIntervalSec=30s\nRateLimitBurst=20000\n' | sudo tee /etc/systemd/journald.conf.d/fusion.conf
   sudo systemctl restart systemd-journald
   ```
   If lines are still dropped, the Audit pill says "journald dropped N log lines".
7. **Check**: change something small in Fusion (for example your own profile), then open
   Logs → User activity. The write shows with your role, and opening the row shows the old
   and new values. Logs → User activity → Data changes lists it as "Website". The
   **Audit** pill turns green within a minute.

**Checking the audit.** The collector rechecks the hash chain every hour and compares
every kept day with its seal; a mismatch turns the Audit pill red. To check by hand, or to
prove a day against its seal email (kept off this server, so it still counts if someone
rewrote the database):
```bash
python manage.py audit_verify --full
python manage.py audit_verify --day 15-12-2026 --hash <chain hash from that day's email>
```
It prints what matches and exits 1 on any mismatch.

**After a database restore** (from the Backup page or by hand), run
`python manage.py audit_install` again. Recorded history lives in `system_db` and is not
touched by an ERP restore.

### Importing the institute employee list

`import_employees` brings faculty and staff in line with the institute's list
(CSV columns `kind, pf_no, title, name, designation, department, gender, email,
phone, status, source`). It needs Fusion's globals migration 0016 (PF No.), so
deploy Fusion first. No email is sent to anyone.

```bash
python manage.py import_employees ~/employees.csv            # dry run: report only
python manage.py import_employees ~/employees.csv --apply --by <your username>
```

- Matching: PF No., then email, then the username in an @iiitdmj.ac.in email,
  then the exact name. Rows matched by name only are skipped until you check
  them in the dry run and rerun with `--accept-name-matches`.
- A later status cancels a scheduled return (Returns on) dated after it.
- Names are never overwritten; an @iiitdmj.ac.in email is never replaced by a
  personal one; a staff designation that gives module access is not assigned.
- The status is recorded as a change dated the run day, so login follows it.
- New accounts get an unusable password: set one with Reset Password.
- SKIP lines need a decision (personal email, unknown gender, kind mismatch).

### Renaming the prod databases

The ERP database `fusion_newui_prod` becomes `fusion_prod_academic` and the System Admin
database `fusion_system_db` becomes `fusion_prod_sysadmin`. Postgres renames a database in
place (no copy, no data change), but nobody may be connected while it does, so Fusion and
System Admin are down for a few minutes.

1. **Before the downtime**, deploy the System Admin version that has
   `rename_database_refs` (it changes nothing by itself). Then list every file that names
   the old databases. This only reads:
   ```bash
   sudo grep -rIl --exclude-dir={node_modules,.git,venv,dist,backups,__pycache__} \
     -e fusion_newui_prod -e fusion_system_db \
     ~ /etc/systemd/system /etc/nginx /etc/cron.d /etc/postgresql 2>/dev/null
   crontab -l | grep -n -e fusion_newui_prod -e fusion_system_db
   sudo crontab -l | grep -n -e fusion_newui_prod -e fusion_system_db
   ```
   Expect at least System Admin's `.env` (`DB_NAME`, `SYSTEM_DB_NAME`), Fusion's database
   settings, and `~/db_backup.sh` (the nightly NAS dump). Each one gets the new name in
   step 4.
2. **Stop everything that connects**: the Fusion backend, `fusion-sysadmin`,
   `fusion-backup-scheduler`, `fusion-log-collector`, and make sure no `pg_dump` is running.
3. **Rename**: open `sudo -u postgres psql -d postgres` (not the database being renamed) and
   paste `sql/2026-12-16-rename-prod-databases.sql`. It refuses while anyone is still
   connected and lists who. On `ALL OK`, type `COMMIT;`.
4. **Point the config at the new names**: copy each file from step 1 to `<file>.bak-rename`
   first, then replace the names in it.
5. **Start** the services again, then move the backup history to the new names (a dry run
   first):
   ```bash
   python manage.py rename_database_refs --from fusion_newui_prod --to fusion_prod_academic
   python manage.py rename_database_refs --from fusion_newui_prod --to fusion_prod_academic --apply
   python manage.py rename_database_refs --from fusion_system_db --to fusion_prod_sysadmin --apply
   ```
   Without this, the Backups page splits the history in two and the saved schedule is
   skipped (its database name is no longer configured). Old dump files stay where they
   are; each backup row keeps its own file path.
6. **Check**: log in to Fusion, open Backups (both databases listed under the new names,
   old backups still there and restorable), run one manual backup, and check that the
   scheduler log shows the schedule loaded.

**To undo**: stop the services, rename back the same way (swap the names in the SQL file),
put the `.bak-rename` files back, start the services, and run `rename_database_refs` with
`--from` and `--to` swapped.

---

## First-time setup

### 1. Databases
Both databases must exist on the Postgres server, owned by the app DB user:
```sql
CREATE DATABASE fusion_newui_prod OWNER fusion_admin;   -- or reuse the main Fusion ERP DB
CREATE DATABASE fusion_system_db  OWNER fusion_admin;
```
`fusion_newui_prod` holds the ERP tables (`managed=False` — shared with main Fusion, not
created by this tool). `fusion_system_db` holds this tool's own tables.

### 2. Root `.env`
Single `.env` at the repository root (git-ignored). `settings.py` reads it (root first,
then `Backend/.env`); the Vite build reads `APP_BASE_PATH` from it too. Real process env
vars still override.

```ini
DEBUG=False
SECRET_KEY=<strong random secret>
ALLOWED_HOSTS=fusion.iiitdmj.ac.in
APP_BASE_PATH=/sysadmin/          # sub-path the SPA is served under (also used by the build)
AUTH_COOKIE_PATH=/sysadmin        # scope the auth cookie to the mount path

# Main ERP database (managed=False models read/write here)
DB_NAME=fusion_newui_prod
DB_USER=fusion_admin
DB_PASSWORD=...
DB_HOST=127.0.0.1
DB_PORT=5432

# This tool's own database (operators/auth + backup/restore/schedule/health logs)
SYSTEM_DB_NAME=fusion_system_db
SYSTEM_DB_USER=fusion_admin
SYSTEM_DB_PASSWORD=...
SYSTEM_DB_HOST=127.0.0.1
SYSTEM_DB_PORT=5432

# Email (used by reset-password and batch mailing) — required
EMAIL_HOST_USER=...
EMAIL_HOST_PASSWORD=...
EMAIL_TEST_USER=...

# Optional
# TOKEN_TTL_HOURS=12
# REDIS_URL=redis://127.0.0.1:6379/0     # shared login-throttle across gunicorn workers
# IAM_TRUSTED_PROXIES=127.0.0.1,::1      # who may set X-Forwarded-For; add nginx if it is on another host
# BACKUP_ENCRYPTION_KEY=<Fernet key>     # encrypt backup dumps at rest
```
`DEBUG=False` auto-enables `Secure` cookies + HTTPS security headers. The SPA and API are
same-origin, so no CORS config is needed.

### 3. Backend
```bash
cd Backend/backend
python manage.py migrate --database=system_db          # build system_db schema (tool tables)
python manage.py createsuperuser --database=system_db  # create an operator account
```
Run it under systemd — `/etc/systemd/system/fusion-sysadmin.service` (as on fusion-vm,
plus the system directories on `PATH`; see below):
```ini
[Unit]
Description=Fusion System Administrator Django Server
After=network.target

[Service]
User=fusion
Group=www-data
WorkingDirectory=/home/fusion/Fusion_System_Administrator/Backend/backend
Environment="PATH=/home/fusion/Fusion_System_Administrator/venv/bin:/usr/local/bin:/usr/bin:/bin"
ExecStart=/home/fusion/Fusion_System_Administrator/venv/bin/gunicorn \
    --workers 3 \
    --bind unix:/home/fusion/Fusion_System_Administrator/Backend/sysadmin.sock \
    backend.wsgi:application
Restart=always
RestartSec=5

[Install]
WantedBy=multi-user.target
```
- **`Group=www-data`** makes the socket `fusion:www-data`, so nginx (which runs as
  `www-data`) can connect to it. gunicorn creates the socket on start and removes it on stop.
- **`PATH` must include the system directories.** Backup and restore run `pg_dump` and
  `pg_restore` by name, and `Environment="PATH=..."` *replaces* the PATH. With only the
  venv's `bin` on it, they are not found. After changing the unit:
  `sudo systemctl daemon-reload && sudo systemctl restart fusion-sysadmin`.
```bash
sudo systemctl daemon-reload
sudo systemctl enable --now fusion-sysadmin
```
Requirements on the box: `pg_dump`/`pg_restore` on `PATH` (backup/restore), and both
databases present.

### 3b. The identity sync — install the timer, it is not built in

Nothing in this service schedules `sync_identity`; the APScheduler here runs backups
only. Without a timer the projection freezes, and the symptom is not an error — it is
a designation assigned this morning that never reaches any service.

```bash
sudo cp Backend/ops/systemd/fusion-iam-*.{service,timer} /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable --now fusion-iam-sync.timer fusion-iam-freshness.timer
systemctl list-timers 'fusion-iam-*'
```

- **`fusion-iam-sync.timer`** — every 10 minutes, `Persistent=true` so it catches up
  after downtime rather than leaving an hour-old projection.
- **`fusion-iam-freshness.timer`** — every 15 minutes, runs
  `sync_identity --status --max-age 1800`, which **exits 1** past the limit. Point the
  monitor at `systemctl is-failed fusion-iam-freshness`: a dead sync timer is silent
  otherwise, and silence is the failure mode that costs you a day.

A run that would deactivate more than 2% of the people it just read is **refused**,
because a truncated ERP read looks exactly like a mass resignation. The unit fails,
the next tick retries, and nobody is locked out. If the departure is genuine, run it
once by hand with `--force-deactivate`.

Two things do not need the timer, by design: a **password** changed in the ERP works
at the next login (the hash check falls back to a live read and repairs the copy), and
a **designation** is re-read on login as well. The timer is what keeps everyone else's
rows current between logins.

### 3c. The backup scheduler — install the service

Scheduled backups (Backups → Schedule) are run by one dedicated process, not by the web
app: every gunicorn worker would otherwise run each backup. Install it once:

```bash
sudo cp Backend/ops/systemd/fusion-backup-scheduler.service /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable --now fusion-backup-scheduler
systemctl is-active fusion-backup-scheduler                    # active
cd Backend/backend && ../../venv/bin/python manage.py run_backup_scheduler --list
```

- **Times are IST** (hour/minute, weekday, day of month and custom cron).
- **Within a minute**: the service reloads the schedules every minute, so a saved,
  edited, paused or deleted schedule takes effect without a restart.
- **One copy only**: it holds `Backend/backups/.backup-scheduler.lock`; a second copy exits
  with "Another backup scheduler holds …".
- **Missed runs**: a run missed while the service was down is made up if it comes back
  within an hour.
- **Logs**: `sudo journalctl -u fusion-backup-scheduler -n 50 --no-pager` shows each run
  ("Scheduled backup OK for … bytes" or the failure); the Backups page shows the record.
- Its unit lists `/usr/bin` on `PATH` for `pg_dump` (see the note on `PATH` above).

### 4. Frontend build
```bash
cd client
npm ci
npm run build                 # emits client/dist/ referencing /sysadmin/assets/…
```

### 5. nginx — add to the existing `fusion.iiitdmj.ac.in` server block
As in `/etc/nginx/sites-available/fusion` on fusion-vm:
```nginx
# Fusion System Administrator API
location ^~ /sysadmin/api/ {
    rewrite ^/sysadmin/api(.*)$ /api$1 break;     # strips the /sysadmin prefix
    proxy_pass http://unix:/home/fusion/Fusion_System_Administrator/Backend/sysadmin.sock:;
    proxy_set_header Host $host;
    proxy_set_header X-Real-IP $remote_addr;
    proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;
    proxy_set_header X-Forwarded-Proto https;
    proxy_set_header X-Forwarded-Host $host;
    proxy_redirect off;
    proxy_set_header X-Script-Name /sysadmin/api;
    proxy_read_timeout 600s;                      # backups/restores and large ERP reads
    proxy_connect_timeout 600s;
}

# Fusion System Administrator SPA (static build)
location ^~ /sysadmin/ {
    add_header Cache-Control "no-cache" always;   # a new build is picked up on reload
    alias /home/fusion/Fusion_System_Administrator/client/dist/;
    try_files $uri $uri/ /sysadmin/index.html;
}
# ...existing main Fusion locations (/, /accounts/, /admin/, /api, ...) unchanged
```
- `^~` keeps these prefixes ahead of the main app's regex `location`s (for example the
  one that proxies `/api`), so `/sysadmin/api/...` is not sent to the main Fusion backend.
- The trailing `:` in `proxy_pass http://unix:...sock:;` ends the socket path; the
  rewritten URI (`/api/...`) is passed on as is.
- Test and reload: `sudo nginx -t && sudo systemctl reload nginx`.
Live at **`https://fusion.iiitdmj.ac.in/sysadmin/login`**.

---

## Notes

- **Same-origin is required for the auth cookie.** The httpOnly `auth_token` cookie is only
  sent when the SPA and API share an origin — the nginx layout above guarantees that. Don't
  split them across hosts/ports.
- **Operators are separate from ERP users.** Admin login authenticates against
  `fusion_system_db` (operators you create), not the ERP `auth_user`. See `backend/routers.py`.
- **`reset_password` emails the real user** and stores only the password hash — never plaintext.
- **Upcoming Batches writes the shared ERP DB** (`fusion_newui_prod`): batches/students
  created there are the same records the main Fusion uses.
- **To use a different mount path**, change `APP_BASE_PATH`, `AUTH_COOKIE_PATH`, and the two
  nginx `location` blocks (including the `rewrite` and `X-Script-Name`) consistently.
