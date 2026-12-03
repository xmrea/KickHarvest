import asyncio
import json
import logging
import os
import time
from datetime import datetime, timezone
import http.client
import ssl
import concurrent.futures

from src.state import state
from src.client import KickClient
from src import config
from src.cookies import load_session_token, load_cookie_header

logger = logging.getLogger("kick_miner.farmer")

SETTINGS_FILE = str(config.DATA_DIR / "settings.json")

# Thread pool for offloading sync HTTP calls from the async event loop
_executor = concurrent.futures.ThreadPoolExecutor(max_workers=4, thread_name_prefix="http_worker")

# SSL context for HTTPS connections (uses system defaults with proper verification)
_ssl_ctx = ssl.create_default_context()


async def _run_sync(func, *args, **kwargs):
    """Run a synchronous function in a thread pool to avoid blocking the event loop."""
    loop = asyncio.get_running_loop()
    return await loop.run_in_executor(_executor, lambda: func(*args, **kwargs))


# Use shared cookie loading from src.cookies
load_cookies = load_session_token


def _norm(s):
    """Case-insensitive, whitespace-trimmed comparison key for game names."""
    return (s or "").strip().casefold()


def _get_progress(cookies, client):
    """Fetch progress data and return campaign-level completion info."""
    token = cookies.get("session_token")
    if not token:
        return {}
    try:
        headers = {
            'Authorization': f'Bearer {token}',
            'Accept': 'application/json',
            'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36',
        }
        data = client._request(
            "https://web.kick.com/api/v1/drops/progress",
            extra_headers=headers,
        )
        if not data:
            return {}
        progress_list = data if isinstance(data, list) else data.get("data", [])
        result = {}
        for item in progress_list:
            cid = str(item.get("campaign_id") or item.get("id", ""))
            progress_units = item.get("progress_units", 0)
            rewards_done = {}
            for r in item.get("rewards", []):
                rid = r.get("reward_id") or r.get("id", "")
                claimed = bool(r.get("claimed", False))
                required = r.get("required_units", 0)
                r_progress = r.get("progress", 0)
                rewards_done[rid] = {
                    "claimed": claimed,
                    "required": required,
                    "progress": r_progress,
                    "complete": claimed,
                }
            result[cid] = {
                "progress_units": progress_units,
                "rewards": rewards_done,
                "all_complete": all(rd["complete"] for rd in rewards_done.values()) if rewards_done else False,
            }
        return result
    except Exception as e:
        logger.debug(f"Progress fetch error: {e}")
        return {}


def _is_reward_ready(reward, campaign_progress):
    """Return True if a reward reached 100% (Kick returns progress as 0..1 ratio alongside minute progress_units)."""
    required = int(reward.get("required_units") or 0)
    if required <= 0:
        return False
    if int(campaign_progress or 0) >= required:
        return True
    r_prog = reward.get("progress")
    if r_prog is None:
        return False
    val = float(r_prog)
    return val >= 1.0 if val <= 1.0 else val >= required


def _is_reward_done(reward, campaign_id, progress_data):
    """Check if a reward is truly done (claimed OR progress >= required)."""
    rid = reward.get("id") or reward.get("reward_id", "")
    # Check claimed field (True = definitely done, False/None = check progress)
    if reward.get("claimed") is True:
        return True
    # Check progress data
    cam_prog = progress_data.get(str(campaign_id), {})
    reward_prog = cam_prog.get("rewards", {}).get(str(rid), {})
    if reward_prog.get("complete"):
        return True
    return False


def _reward_watch_done(reward, campaign_id, progress_data):
    """True if the reward is claimed OR its required watch time has been reached (claim may still be pending)."""
    if _is_reward_done(reward, campaign_id, progress_data):
        return True
    cam = progress_data.get(str(campaign_id), {})
    rid = str(reward.get("id") or reward.get("reward_id") or "")
    rp = cam.get("rewards", {}).get(rid, {})
    merged = {
        "required_units": reward.get("required_units") or rp.get("required") or 0,
        "progress": rp.get("progress"),
    }
    try:
        return _is_reward_ready(merged, cam.get("progress_units", 0))
    except Exception:
        return False


def _has_watch_left(campaign, progress_data):
    """True if at least one reward of the campaign still needs watch time."""
    cid = str(campaign.get("id", ""))
    return any(not _reward_watch_done(r, cid, progress_data) for r in campaign.get("rewards", []))


