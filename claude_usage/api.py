"""
The one endpoint this widget lives on, and the credential that opens it.

Claude Code signs in with OAuth and keeps the result in
`~/.claude/.credentials.json`; the same token opens
`GET https://api.anthropic.com/api/oauth/usage`, which is where the `/usage`
command's numbers come from. Session and weekly limits arrive as percentages
used, with the moment each window resets.

The token is **read, never written**. Claude Code refreshes it on its own
schedule and rotates the refresh token when it does; a widget racing it for the
same file is how somebody ends up logged out of their editor. When the token has
expired and Claude Code has not been run since, this says so and waits.
"""

from __future__ import annotations

import http.client
import json
import os
import socket
import ssl
import time
import urllib.error
import urllib.request
from datetime import datetime, timezone

from . import config


class ApiError(Exception):
    pass


class NeedsLogin(ApiError):
    """The token is gone, expired or rejected — Claude Code has to renew it."""


class TransientError(ApiError):
    """No verdict: dropped TLS, reset socket, 5xx. Says nothing about the account."""


RETRY_ATTEMPTS = 3
RETRY_BACKOFF = (0.7, 2.0)
RETRYABLE_STATUS = frozenset({408, 425, 429, 500, 502, 503, 504})

_TRANSIENT_EXCEPTIONS = (
    ssl.SSLError, socket.timeout, socket.gaierror, TimeoutError, ConnectionError,
    http.client.RemoteDisconnected, http.client.IncompleteRead, http.client.BadStatusLine,
)


def _is_transient(exc: BaseException | str | None) -> bool:
    if isinstance(exc, urllib.error.HTTPError):
        return exc.code in RETRYABLE_STATUS
    if isinstance(exc, urllib.error.URLError):
        return _is_transient(exc.reason) if isinstance(exc.reason, BaseException) else True
    return isinstance(exc, _TRANSIENT_EXCEPTIONS)


# ─── the credential ─────────────────────────────────────────────────────────

def read_credentials() -> dict | None:
    """Claude Code's OAuth block, or None when it is not signed in."""
    data = config.read_json(config.credentials_file(), None)
    if not isinstance(data, dict):
        return None
    oauth = data.get("claudeAiOauth")
    return oauth if isinstance(oauth, dict) and oauth.get("accessToken") else None


def token_expiry(oauth: dict) -> datetime | None:
    raw = oauth.get("expiresAt")
    if not isinstance(raw, (int, float)):
        return None
    return datetime.fromtimestamp(raw / 1000, timezone.utc)


def token_is_fresh(oauth: dict, margin_seconds: int = 60) -> bool:
    expiry = token_expiry(oauth)
    if expiry is None:
        return True  # no expiry recorded: let the call itself decide
    return expiry.timestamp() - margin_seconds > time.time()


def account_summary(oauth: dict) -> dict:
    """What the credential says about the plan, for the card header."""
    return {
        "plan": str(oauth.get("subscriptionType") or "").strip(),
        "tier": str(oauth.get("rateLimitTier") or "").strip(),
        "expires": token_expiry(oauth),
    }


# ─── the call ───────────────────────────────────────────────────────────────

def _headers(token: str) -> dict[str, str]:
    return {
        "Authorization": f"Bearer {token}",
        "anthropic-beta": config.get("beta_header"),
        "User-Agent": config.get("user_agent"),
        "Accept": "application/json",
    }


def fetch_usage(token: str) -> dict:
    """
    Raw usage payload. Retries the failures that mean nothing.

    A 401 is a verdict, not a blip: it means the token no longer opens the door
    and only Claude Code can mint a new one.
    """
    request = urllib.request.Request(config.get("usage_url"), headers=_headers(token))
    timeout = config.get("request_timeout")
    last: BaseException | None = None

    for attempt in range(RETRY_ATTEMPTS):
        try:
            with urllib.request.urlopen(request, timeout=timeout) as response:
                return json.loads(response.read().decode("utf-8"))
        except urllib.error.HTTPError as exc:
            if exc.code in (401, 403):
                raise NeedsLogin(f"{exc.code}: token rejected") from exc
            if not _is_transient(exc):
                detail = exc.read().decode("utf-8", "ignore")[:200]
                raise ApiError(f"{exc.code}: {detail}") from exc
            last = exc
        except (urllib.error.URLError, OSError, http.client.HTTPException) as exc:
            if not _is_transient(exc):
                raise ApiError(str(exc)) from exc
            last = exc
        if attempt + 1 < RETRY_ATTEMPTS:
            time.sleep(RETRY_BACKOFF[min(attempt, len(RETRY_BACKOFF) - 1)])

    reason = getattr(last, "reason", None) or last
    raise TransientError(f"no answer from Anthropic: {reason}")


