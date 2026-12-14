# Home server (Windows laptop)

The whole stack runs in Docker on a Windows laptop that stays on: the database, Phoenix, the UI,
the A2A agents and the nightly refresh. Friends reach only the UI, over Tailscale.
Data moves from the Mac with a backup; nothing is recomputed.

## 1. Windows

1. **WSL2 and Docker Desktop.** In an admin PowerShell: `wsl --install`, then restart. Install
   Docker Desktop (WSL2 backend). In its settings: *Start Docker Desktop when you sign in*.
2. **Memory for WSL.** Create `%UserProfile%\.wslconfig`:

   ```ini
   [wsl2]
   memory=20GB
   swap=8GB
   ```

   Then `wsl --shutdown` and start Docker Desktop again. The database needs ~3 GB of shared
   buffers for the vector index (`DB_SHARED_BUFFERS` in `.env`) plus the models on CPU.
   **Disk:** the database volume, the images and the build cache share Docker's virtual disk.
   Give it at least 3× the database size plus ~30 GB for images (Docker Desktop → Settings →
   Resources → disk limit); when it fills up, Postgres stops ("No space left on device").
   `docker builder prune -af` and `docker image prune -f` free space safely; never
   `docker volume prune` or `docker system prune --volumes` (they delete the database).
3. **Never sleep.** In an admin PowerShell — on power (`ac`) and on battery (`dc`), so a short
   power cut or a loose cable does not put it to sleep:

   ```powershell
   powercfg /change standby-timeout-ac 0
   powercfg /change standby-timeout-dc 0
   powercfg /change hibernate-timeout-ac 0
   powercfg /change hibernate-timeout-dc 0
   powercfg /hibernate off
   powercfg /setacvalueindex SCHEME_CURRENT SUB_BUTTONS LIDACTION 0
   powercfg /setdcvalueindex SCHEME_CURRENT SUB_BUTTONS LIDACTION 0
   powercfg /setactive SCHEME_CURRENT
   ```

   The `LIDACTION` lines make closing the lid do nothing. Turning the screen off is fine.
   - **Modern Standby laptops** (`powercfg /a` lists "Standby (S0 Low Power Idle)") still drop
     into a low-power state when idle, which stops Docker and the network. Keep the screen
     settings as they are, and in Settings → System → Power: *Screen and sleep* → **Never** for
     both; if it still sleeps, check what put it to sleep with `powercfg /systemsleepdiagnostics`
     (it writes an HTML report) and send me the report.
   - **Windows Update** restarts the machine now and then; set *Active hours* (Settings →
     Windows Update → Advanced options) to cover the night run (e.g. 01:00–07:00) — and the
     services come back by themselves anyway (below).
4. **Back after a power cut.** In the BIOS/UEFI, set *Power on after AC loss* (the name varies:
   *AC Recovery*, *Restore on AC Power Loss*).
5. **Sign in by itself.** Use Sysinternals *Autologon* (stores the password encrypted), so
   Docker Desktop starts after a reboot without anyone at the keyboard.

## 2. The project

In the WSL (Ubuntu) terminal:

```bash
git clone https://github.com/ChenPortsia/knesset_analyst_agent.git
cd knesset_analyst_agent
```

Copy `.env` from the Mac **without git** (it holds the secrets), e.g. over Tailscale
(`tailscale file cp .env <server>:` on the Mac, `tailscale file get .` on the server) or a USB
stick. Keep the same database passwords: the roles are created from them, and the dump does not
carry roles. Then, in the server's `.env`:

```
# the orchestrator runs inside docker here: reach the agents by their service names
AGENT_ANALYST_MODE=a2a
AGENT_RESEARCHER_MODE=a2a
AGENT_ANALYST_URL=http://agent-analyst:9101
AGENT_RESEARCHER_URL=http://agent-researcher:9102
```

## 3. Move the data (backup → restore)

On the Mac:

```bash
make backup
```

