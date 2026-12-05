<p align="center">
  <h1 align="center"><img src="webui/static/favicon.svg" alt="" width="32" height="32"> KickHarvest</h1>
  <p align="center">Fork of <a href="https://github.com/DevDocc/KickHarvest">DevDocc/KickHarvest</a> (upstream: <a href="https://github.com/Ab-code520/kick-miner-pro">kick-miner-pro</a>) — AFK Kick.com drop, XP &amp; followed-channel farmer with campaign queue, exclusion, priority watch order, followed-only mode, and daily rewards</p>
</p>

<p align="center">
  <img src="assets/dashboard.png" alt="KickHarvest Web UI" width="800">
</p>

---

## What Changed

- 🎯 **Campaign Queue, Exclude &amp; Completion** — Mine This / + Queue ordering, an **Exclude** toggle to ignore unwanted campaigns (hidden from Main and skipped by the farmer), and automatic **Finished** marking/dimming once watch time is complete
- ⭐ **Followed Channels Priority, Fallback &amp; Followed-Only Mode** — Fetch and rank your followed channels in Settings (`#1, #2, #3...`); automatically watch your highest-priority live followed channel when no drop campaigns remain, or enable **Followed channels only** in Settings to skip drop campaigns completely while still auto-claiming daily/weekly rewards
- 📺 **Live Watch Override (`Watch` / `Leave`)** — Lists currently live followed channels with their game/category in **Main → Channels**; click **Watch** to stay on any streamer until they go offline or you click **Leave** (uninterrupted by new drop campaigns)
- 🔁 **Auto-switch on offline / category change** — Checks the active streamer every 2 minutes via Kick's channel API and switches automatically if they go offline or change game
- 🎨 **UI, Images &amp; Theme Improvements** — Dedicated **My Profile** panel, drop reward thumbnails in both Main &amp; Inventory, neutral charcoal dark theme, working category search filter, instant optimistic UI updates, and EN/TR/ZH localization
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
│   └── static/        # JS/CSS/SVG + i18n/{en,tr,zh}.json
├── Dockerfile
└── requirements.txt
```

## Changelog

### v1.3.0 (xmrea fork)

  - ✨ Campaign Queue & Exclude toggle in Inventory (hidden from Main & skipped by farmer)
  - ✨ Followed Channels Priority in Settings with one-time cached fetch & priority ordering
  - ✨ Followed Fallback when no drop campaigns remain (continues scanning for new campaigns & claiming challenges)
  - ✨ Followed Channels Only mode in Settings to skip drop campaigns and watch live followed channels by priority (stays idle when none are live) while still auto-claiming daily/weekly rewards
  - 📺 Live followed channels in Main → Channels with Watch / Leave override (uninterrupted by new drop campaigns until offline or Leave)
  - 🖼️ Fixed drop reward image loading and added reward thumbnails to drop cards in Inventory
  - ✅ Completed campaigns hidden from Main's Active Campaigns list, dimmed in Inventory, and marked as Finished
  - 🎨 Split Cookie Status and My Profile panels, neutral charcoal dark theme, and improved responsive layout
  - ⚡ Instant optimistic UI updates, fixed Inventory category search filtering, and clean profile/campaign reset when clearing cookies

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
