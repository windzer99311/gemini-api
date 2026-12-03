import re

DEFAULT_USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36"
)


def gemini_base_url(auth_user: str = "") -> str:
    if auth_user:
        return f"https://gemini.google.com/u/{auth_user}"
    return "https://gemini.google.com"


def gemini_source_path(auth_user: str = "") -> str:
    if auth_user:
        return f"/u/{auth_user}/app"
    return "/app"


def get_action_token(session, auth_user: str = "") -> dict:
    """
    Fetches https://gemini.google.com/app (or /u/<auth_user>/app) and extracts:
      - at:    SNlM0e (action / XSRF token)
      - bl:    cfb2h  (dynamic build label, replaces old hardcoded bl)
      - f_sid: FdrFJe (dynamic session ID, replaces old hardcoded f.sid)
    """
    url = f"{gemini_base_url(auth_user)}/app"
    headers = {
        "User-Agent": DEFAULT_USER_AGENT,
        "Origin": "https://gemini.google.com",
        "Referer": "https://gemini.google.com/",
    }
    response = session.get(url, headers=headers, timeout=30)
    response.raise_for_status()
    html = response.text

    at = _extract_wiz_value(html, "SNlM0e")
    bl = _extract_wiz_value(html, "cfb2h")
    f_sid = _extract_wiz_value(html, "FdrFJe")

    if "accounts.google.com" in response.url or (bl and "identityfrontend" in bl):
        raise ValueError(
            "Authentication failed: Gemini redirected to Google Sign-In/Identity page. "
            "SID + 1PSID + 1PSIDTS alone are not enough — pass the full Cookie header from gemini.google.com."
        )

    if not at:
        raise ValueError("Authentication failed: SNlM0e not found in Gemini page HTML (cookies may be expired or incomplete).")

    return {
        "at": at,
        "bl": bl or "",
        "f_sid": f_sid or "",
    }


def _extract_wiz_value(html: str, key: str) -> str:
    # Matches "KEY":"VALUE" inside WIZ_global_data
    m = re.search(rf'"{re.escape(key)}":"([^"]+)"', html)
    if m:
        return m.group(1)
    # Fallback array format ["KEY","VALUE"]
    m = re.search(rf'\["{re.escape(key)}","([^"]+)"\]', html)
    if m:
        return m.group(1)
    return ""