# ─── shaping the response ───────────────────────────────────────────────────

# What the API calls each limit, and what a person calls it. Anything not listed
# is shown as itself, so a new limit appears rather than vanishing.
LIMIT_ORDER = {"session": 0, "weekly_all": 1, "weekly_scoped": 2, "extra": 3}


def _parse_time(raw: str | None) -> datetime | None:
    if not raw:
        return None
    try:
        return datetime.fromisoformat(str(raw).replace("Z", "+00:00"))
    except (ValueError, AttributeError):
        return None


def _label(entry: dict) -> str:
    """`weekly_scoped` for Opus is 'weekly · Opus'; everything else is its kind."""
    kind = entry.get("kind") or ""
    scope = entry.get("scope") or {}
    model = (scope.get("model") or {}).get("display_name") if isinstance(scope, dict) else None
    if model:
        return f"weekly · {model}"
    return {"session": "session", "weekly_all": "weekly"}.get(kind, kind or "limit")


def normalize(payload: dict) -> dict:
    """
    Flatten the usage payload into the shape the widget draws.

        {"limits": [{"kind", "label", "used", "remaining", "reset", "active"}],
         "extra":  {...} | None,
         "fetched_at": datetime}

    `used` is what the API reports (percent of the window spent); `remaining` is
    what the meters show, because a bar that empties as you work is the one
    people read correctly at a glance.
    """
    limits = []
    for entry in payload.get("limits") or []:
        if not isinstance(entry, dict):
            continue
        percent = entry.get("percent")
        if percent is None:
            continue
        used = max(0.0, min(1.0, float(percent) / 100))
        limits.append({
            "kind": entry.get("kind") or "",
            "label": _label(entry),
            "used": used,
            "remaining": 1.0 - used,
            "reset": _parse_time(entry.get("resets_at")),
            "active": bool(entry.get("is_active")),
            "severity": entry.get("severity") or "normal",
        })

    # A weekly limit scoped to a model the account never touches is noise; it
    # only earns a row once it has been used or has a reset of its own.
    limits = [limit for limit in limits
              if limit["kind"] != "weekly_scoped" or limit["used"] > 0 or limit["reset"]]
    limits.sort(key=lambda limit: (LIMIT_ORDER.get(limit["kind"], 9), limit["label"]))

    extra = payload.get("extra_usage")
    spend = None
    if isinstance(extra, dict) and extra.get("is_enabled"):
        used_credits = float(extra.get("used_credits") or 0)
        monthly = float(extra.get("monthly_limit") or 0)
        spend = {
            "used": used_credits,
            "limit": monthly,
            "currency": extra.get("currency") or "",
            "fraction": (used_credits / monthly) if monthly else 0.0,
        }

    return {"limits": limits, "spend": spend, "fetched_at": datetime.now(timezone.utc)}


def collect_state() -> dict:
    """
    Everything the widget needs for one refresh.

    Errors are carried in the state rather than raised: a widget that vanishes
    on a flaky network is worse than one saying the network is flaky.
    """
    state: dict = {"limits": [], "spend": None, "error": None, "account": None,
                   "fetched_at": datetime.now(timezone.utc)}

    oauth = read_credentials()
    if not oauth:
        state["error"] = "signed_out"
        return state
    state["account"] = account_summary(oauth)

    if not token_is_fresh(oauth):
        # Claude Code renews this itself the next time it runs; the widget never
        # writes to that file.
        state["error"] = "expired"
        return state

    try:
        state.update(normalize(fetch_usage(oauth["accessToken"])))
    except NeedsLogin:
        state["error"] = "expired"
    except TransientError:
        state["error"] = "offline"
    except (ApiError, OSError, ValueError) as exc:
        state["error"] = str(exc)[:140]

    from . import history, tokens

    try:
        if not state["error"]:
            history.record(state)
        state["history"] = history.recent()
    except Exception:  # history is a nicety, never a precondition
        state["history"] = []

    try:
        state["tokens"] = tokens.summarise(state)
    except Exception:
        state["tokens"] = {}

    return state


def credentials_age() -> float | None:
    """Seconds since Claude Code last wrote its credential file."""
    try:
        return time.time() - os.path.getmtime(config.credentials_file())
    except OSError:
        return None
