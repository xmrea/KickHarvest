import asyncio
import json
import logging
import os
import re
import threading
import time
from datetime import datetime, timezone
from urllib.parse import urlparse, parse_qs, unquote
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


def _parse_dt(s):
    """Parse an ISO-8601 timestamp (supports trailing 'Z'). Returns aware datetime or None."""
    if s:
        try:
            dt = datetime.fromisoformat(str(s).replace("Z", "+00:00"))
            return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)
        except Exception:
            pass
    return None


# ── Claim refusal: external account not linked ───────────────────
_PROVIDER_RE = re.compile(r"linked-accounts/([A-Za-z0-9_-]+)/callback")


def _provider_from_connect_url(url):
    """Extract provider ('riot', ...) from a Kick connect_url.

    Preferred source is the redirect_uri path (.../drops/linked-accounts/<provider>/callback);
    falls back to the second-level domain of the auth host.
    """
    try:
        parsed = urlparse(url)
        redirect = parse_qs(parsed.query).get("redirect_uri", [""])[0]
        m = _PROVIDER_RE.search(redirect) or _PROVIDER_RE.search(unquote(url))
        if m:
            return m.group(1).lower()
        labels = (parsed.hostname or "").lower().split(".")
        if len(labels) >= 2 and labels[-2]:
            return labels[-2]
    except Exception:
        pass
    return None


def _claim_needs_account(data):
    """Detect Kick refusing a claim because an external account is not linked / requirements are unmet.

    Kick answers e.g.
      {"data": {"type": "INVALID_CLAIM", "details": "...", "connect_url": "https://auth.riotgames.com/..."}}
    Retrying can never succeed until the user links the account, so this is a permanent failure.

    Returns the provider name ("riot", ...) or "unknown", or None when it is some other error.
    """
    if not isinstance(data, dict):
        return None
    payload = data.get("data") if isinstance(data.get("data"), dict) else data
    if str(payload.get("type") or "").upper() != "INVALID_CLAIM":
        return None
    connect_url = payload.get("connect_url")
    if not isinstance(connect_url, str) or not connect_url:
        return "unknown"
    return _provider_from_connect_url(connect_url) or "unknown"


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
    try:
        val = float(r_prog)
    except (TypeError, ValueError):
        return False
    return val >= 1.0 if val <= 1.0 else val >= required


def _is_reward_done(reward, campaign_id, progress_data, blocked=None):
    """True when there is nothing left to farm for this reward.

    A reward is 'done' when it is already claimed, its watch time is complete
    (it only waits for a claim), or Kick permanently refuses the claim
    (account not linked -> reward id is in `blocked`).
    """
    rid = str(reward.get("id") or reward.get("reward_id") or "")
    if reward.get("claimed") is True:
        return True
    if blocked and rid in blocked:
        return True
    cam_prog = progress_data.get(str(campaign_id), {})
    reward_prog = cam_prog.get("rewards", {}).get(rid, {})
    if reward_prog.get("complete"):
        return True
    probe = {
        "required_units": reward.get("required_units") or reward_prog.get("required") or 0,
        "progress": reward_prog.get("progress"),
    }
    return _is_reward_ready(probe, cam_prog.get("progress_units", 0))


def _classify_campaigns(campaigns, progress_data=None, blocked=None):
    """Split campaigns into specific (has channels) vs general (no channels).

    Campaigns whose rewards are all done (claimed / watch time complete / claim blocked)
    are skipped.
    """
    if progress_data is None:
        progress_data = {}
    specific, general = [], []
    for c in campaigns:
        channels = c.get("channels", [])
        cid = str(c.get("id", ""))
        unclaimed = [r for r in c.get("rewards", []) if not _is_reward_done(r, cid, progress_data, blocked)]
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


def _campaign_target_fields(campaign):
    """Campaign info the farm loop needs to detect 'finished' / 'ended' while watching."""
    return {
        "campaign_id": str(campaign.get("id") or ""),
        "campaign_ends_at": campaign.get("ends_at") or "",
        "reward_ids": [str(r.get("id")) for r in campaign.get("rewards", []) if r.get("id")],
    }