def _classify_campaigns(campaigns, progress_data=None):
    """Split campaigns into specific (has channels) vs general (no channels).
    
    Uses progress_data to determine if rewards are truly complete.
    """
    if progress_data is None:
        progress_data = {}
    specific, general = [], []
    for c in campaigns:
        channels = c.get("channels", [])
        cid = str(c.get("id", ""))
        unclaimed = [r for r in c.get("rewards", []) if not _is_reward_done(r, cid, progress_data)]
        if not unclaimed:
            continue
        entry = {
            "campaign": c,
            "channels": [ch.get("slug") for ch in channels if ch.get("slug")],
            "unclaimed_count": len(unclaimed),
            "name": c.get("name", ""),
        }
        (specific if channels else general).append(entry)
    # Team drops: 3-tier priority
    #   1. Ending soonest (shortest deadline remaining) → highest
    #   2. Shortest watch time (min required_units) → medium
    #   3. Normal team drops → lowest
    now = datetime.now(timezone.utc)
    def _parse_dt(s):
        if s:
            try:
                return datetime.fromisoformat(s.replace("Z", "+00:00"))
            except Exception:
                pass
        return None
    def _min_watch_time(entry):
        """Get minimum required_units (minutes) among unclaimed rewards."""
        rewards = entry["campaign"].get("rewards", [])
        units = [r.get("required_units", 0) for r in rewards if r.get("required_units", 0) > 0]
        return min(units) if units else float('inf')
    def _team_sort_key(entry):
        c = entry["campaign"]
        ends = _parse_dt(c.get("ends_at"))
        # Tier 1: ending soonest
        if ends:
            remaining = (ends - now).total_seconds()
            if remaining > 0:
                return (0, remaining, 0)
        # Tier 2: shortest watch time
        watch = _min_watch_time(entry)
        if watch < float('inf'):
            return (1, watch, entry["unclaimed_count"])
        # Tier 3: normal
        return (2, 0, entry["unclaimed_count"])
    specific.sort(key=_team_sort_key)
    general.sort(key=_team_sort_key)
    return specific, general


def _post_request(url, headers, body, timeout=10, client=None):
    """Make a POST request (using tls_client session when available, else http.client)."""
    if client is not None and getattr(client, "session", None) is not None:
        try:
            req_headers = dict(headers)
            if getattr(client, "cookie_header", None) and "kick.com" in url:
                req_headers["Cookie"] = client.cookie_header
            resp = client.session.post(url, headers=req_headers, data=body, timeout_seconds=timeout)
            if 200 <= resp.status_code < 300:
                if resp.text and resp.text.strip():
                    try:
                        return resp.json()
                    except Exception:
                        return {"ok": True}
                return {"ok": True}
            logger.warning(f"POST {url} returned {resp.status_code}: {resp.text[:200]}")
            return None
        except Exception as e:
            logger.warning(f"tls_client POST failed, falling back: {e}")

    from urllib.parse import urlparse
    parsed = urlparse(url)
    path = parsed.path + ("?" + parsed.query if parsed.query else "")

    conn = None
    try:
        conn = http.client.HTTPSConnection(parsed.hostname, context=_ssl_ctx, timeout=timeout)
        conn.request("POST", path, body=body, headers=headers)
        resp = conn.getresponse()
        resp_body = resp.read()
        if 200 <= resp.status < 300:
            if resp_body and resp_body.strip():
                try:
                    return json.loads(resp_body)
                except Exception:
                    return {"ok": True}
            return {"ok": True}
        else:
            logger.warning(f"POST {url} returned {resp.status}: {resp_body[:200]}")
            return None
    except Exception as e:
        logger.error(f"POST request failed: {e}")
        return None
    finally:
        if conn:
            try:
                conn.close()
            except Exception:
                pass