It prints the folder, e.g. `backups/2026-12-01_2130` (the knesset and Phoenix dumps, a manifest
of row counts, the `.env` variable names). Copy that folder to the server's `backups/`.

On the server:

```bash
make up                                  # a fresh database: roles and schemas from sql/000_init.sql
docker compose --profile a2a up -d       # the A2A agents
make restore DIR=backups/2026-12-01_2130 # asks for the database name, then checks every count
make warm                                # the vector index into memory
make status
```

`restore` ends with "every count matches the backup", or lists what differs. Then run
notebook 12 (post-restore checks).

## 4. Remote access with Tailscale (only the UI)

1. Install Tailscale for Windows on the server and sign in. In the admin console, give the
   machine the tag `tag:knesset`.
2. Publish the UI to the tailnet (HTTPS, Tailscale's certificate), in PowerShell:

   ```powershell
   tailscale serve --bg 8000
   ```

   The UI is then at `https://<machine>.<tailnet>.ts.net`. Ports stay bound to 127.0.0.1, so
   Phoenix (6006), the database (5432) and the agents (9101/9102) are not reachable from the
   tailnet.
3. Invite friends to the tailnet (or *Share* the machine with them) and apply the access
   policy in `deploy/tailscale-acl.hujson`: friends reach only port 443 of `tag:knesset`.
4. Give each friend a UI account:

   ```bash
   docker compose exec app knesset user add friend@example.com --name "Friend"
   ```

### Or: Cloudflare Tunnel + Access

Without Tailscale on the friends' devices: a Cloudflare Tunnel (`cloudflared tunnel run`) to
`http://localhost:8000` on a domain you own, and a Cloudflare Access application with an email
allowlist in front of it. The UI's own login still applies.

### After a reboot: nothing to do

Every service has `restart: unless-stopped`: after a reboot, once Docker Desktop starts (step 5
above signs in by itself), the database, Phoenix, the UI, the scheduler and the agents start by
themselves. The data lives in the Docker volume and survives reboots: **do not run `make
restore` or `make backup` again** — the restore is only for moving the data to a new machine.
To check that all is up:

```bash
docker compose ps
make status
```

A service you stopped yourself (`docker compose stop ui`) stays stopped until `make up`.
(The first time after this change: run `make deploy` once, so the containers get the policy.)

## 5. Updating the code

The code is copied into the images when they are built (not mounted), so a change on the Mac
reaches the server as: push → pull → rebuild → restart. The database volume is untouched.

1. On the Mac: commit, and merge the change into `main` (the server tracks `main`).
2. On the server, in the WSL terminal, in the project folder:

   ```bash
   make deploy
   ```

   It pulls `main` (fast-forward only), rebuilds the images and restarts the services that
   changed (UI, scheduler, A2A agents), applies new `sql/NNN_*.sql` migrations, and prints the
   status. Only the code layer is rebuilt unless `pyproject.toml` or `uv.lock` changed (then
   the dependencies too: a few minutes). The UI is down for the seconds of its restart, then
   warms its search models in the background.
3. If the change touched dbt models: `docker compose exec app knesset dbt build` (or wait for
   the nightly run). If it added variables to `.env.example`: add them to the server's `.env`
   by hand (it is not in git), then `make deploy` again.

Avoid deploying around 03:30 (the nightly refresh) and on Sunday 04:15 (the backup). Before a
migration that changes or drops data, run `make backup` first. Old images pile up on Docker's
disk: `docker image prune -f` now and then (never `docker volume prune`).

## 6. Running

- Nightly at 03:30 the scheduler runs `knesset daily` (an Israeli IP: the home connection);
  a failed step emails the admin (`ALERT_*` in `.env`).
- Sunday 04:15 it runs `knesset backup` into `./backups` (the newest 4 kept). Copy them off the
  machine too, e.g. by pointing a OneDrive/Google Drive folder at `backups/`.
- Notebook 11 shows the nightly runs; `/admin` in the UI shows usage and feedback.
