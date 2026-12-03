"""Shared cookie loading logic for Kick Miner."""

import json
import logging
from urllib.parse import unquote
from src import config

logger = logging.getLogger("kick_miner.cookies")


def parse_netscape_text(text):
    """Parse Netscape cookies.txt content and return (cookies_dict, session_token)."""
    cookies = {}
    session_token = None
    for line in text.splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        parts = line.split("\t")
        if len(parts) >= 7:
            domain = parts[0]
            name = parts[5]
            value = unquote(parts[6])
            if ".kick.com" in domain or "kick.com" in domain:
                cookies[name] = value
                if name == "session_token" and value:
                    session_token = value
    return cookies, session_token


def validate_netscape_cookies(text):
    """Validate Netscape cookies.txt text contains a Kick session_token."""
    if not text or not text.strip():
        return False, "empty"
    _, session_token = parse_netscape_text(text)
    if not session_token:
        return False, "missing_token"
    return True, None


def _parse_netscape_cookies(path):
    """Parse Netscape format cookies.txt and return Kick cookies as dict."""
    try:
        return parse_netscape_text(path.read_text(encoding="utf-8", errors="replace"))
    except Exception as e:
        logger.warning(f"Failed to parse cookies file {path}: {e}")
        return {}, None


def secret_cookies_present():
    """True when /app/data/cookies.txt already exists (e.g. mounted as a secret file).

    While it exists the Web UI must not render the cookies section and the cookie
    endpoints must refuse to modify/delete it.
    """
    return config.COOKIES_TXT_FILE.is_file()


def load_session_token():
    """Load session_token from cookies.txt (preferred) or cookies.json.

    Returns:
        dict with "session_token" key, or None if not found.
    """
    # Netscape txt format (cookies.txt) - secret file / UI upload; source of truth
    if config.COOKIES_TXT_FILE.exists():
        _, session_token = _parse_netscape_cookies(config.COOKIES_TXT_FILE)
        if session_token:
            return {"session_token": session_token}

    # JSON format (cookies.json, legacy)
    if config.COOKIES_FILE.exists():
        try:
            data = json.loads(config.COOKIES_FILE.read_text())
            token = data.get("session_token")
            if token:
                return {"session_token": token}
        except Exception as e:
            logger.warning(f"Failed to parse cookies.json: {e}")

    return None


def load_cookie_header():
    """Load full cookie header string from cookies.txt for direct Cookie auth.

    Returns:
        str like "name1=value1; name2=value2" or None.
    """
    if config.COOKIES_TXT_FILE.exists():
        cookies, _ = _parse_netscape_cookies(config.COOKIES_TXT_FILE)
        if cookies:
            return "; ".join(f"{k}={v}" for k, v in cookies.items())
    return None


def get_token_string():
    """Load and return just the session_token string (or None)."""
    cookies = load_session_token()
    return cookies.get("session_token") if cookies else None


def cookies_exist():
    """Check if any cookies file exists."""
    return config.COOKIES_FILE.exists() or config.COOKIES_TXT_FILE.exists()