def _post_json(url, headers, body, timeout=10, client=None):
    """POST and return (status, parsed_json_or_None).

    status is None when no HTTP response was received (network error).
    The body is returned for non-2xx answers too, so callers can inspect Kick's error payload.
    """
    def _parse(raw):
        if not raw:
            return None
        try:
            return json.loads(raw)
        except Exception:
            return None

    if client is not None and getattr(client, "session", None) is not None:
        try:
            req_headers = dict(headers)
            if getattr(client, "cookie_header", None) and "kick.com" in url:
                req_headers["Cookie"] = client.cookie_header
            resp = client.session.post(url, headers=req_headers, data=body, timeout_seconds=timeout)
            text = resp.text or ""
            if not (200 <= resp.status_code < 300):
                logger.warning(f"POST {url} returned {resp.status_code}: {text[:200]}")
            return resp.status_code, _parse(text)
        except Exception as e:
            logger.warning(f"tls_client POST failed, falling back: {e}")

    parsed = urlparse(url)
    path = parsed.path + ("?" + parsed.query if parsed.query else "")

    conn = None
    try:
        conn = http.client.HTTPSConnection(parsed.hostname, context=_ssl_ctx, timeout=timeout)
        conn.request("POST", path, body=body, headers=headers)
        resp = conn.getresponse()
        raw = resp.read()
        if not (200 <= resp.status < 300):
            logger.warning(f"POST {url} returned {resp.status}: {raw[:200]}")
        return resp.status, _parse(raw)
    except Exception as e:
        logger.error(f"POST request failed: {e}")
        return None, None
    finally:
        if conn:
            try:
                conn.close()
            except Exception:
                pass


def _post_request(url, headers, body, timeout=10, client=None):
    """POST helper returning the parsed body on 2xx ({"ok": True} if empty), else None."""
    status, data = _post_json(url, headers, body, timeout=timeout, client=client)
    if status is not None and 200 <= status < 300:
        return data if data is not None else {"ok": True}
    return None