class Farmer:
    def __init__(self):
        self.client = KickClient()
        self.is_running = False
        self._run_lock = asyncio.Lock()  # Prevent double-start race condition
        self._last_claim_check = 0
        self._claim_check_interval = 30
        self._claim_fail_cooldown = 300  # 5 minutes cooldown after failure
        self._claim_failed_file = config.DATA_DIR / "claim_failed.json"
        self._claim_failed_rewards = self._load_claim_failures()
        self._claim_task = None
        self._settings_cache = None
        self._settings_cache_time = 0
        self._active_campaign_id = None
        self._active_streamer = None
        self._last_progress_units = None
        self._last_progress_time = 0.0
        self._stalled_streamers = {}
        self._last_notices = {}

    def _get_excluded_streamers(self):
        """Return currently stalled streamers whose cooldown hasn't expired."""
        now = time.time()
        self._stalled_streamers = {u: exp for u, exp in self._stalled_streamers.items() if exp > now}
        return list(self._stalled_streamers.keys())

    def _load_claim_failures(self):
        try:
            if self._claim_failed_file.exists():
                with open(self._claim_failed_file) as f:
                    return json.load(f)
        except Exception:
            pass
        return {}

    def _get_settings(self, max_age=10):
        """Read settings with caching (default 10s TTL). max_age=0 always re-reads the file.

        If a read fails, the last known settings are kept so a transient error can never
        silently flip the mining strategy.
        """
        now = time.time()
        if self._settings_cache is not None and now - self._settings_cache_time < max_age:
            return self._settings_cache
        try:
            with open(SETTINGS_FILE, "r", encoding="utf-8") as f:
                self._settings_cache = json.load(f)
                self._settings_cache_time = now
        except Exception:
            if self._settings_cache is None:
                self._settings_cache = {}
        return self._settings_cache

    @staticmethod
    def _manual_games(settings):
        """Ordered, de-duplicated manual game list. Empty unless strategy == 'manual'."""
        if settings.get("mining_strategy") != "manual":
            return []
        out, seen = [], set()
        for g in (settings.get("manual_games") or []):
            if not isinstance(g, str):
                continue
            g = g.strip()
            if g and _norm(g) not in seen:
                seen.add(_norm(g))
                out.append(g)
        return out

    async def _interruptible_sleep(self, seconds):
        """Sleep, but wake up immediately on stop / switch requests."""
        end = time.time() + seconds
        while time.time() < end:
            if state.stop_signal or state.switch_requested:
                return
            await asyncio.sleep(1)

    def _notice(self, msg, key="mode"):
        """Log a message only when it differs from the previous one with the same key (avoids log spam)."""
        if self._last_notices.get(key) != msg:
            self._last_notices[key] = msg
            state.log(msg)

    def _save_claim_failure(self, reward_id):
        self._claim_failed_rewards[reward_id] = time.time()
        try:
            with open(self._claim_failed_file, 'w') as f:
                json.dump(self._claim_failed_rewards, f)
        except Exception as e:
            logger.warning(f"Failed to save claim failure record: {e}")

    def _clear_claim_failure(self, reward_id):
        self._claim_failed_rewards.pop(reward_id, None)
        try:
            with open(self._claim_failed_file, 'w') as f:
                json.dump(self._claim_failed_rewards, f)
        except Exception as e:
            logger.warning(f"Failed to update claim failure record: {e}")

    async def _claim_checker(self, cookies):
        """Background task to check and claim rewards while watching."""
        while self.is_running and not state.stop_signal:
            try:
                await asyncio.sleep(self._claim_check_interval)
                if self.is_running and not state.stop_signal:
                    await self._try_claim_rewards(cookies)
            except asyncio.CancelledError:
                break
            except Exception as e:
                logger.debug(f"Claim checker error: {e}")

    async def run(self):
        # Guard against double-start with async lock
        if self._run_lock.locked():
            state.log("Farmer is already running.")
            return
        async with self._run_lock:
            if self.is_running:
                state.log("Farmer is already running.")
                return
            state.clear_stop()
            self.is_running = True
        self._last_notices = {}
        state.log("Farmer started for category: Auto (Smart Priority)")

        # Load cookie header for direct auth (bypasses Bearer token if available)
        cookie_header = load_cookie_header()
        if cookie_header:
            self.client.cookie_header = cookie_header
            state.log("Loaded browser cookies for direct authentication.")

        try:
            while not state.stop_signal:
                try:
                    # A switch request that arrived while idle is satisfied by this fresh evaluation
                    state.clear_switch()

                    cookies = load_cookies()
                    if not cookies:
                        state.log("No cookies found. Waiting...")
                        await self._interruptible_sleep(30)
                        continue

                    # Re-read settings every iteration (no cache) so UI changes apply immediately
                    settings = self._get_settings(max_age=0)
                    manual_games = self._manual_games(settings)
                    if manual_games:
                        self._notice(
                            "Manual mode: " + " > ".join(manual_games)
                            + " (Smart takes over when finished / nothing live)"
                        )
                    elif settings.get("mining_strategy") == "manual":
                        self._notice("Manual mode: no game selected, using Smart")
                    else:
                        self._last_notices = {}

                    raw_campaigns = await self._get_campaigns(cookies)
                    if not raw_campaigns:
                        state.log("No active campaigns found. Retrying in 60s...")
                        await self._interruptible_sleep(60)
                        continue

                    # Fetch progress data to determine actual completion status
                    progress_data = await _run_sync(_get_progress, cookies, self.client)

                    def _has_work(camp):
                        cid = str(camp.get("id", ""))
                        return any(not _is_reward_done(r, cid, progress_data) for r in camp.get("rewards", []))

                    # 1) Explicit "Mine" queue (highest priority)
                    queue_pool = []
                    queue = config.get_campaign_queue()
                    if queue:
                        by_id = {str(c.get("id", "")): c for c in raw_campaigns}
                        new_queue = [cid for cid in queue if cid in by_id and _has_work(by_id[cid])]
                        if new_queue != queue:
                            config.save_runtime_settings_fields({
                                "campaign_queue": new_queue,
                                "target_campaign_id": new_queue[0] if new_queue else "",
                            })
                            self._settings_cache = None
                            if not new_queue:
                                state.log("Campaign queue completed — returning to Target Games filter.")
                        if new_queue:
                            queue_pool = [by_id[new_queue[0]]]

                    # 2) Manual games selected in the UI (only if no queue head is active)
                    target = None
                    if manual_games and not queue_pool:
                        target = await self._find_target_manual(raw_campaigns, progress_data, manual_games, cookies)
                        if target is None:
                            if state.stop_signal or state.switch_requested:
                                continue
                            self._notice(
                                "Manual: nothing left to mine for the selected game(s), using Smart",
                                key="fallback",
                            )
                        else:
                            self._last_notices.pop("fallback", None)

                    # 3) Smart: queue / TARGET_GAMES filter
                    if target is None:
                        active_with_work = queue_pool or [
                            c for c in raw_campaigns
                            if config.matches_target_games(c.get("category")) and _has_work(c)
                        ]
                        if not active_with_work:
                            state.log("All rewards completed! Nothing to farm.")
                            await self._interruptible_sleep(300)  # Check again in 5 min
                            continue
                        target = await self._find_target_smart(active_with_work, cookies, progress_data)

                    if target:
                        # While Smart is running as a fallback, keep watching for a manual game to come back
                        if manual_games and not queue_pool and "manual_rank" not in target:
                            target["manual_rank"] = len(manual_games)

                        tasks = [asyncio.create_task(self._claim_checker(cookies))]
                        self._claim_task = tasks[0]
                        if "manual_rank" in target:
                            tasks.append(asyncio.create_task(self._manual_watch(cookies, target)))
                        try:
                            await self._farm_stream(target, cookies)
                        finally:
                            for t in tasks:
                                t.cancel()
                            await asyncio.gather(*tasks, return_exceptions=True)
                            self._claim_task = None
                        switched = state.switch_requested
                        state.clear_switch()
                        # Small guard against tight reconnect loops if the WS keeps failing
                        if not state.stop_signal and not switched:
                            await self._interruptible_sleep(5)
                    else:
                        if state.stop_signal or state.switch_requested:
                            continue
                        state.log("No suitable streamers found. Retrying in 60s...")
                        await self._interruptible_sleep(60)
                except Exception as e:
                    logger.exception("Error in farmer main loop iteration")
                    state.log(f"Iteration error: {e}, retrying in 60s...")
                    await self._interruptible_sleep(60)
        except Exception as e:
            logger.exception("Farmer crashed")
            state.log(f"Fatal error: {e}")
        finally:
            self.is_running = False
            if self._claim_task:
                self._claim_task.cancel()
            state.log("Farmer stopped.")

    async def _get_campaigns(self, cookies):
        try:
            data = await _run_sync(
                self.client._request,
                "https://web.kick.com/api/v1/drops/campaigns",
                extra_headers={"Authorization": f"Bearer {cookies.get('session_token')}"},
            )
            if not data:
                return []
            raw_active = [c for c in data.get("data", []) if c.get("status") == "active"]
            if not raw_active and data.get("data"):
                logger.info(f"No active campaigns ({len(data['data'])} total, all expired/upcoming)")
            return raw_active
        except Exception as e:
            logger.error(f"Failed to fetch campaigns: {e}")
        return []

    async def _find_target_manual(self, campaigns, progress_data, games, cookies, quiet=False):
        """Manual mode: walk the selected games in the order the user picked them.

        A game is only considered while at least one of its active campaigns still needs watch time.
        Inside a game the normal Team -> General logic is used, but only streams that can actually
        earn that game's drops are accepted (no 'any campaign' fallback, no priority list).
        Returns None when nothing is mineable, so the caller can fall back to Smart.
        """
        log = (lambda m: None) if quiet else state.log
        for rank, game in enumerate(games):
            if state.stop_signal or state.switch_requested:
                return None
            wanted = _norm(game)
            pool = [
                c for c in campaigns
                if _norm((c.get("category") or {}).get("name")) == wanted
                and _has_watch_left(c, progress_data)
            ]
            if not pool:
                log(f"Manual: '{game}' has no active campaign with watch time left, trying next")
                continue
            target = await self._find_target_smart(pool, cookies, progress_data, manual=True, quiet=quiet)
            if target:
                target["manual"] = True
                target["manual_rank"] = rank
                target["game"] = game
                log(f"Manual: mining '{game}' -> {target['username']}")
                return target
            log(f"Manual: no live eligible stream for '{game}', trying next")
        return None

    async def _manual_watch(self, cookies, target, interval=120):
        """Runs next to the WS connection while manual games are configured.

        - current manual campaign reached its watch time -> switch (Smart or next manual game)
        - a higher-priority manual game (or any manual game, if Smart is only a fallback) became available -> switch
        """
        while self.is_running and not state.stop_signal and not state.switch_requested:
            await self._interruptible_sleep(interval)
            if state.stop_signal or state.switch_requested:
                return
            games = self._manual_games(self._get_settings(max_age=0))
            if not games:
                return  # strategy changed; the settings route already requested a switch
            rank = int(target.get("manual_rank") or 0)
            try:
                campaigns = await self._get_campaigns(cookies)
                progress = await _run_sync(_get_progress, cookies, self.client)

                # 1) Is the campaign we are mining finished (watch time reached)?
                cid = str(target.get("campaign_id") or "")
                if target.get("manual") and cid:
                    camp = next((c for c in campaigns if str(c.get("id", "")) == cid), None)
                    if camp is not None and not _has_watch_left(camp, progress):
                        state.log(f"Manual: watch time completed for '{target.get('game')}', re-evaluating targets...")
                        state.request_switch()
                        return

                # 2) Is a higher-priority manual game available now? (rank 0 is already the top)
                if rank > 0:
                    better = await self._find_target_manual(campaigns, progress, games[:rank], cookies, quiet=True)
                    if better:
                        state.log(f"Manual: '{better['game']}' is available again, switching...")
                        state.request_switch()
                        return
            except asyncio.CancelledError:
                raise
            except Exception as e:
                logger.debug(f"Manual watchdog error: {e}")

    async def _find_target_smart(self, campaigns, cookies, progress_data=None, manual=False, quiet=False):
        """Priority list → Team streamers → General random.

        manual=True restricts the search to streams that can earn the given campaigns' drops:
        the priority list and the 'any campaign' fallback are skipped.
        """
        log = (lambda m: None) if quiet else state.log

        # 1. Priority list
        if not manual:
            for username in state.get_priorities():
                try:
                    data = await _run_sync(
                        self.client._request,
                        f"https://kick.com/api/v2/channels/{username}",
                    )
                    if data and data.get("livestream"):
                        log(f"Priority streamer {username} is live!")
                        return {"username": username, "channel_id": data.get("id"), "campaign_name": "Priority List"}
                except Exception:
                    pass

        # 2. Classify campaigns
        specific, general = _classify_campaigns(campaigns, progress_data)
        if specific:
            log(f"Smart priority: {len(specific)} Team drops, {len(general)} General drops")

        # 3. Team streamers
        for entry in specific:
            for username in entry["channels"]:
                try:
                    data = await _run_sync(
                        self.client._request,
                        f"https://kick.com/api/v2/channels/{username}",
                    )
                    if data and data.get("livestream"):
                        log(f"Found Team streamer: {username} (live) → {entry['name']}")
                        return {
                            "username": username,
                            "channel_id": data.get("id"),
                            "campaign_id": str(entry["campaign"].get("id") or ""),
                            "campaign_name": entry["name"],
                            "is_campaign_channel": True,
                            "expected_category_id": (entry["campaign"].get("category") or {}).get("id"),
                        }
                except Exception:
                    continue

        # 4. General fallback
        if general:
            cat_id = str(general[0]["campaign"].get("category", {}).get("id", ""))
            cat_name = general[0]["campaign"].get("category", {}).get("name", "Unknown")
            if cat_id:
                log(f"No Team streamers live, falling back to random {cat_name} streamer")
                target = await _run_sync(self.client.get_random_stream, cat_id, self._get_excluded_streamers())
                if target:
                    target["campaign_id"] = str(general[0]["campaign"].get("id") or "")
                    target["campaign_name"] = general[0]["name"]
                    target["is_campaign_channel"] = False
                    target["expected_category_id"] = cat_id
                    return target

        # 5. Any campaign fallback (never in manual mode: a random stream cannot earn Team drops)
        if campaigns and not manual:
            cat_id = str(campaigns[0].get("category", {}).get("id", ""))
            if cat_id:
                target = await _run_sync(self.client.get_random_stream, cat_id, self._get_excluded_streamers())
                if target:
                    target["campaign_id"] = str(campaigns[0].get("id") or "")
                    target["campaign_name"] = "Fallback"
                    target["is_campaign_channel"] = False
                    target["expected_category_id"] = cat_id
                    return target
        return None

    async def _farm_stream(self, target, cookies):
        username = target["username"]
        is_campaign = target.get("is_campaign_channel", False)

        campaign_name = target.get("campaign_name", "Unknown")
        state.log(f"Farming: {username}" + (" [Campaign]" if is_campaign else " [Fallback]"))
        state.set_streamer(username, "Campaign" if is_campaign else "Fallback", campaign_name)

        # Get channel info including livestream_id
        channel_info = await _run_sync(self.client.get_channel_info, username)
        livestream_id = None
        if channel_info:
            livestream_id = channel_info.get("livestream_id")
            if livestream_id:
                state.log(f"Found livestream_id: {livestream_id}")
            else:
                state.log("Warning: Could not get livestream_id, using channel_id as fallback")

        token = await _run_sync(self.client.get_ws_token, cookies.get("session_token"))
        if not token:
            state.log("Failed to get connection token.")
            await self._interruptible_sleep(30)
            state.set_streamer(None)
            return

        self._active_campaign_id = target.get("campaign_id") or None
        self._active_streamer = username
        self._last_progress_units = None
        self._last_progress_time = time.time()
        try:
            await self.client.connect_ws(
                target["channel_id"],
                token,
                username,
                livestream_id,
                expected_category_id=target.get("expected_category_id"),
            )
        finally:
            self._active_campaign_id = None
            self._active_streamer = None
            state.set_streamer(None)

    async def _try_claim_rewards(self, cookies):
        """Check progress and auto-claim completed rewards."""
        # Check if auto-claim is enabled (uses cached settings)
        settings = self._get_settings()
        if not settings.get("auto_claim", True):
            return

        token = cookies.get("session_token")
        if not token:
            return

        headers = {
            'Authorization': f'Bearer {token}',
            'Accept': 'application/json',
            'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36',
            'Origin': 'https://kick.com',
            'Referer': 'https://kick.com/',
        }

        try:
            # Fetch progress
            data = await _run_sync(
                self.client._request,
                "https://web.kick.com/api/v1/drops/progress",
                extra_headers=headers,
            )

            progress_list = [] if not data else (data if isinstance(data, list) else data.get("data", []))

            for item in progress_list:
                campaign_id = item.get("campaign_id") or item.get("id")
                campaign_progress = item.get("progress_units", 0)

                if (
                    self._active_campaign_id
                    and self._active_streamer
                    and str(campaign_id) == str(self._active_campaign_id)
                    and not state.switch_requested
                ):
                    units = int(campaign_progress or 0)
                    now_ts = time.time()
                    if self._last_progress_units is None or units > self._last_progress_units:
                        self._last_progress_units = units
                        self._last_progress_time = now_ts
                    elif now_ts - self._last_progress_time >= 300:
                        self._stalled_streamers[self._active_streamer.lower()] = now_ts + 600
                        state.log(f"No progress on {self._active_streamer} for 5 min, switching streamer...")
                        state.request_switch()

                for r in item.get("rewards", []):
                    reward_id = r.get("reward_id") or r.get("id")
                    claimed = r.get("claimed", False)

                    if not claimed and reward_id and campaign_id and _is_reward_ready(r, campaign_progress):
                        # Check cooldown after failure
                        now = time.time()
                        if reward_id in self._claim_failed_rewards:
                            last_fail = self._claim_failed_rewards[reward_id]
                            if now - last_fail < self._claim_fail_cooldown:
                                continue  # Skip, still in cooldown

                        state.log(f"Auto-claiming reward {(reward_id or '')[:16]}...")
                        try:
                            # Use direct POST request for claiming
                            claim_headers = {
                                **headers,
                                'Content-Type': 'application/json',
                            }
                            claim_body = json.dumps({
                                "campaign_id": campaign_id,
                                "reward_id": reward_id,
                            })
                            claim_data = await _run_sync(
                                _post_request,
                                "https://web.kick.com/api/v1/drops/claim",
                                headers=claim_headers,
                                body=claim_body,
                                client=self.client,
                            )
                            if claim_data is not None:
                                r["claimed"] = True
                                state.log(f"✓ Claimed reward successfully!")
                                self._clear_claim_failure(reward_id)
                                all_claimed = all(rw.get("claimed", False) for rw in item.get("rewards", []))
                                if all_claimed:
                                    state.log("All rewards claimed for this campaign! Switching to next...")
                                    state.request_switch()
                            else:
                                state.log(f"✗ Claim failed")
                                self._save_claim_failure(reward_id)
                        except Exception as e:
                            logger.error(f"Claim error: {e}")
                            self._save_claim_failure(reward_id)

        except Exception as e:
            logger.debug(f"Claim check error: {e}")

        await self._try_claim_daily_challenges(headers)

    async def _try_claim_daily_challenges(self, headers):
        """Auto-claim completed daily Kick challenges (Daily Reward, Sunset Reward Case, etc.)."""
        try:
            data = await _run_sync(
                self.client._request,
                "https://web.kick.com/api/v1/gamification/challenges",
                extra_headers=headers,
            )
            challenges = data.get("data") if isinstance(data, dict) else []
            if not isinstance(challenges, list):
                return
            now = time.time()
            for ch in challenges:
                if not isinstance(ch, dict):
                    continue
                cid = str(ch.get("id") or "")
                status = str(ch.get("status") or "").lower()
                cond = ch.get("condition") if isinstance(ch.get("condition"), dict) else {}
                prog = cond.get("progress", 0) or 0
                thresh = cond.get("threshold", 0) or 0
                if not cid or status == "claimed" or thresh <= 0 or prog < thresh:
                    continue
                fail_key = f"challenge:{cid}"
                was_failed = fail_key in self._claim_failed_rewards
                if was_failed and now - self._claim_failed_rewards[fail_key] < 1800:
                    continue
                name = ch.get("name") or cid[:12]
                if not was_failed:
                    state.log(f"Auto-claiming daily challenge: {name}...")
                claim_headers = {**headers, "Content-Type": "application/json"}
                resp = await _run_sync(
                    _post_request,
                    f"https://web.kick.com/api/v1/gamification/challenges/{cid}/claim",
                    headers=claim_headers,
                    body="{}",
                    client=self.client,
                )
                if resp is not None:
                    state.log(f"✓ Claimed daily challenge: {name}!")
                    self._clear_claim_failure(fail_key)
                else:
                    if not was_failed:
                        state.log(f"✗ Daily challenge claim failed: {name}")
                    self._save_claim_failure(fail_key)
        except Exception as e:
            logger.debug(f"Daily challenge check error: {e}")


farmer = Farmer()
