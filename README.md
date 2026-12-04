<p align="center">
  <h1 align="center">KickHarvest</h1>
  <p align="center">Fork of <a href="https://github.com/DevDocc/KickHarvest">DevDocc/KickHarvest</a> (upstream: <a href="https://github.com/Ab-code520/kick-miner-pro">kick-miner-pro</a>) — AFK Kick.com drop, XP &amp; followed-channel farmer with campaign queue, exclusion, priority watch order, and daily rewards</p>
</p>

<p align="center">
  <img src="assets/dashboard.png" alt="KickHarvest Web UI" width="800">
</p>

---

## What Changed From Upstream

- 🎯 **Campaign Queue &amp; Exclude** — Mine This / + Queue ordering, plus an **Exclude** toggle to ignore unwanted campaigns (hidden from Main and skipped by the farmer)
- ⭐ **Followed Channels Priority &amp; Fallback** — Fetch and rank your followed channels in Settings (`#1, #2, #3...`); when no active drop campaigns remain, automatically watches your highest-priority live followed channel while still checking for new campaigns and claiming daily/weekly rewards
- 📺 **Live Watch Override (`Watch` / `Leave`)** — Lists currently live followed channels with their game/category in **Main → Channels**; click **Watch** to temporarily watch any streamer until they go offline, a new campaign starts, or you click **Leave**
- 🔁 **Auto-switch on offline / category change** — Checks the active streamer every 2 minutes via Kick's channel API and switches automatically if they go offline or change game
- ⚡ **UI &amp; Resource Improvements** — Dedicated **My Profile** panel, instant optimistic UI updates in Inventory, optimization, EN/TR/ZH localization
- 🐳 **Docker &amp; Render Ready** — Run locally/on VPS via `docker-compose.yml` (`127.0.0.1:3200`) or deploy directly via `Dockerfile` (e.g. Render.com)

---

## Quick Start (VPS)

### 1. Clone &amp; Start

```bash
git clone https://github.com/xmrea/KickHarvest.git
cd KickHarvest
mkdir -p data
docker compose up -d --build
```
### 2. Access the Web UI (SSH Tunnel)

From your local PC:
```bash
ssh -L 3200:127.0.0.1:3200 user@your-vps-ip
```
Then open http://localhost:3200.

### 3. Add Your Kick Cookies

1.  Install Get cookies.txt LOCALLY (Chrome / Firefox).
2.  Log in to Kick.com and export cookies in Netscape cookies.txt format.
3.  Open Settings → Kick Cookies in the Web UI (http://localhost:3200) and
    either upload cookies.txt or paste its contents and click Save Cookies
    (stored write-only in ./data/cookies.txt). (Or copy via scp cookies.txt
    user@your-vps-ip:~/KickHarvest/data/cookies.txt and click Settings → Reload
    → Start Mining.)

If /app/data/cookies.txt exists (e.g. Docker secret), the Kick Cookies section
is hidden and /api/cookies POST/DELETE return 403.

## Environment Variables

| Variable        | Description            | Default     |
| --------------- | ---------------------- | ----------- |
| `PORT`          | Web UI port            | `3200`      |
| `KICK_DATA_DIR` | Data directory         | `/app/data` |
| `TZ`            | Timezone               | `UTC`       |
| `HTTP_PROXY`    | HTTP proxy (optional)  | \-          |
| `HTTPS_PROXY`   | HTTPS proxy (optional) | \-          |

## Project Structure

```bash
KickHarvest/
├── src/
│   ├── client.py      # Kick API + TLS fingerprint
│   ├── farmer.py      # Scheduling & watch logic
│   ├── state.py       # State management
│   ├── cookies.py     # Cookie parser & validator
│   └── web/app.py     # Flask API
├── webui/
│   ├── templates/     # HTML
│   └── static/        # JS/CSS + i18n/{en,tr,zh}.json
├── Dockerfile
└── requirements.txt
```

## Changelog

### v1.2.0 (xmrea fork)

  - ✨ Campaign Exclude button in Inventory (hidden from Main & skipped by
    farmer)
  - ✨ Followed Channels Priority in Settings with one-time cached fetch &
    priority ordering
  - ✨ Followed Fallback when no drop campaigns are active (continues scanning
    for new campaigns & claiming challenges)
  - ✨ Live followed channels in Main → Channels with Watch / Leave toggle &
    category display
  - 🎨 Split Cookie Status and My Profile into separate panels
  - ⚡ Instant optimistic UI updates and optimization

### v1.0.3

  - ✨ TLS fingerprint bypass (Chrome 120)
  - ✨ Version auto-check
  - ✨ Multi-arch Docker build (amd64 + arm64)
  - 🔧 Fix progress not updating
  - 🔧 Fix status display
  - ⚡ Optimize user_event timing (60s)

### v1.0.1

  - ✨ Initial release
  - ✨ Smart priority scheduling
  - ✨ Auto-claim rewards
  - ✨ Web control panel
  - ✨ Multi-account support

## License

[MIT License](LICENSE)