class Farmer:
    def __init__(self):
        self.client = KickClient()
        self.is_running = False
        self._run_lock = asyncio.Lock()  # Prevent double-start race condition
        self._last_claim_check = 0
        self._claim_check_interval = 30
        self._claim_fail_cooldown = 300  # 5 minutes cooldown after (temporary) failure
        self._claim_failed_file = config.CLAIM_FAILED_FILE
        self._claim_failed_rewards = self._load_claim_failures()
        # Rewards Kick permanently refuses to claim (external account not linked)
        self._claim_blocked_file = config.CLAIM_BLOCKED_FILE
        self._blocked_lock = threading.Lock()
        self._claim_blocked = self._load_claim_blocked()
        self._claim_task = None
        self._settings_cache = None
        self._settings_cache_time = 0
        self._active_campaign_id = None
        self._active_streamer = None
        self._active_ends_at = None
        self._active_reward_ids = []
        self._last_progress_units = None
        self._last_progress_time = 0.0
        self._stalled_streamers = {}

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

    # ── permanently blocked claims (data/claim_blocked.json) ─────
    def _load_claim_blocked(self):
        try:
            if self._claim_blocked_file.exists():
                data = json.loads(self._claim_blocked_file.read_text(encoding="utf-8"))
                if isinstance(data, dict):
                    return data
        except Exception as e:
            logger.warning(f"Failed to load claim_blocked.json: {e}")
        return {}

    def _write_claim_blocked(self):
        """Persist blocked rewards atomically. Caller must hold _blocked_lock."""
        try:
            tmp = self._claim_blocked_file.with_name(self._claim_blocked_file.name + ".tmp")
            tmp.write_text(json.dumps(self._claim_blocked, indent=2, ensure_ascii=False), encoding="utf-8")
            os.replace(tmp, self._claim_blocked_file)
        except Exception as e:
            logger.warning(f"Failed to save claim_blocked.json: {e}")

    def blocked_reward_ids(self):
        """Snapshot of reward ids that must never be auto-claimed again."""
        with self._blocked_lock:
            return set(self._claim_blocked)

    def block_claim(self, reward_id, campaign_id, provider):
        """Remember that this reward needs a linked external account; never auto-retry it."""
        with self._blocked_lock:
            self._claim_blocked[str(reward_id)] = {
                "provider": provider,
                "campaign_id": str(campaign_id or ""),
                "blocked_at": datetime.now(timezone.utc).isoformat(),
            }
            self._write_claim_blocked()
        self._clear_claim_failure(reward_id)

    def unblock_claim(self, reward_id):
        """Forget a blocked reward (claimed successfully / claimed elsewhere). Returns True if it was blocked."""
        with self._blocked_lock:
            if self._claim_blocked.pop(str(reward_id), None) is None:
                return False
            self._write_claim_blocked()
            return True

    def _get_settings(self, max_age=10):
        """Read settings with caching (default 10s TTL)."""
        now = time.time()
        if self._settings_cache is not None and now - self._settings_cache_time < max_age:
            return self._settings_cache
        try:
            with open(SETTINGS_FILE, "r") as f:
                self._settings_cache = json.load(f)
                self._settings_cache_time = now
        except Exception:
            self._settings_cache = {}
        return self._settings_cache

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
        state.log("Farmer started for category: Auto (Smart Priority)")

        # Load cookie header for direct auth (bypasses Bearer token if available)
        cookie_header = load_cookie_header()
        if cookie_header:
            self.client.cookie_header = cookie_header
            state.log("Loaded browser cookies for direct authentication.")

        try:
            while not state.stop_signal:
                try:
                    cookies = load_cookies()
                    if not cookies:
                        state.log("No cookies found. Waiting...")
                        await asyncio.sleep(30)
                        continue

                    raw_campaigns = await self._get_campaigns(cookies)
                    if not raw_campaigns:
                        state.log("No active campaigns found. Retrying in 60s...")
                        await asyncio.sleep(60)
                        continue

                    # Fetch progress data to determine actual completion status
                    progress_data = await _run_sync(_get_progress, cookies, self.client)
                    blocked = self.blocked_reward_ids()

                    def _has_work(camp):
                        cid = str(camp.get("id", ""))
                        return any(not _is_reward_done(r, cid, progress_data, blocked) for r in camp.get("rewards", []))

                    # 1) Inventory queue ("Mine This" / "+ Queue"), processed in order.
                    #    Finished (claimed / watch time complete / claim blocked) or ended campaigns are dropped.
                    active_with_work = []
                    queue = config.get_campaign_queue()
                    if queue:
                        by_id = {str(c.get("id", "")): c for c in raw_campaigns}
                        new_queue = [cid for cid in queue if cid in by_id and _has_work(by_id[cid])]
                        if new_queue != queue:
                            for cid in queue:
                                if cid not in new_queue:
                                    name = (by_id.get(cid) or {}).get("name") or cid[:12]
                                    state.log(f"Queued campaign finished/ended: {name} — moving on.")
                            config.save_runtime_settings_fields({"campaign_queue": new_queue})
                            self._settings_cache = None
                            if not new_queue:
                                state.log("Campaign queue completed — returning to Smart Priority.")
                        if new_queue:
                            active_with_work = [by_id[new_queue[0]]]

                    # 2) Queue empty -> Smart Priority over every active campaign that still has work
                    if not active_with_work:
                        active_with_work = [c for c in raw_campaigns if _has_work(c)]

                    if not active_with_work:
                        state.log("All rewards completed! Nothing to farm.")
                        try:
                            # Nothing to watch, but rewards that finished watching may still await a claim
                            await self._try_claim_rewards(cookies)
                        except Exception as e:
                            logger.debug(f"Idle claim check error: {e}")
                        await asyncio.sleep(300)  # Check again in 5 min
                        continue

                    target = await self._find_target_smart(active_with_work, cookies, progress_data)
                    if target:
                        # Start background claim checker
                        self._claim_task = asyncio.create_task(self._claim_checker(cookies))

                        await self._farm_stream(target, cookies)
                        state.clear_switch()

                        # Cancel claim checker when stream ends
                        if self._claim_task:
                            self._claim_task.cancel()
                            try:
                                await self._claim_task
                            except asyncio.CancelledError:
                                pass
                            self._claim_task = None
                    else:
                        state.log("No suitable streamers found. Retrying in 60s...")
                        await asyncio.sleep(60)
                except Exception as e:
                    logger.exception("Error in farmer main loop iteration")
                    state.log(f"Iteration error: {e}, retrying in 60s...")
                    await asyncio.sleep(60)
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

    async def _find_target_smart(self, campaigns, cookies, progress_data=None):
        """Priority list → Team streamers → General random."""
        # 1. Priority list
        for username in state.get_priorities():
            try:
                data = await _run_sync(
                    self.client._request,
                    f"https://kick.com/api/v2/channels/{username}",
                )
                if data and data.get("livestream"):
                    state.log(f"Priority streamer {username} is live!")
                    return {"username": username, "channel_id": data.get("id"), "campaign_name": "Priority List"}
            except Exception:
                pass

        # 2. Classify campaigns
        specific, general = _classify_campaigns(campaigns, progress_data, self.blocked_reward_ids())
        if specific:
            state.log(f"Smart priority: {len(specific)} Team drops, {len(general)} General drops")

        # 3. Team streamers
        for entry in specific:
            for username in entry["channels"]:
                try:
                    data = await _run_sync(
                        self.client._request,
                        f"https://kick.com/api/v2/channels/{username}",
                    )
                    if data and data.get("livestream"):
                        state.log(f"Found Team streamer: {username} (live) → {entry['name']}")
                        target = {
                            "username": username,
                            "channel_id": data.get("id"),
                            "campaign_name": entry["name"],
                            "is_campaign_channel": True,
                            "expected_category_id": (entry["campaign"].get("category") or {}).get("id"),
                        }
                        target.update(_campaign_target_fields(entry["campaign"]))
                        return target
                except Exception:
                    continue

        # 4. General fallback
        if general:
            cat_id = str(general[0]["campaign"].get("category", {}).get("id", ""))
            cat_name = general[0]["campaign"].get("category", {}).get("name", "Unknown")
            if cat_id:
                state.log(f"No Team streamers live, falling back to random {cat_name} streamer")
                target = await _run_sync(self.client.get_random_stream, cat_id, self._get_excluded_streamers())
                if target:
                    target.update(_campaign_target_fields(general[0]["campaign"]))
                    target["campaign_name"] = general[0]["name"]
                    target["is_campaign_channel"] = False
                    target["expected_category_id"] = cat_id
                    return target

        # 5. Any campaign fallback
        if campaigns:
            cat_id = str(campaigns[0].get("category", {}).get("id", ""))
            if cat_id:
                target = await _run_sync(self.client.get_random_stream, cat_id, self._get_excluded_streamers())
                if target:
                    target.update(_campaign_target_fields(campaigns[0]))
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
            await asyncio.sleep(30)
            state.set_streamer(None)
            return

        self._active_campaign_id = target.get("campaign_id") or None
        self._active_streamer = username
        self._active_ends_at = _parse_dt(target.get("campaign_ends_at"))
        self._active_reward_ids = list(target.get("reward_ids") or [])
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
            self._active_ends_at = None
            self._active_reward_ids = []
            state.set_streamer(None)

    def _active_campaign_finished(self, item, campaign_progress, blocked):
        """True when every reward of the campaign being farmed is claimed, watch-complete or claim-blocked."""
        rewards = {str(r.get("reward_id") or r.get("id")): r for r in item.get("rewards", [])}
        ids = self._active_reward_ids or list(rewards)
        if not ids:
            return False
        for rid in ids:
            r = rewards.get(rid)
            if r is None:
                return False
            if r.get("claimed") or rid in blocked or _is_reward_ready(r, campaign_progress):
                continue
            return False
        return True

    async def _try_claim_rewards(self, cookies):
        """Check progress, auto-claim completed rewards and move on when the active campaign is finished."""
        settings = self._get_settings()
        auto_claim = settings.get("auto_claim", True)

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
            blocked = self.blocked_reward_ids()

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
                is_active = bool(
                    self._active_campaign_id
                    and self._active_streamer
                    and str(campaign_id) == str(self._active_campaign_id)
                )

                # ── Claims (all campaigns) ──
                for r in item.get("rewards", []):
                    reward_id = r.get("reward_id") or r.get("id")
                    if r.get("claimed", False):
                        # Claimed meanwhile (e.g. user linked the account and claimed manually)
                        if reward_id and reward_id in blocked:
                            self.unblock_claim(reward_id)
                            blocked.discard(reward_id)
                        continue

                    if not (auto_claim and reward_id and campaign_id and _is_reward_ready(r, campaign_progress)):
                        continue
                    if reward_id in blocked:
                        continue  # Kick needs an external account link: never auto-retry

                    # Cooldown after temporary failure
                    now = time.time()
                    if reward_id in self._claim_failed_rewards:
                        last_fail = self._claim_failed_rewards[reward_id]
                        if now - last_fail < self._claim_fail_cooldown:
                            continue

                    short_id = (reward_id or '')[:16]
                    state.log(f"Auto-claiming reward {short_id}...")
                    try:
                        claim_headers = {**headers, 'Content-Type': 'application/json'}
                        claim_body = json.dumps({
                            "campaign_id": campaign_id,
                            "reward_id": reward_id,
                        })
                        status, claim_data = await _run_sync(
                            _post_json,
                            "https://web.kick.com/api/v1/drops/claim",
                            headers=claim_headers,
                            body=claim_body,
                            client=self.client,
                        )
                        provider = _claim_needs_account(claim_data)
                        if provider:
                            self.block_claim(reward_id, campaign_id, provider)
                            blocked.add(reward_id)
                            state.log(f"✗ Reward {short_id}... needs a linked {provider} account — not retrying automatically")
                        elif status is not None and 200 <= status < 300:
                            r["claimed"] = True
                            state.log("✓ Claimed reward successfully!")
                            self._clear_claim_failure(reward_id)
                        else:
                            state.log("✗ Claim failed")
                            self._save_claim_failure(reward_id)
                    except Exception as e:
                        logger.error(f"Claim error: {e}")
                        self._save_claim_failure(reward_id)

                # ── Active campaign: finished? otherwise stall detection ──
                # (done after the claims so the claim POST is not cancelled by the switch)
                if is_active and not state.switch_requested:
                    if self._active_campaign_finished(item, campaign_progress, blocked):
                        state.log("Campaign complete! Switching to next...")
                        state.request_switch()
                    else:
                        units = int(campaign_progress or 0)
                        now_ts = time.time()
                        if self._last_progress_units is None or units > self._last_progress_units:
                            self._last_progress_units = units
                            self._last_progress_time = now_ts
                        elif now_ts - self._last_progress_time >= 300:
                            self._stalled_streamers[self._active_streamer.lower()] = now_ts + 600
                            state.log(f"No progress on {self._active_streamer} for 5 min, switching streamer...")
                            state.request_switch()

        except Exception as e:
            logger.debug(f"Claim check error: {e}")

        if auto_claim:
            await self._try_claim_daily_challenges(headers)

        # Campaign deadline passed while watching -> move on
        if (
            self._active_streamer
            and self._active_ends_at
            and not state.switch_requested
            and datetime.now(timezone.utc) >= self._active_ends_at
        ):
            state.log("Campaign ended. Switching to next...")
            state.request_switch()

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
