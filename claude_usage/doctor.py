"""
Diagnostics.

`claude-usage doctor` checks every assumption this widget makes about Claude
Code, one at a time, and says which one broke. Output is safe to paste in
public: no token, and the account is masked.
"""

from __future__ import annotations

import json
import os
import platform
import sys
from datetime import datetime, timezone

from . import VERIFIED_CLI_VERSION, __version__, api, config, tokens

OK = "ok"
WARN = "warn"
FAIL = "fail"

_MARKS = {OK: "[ ok ]", WARN: "[warn]", FAIL: "[FAIL]"}

PREFERENCE_KEYS = {"language", "effects", "refresh_seconds", "request_timeout",
                   "warn_percent", "danger_percent", "track_tokens",
                   "token_history_days"}


class Report:
    def __init__(self):
        self.checks: list[dict] = []

    def add(self, status: str, name: str, detail: str = "") -> None:
        self.checks.append({"status": status, "name": name, "detail": detail})

    @property
    def worst(self) -> str:
        for level in (FAIL, WARN):
            if any(check["status"] == level for check in self.checks):
                return level
        return OK

    def render(self) -> str:
        lines = []
        for check in self.checks:
            line = f"{_MARKS[check['status']]} {check['name']}"
            if check["detail"]:
                line += f"\n        {check['detail']}"
            lines.append(line)
        return "\n".join(lines)


def run(deep: bool = True) -> Report:
    report = Report()
    report.add(OK, "environment",
               f"claude-usage {__version__} · Python {sys.version.split()[0]} · "
               f"{platform.system()} {platform.release()}")

    # ── credentials ─────────────────────────────────────────────────────────
    path = config.credentials_file()
    if not os.path.exists(path):
        report.add(FAIL, "credentials",
                   f"{path} not found — is Claude Code installed and signed in?")
        return report

    oauth = api.read_credentials()
    if not oauth:
        report.add(FAIL, "credentials", f"{path} has no usable claudeAiOauth block")
        return report

    age = api.credentials_age()
    expiry = api.token_expiry(oauth)
    fresh = api.token_is_fresh(oauth)
    detail = f"{path}\n        plan {oauth.get('subscriptionType', '?')} · " \
             f"tier {oauth.get('rateLimitTier', '?')}"
    if expiry:
        detail += f"\n        token {'valid' if fresh else 'EXPIRED'}, " \
                  f"expires {expiry.astimezone():%Y-%m-%d %H:%M}"
    if age is not None:
        detail += f"\n        last written {age / 3600:.1f} h ago by Claude Code"
    report.add(OK if fresh else WARN, "credentials", detail)

    # ── the endpoint ────────────────────────────────────────────────────────
    if deep and fresh:
        try:
            payload = api.fetch_usage(oauth["accessToken"])
            shaped = api.normalize(payload)
            kinds = ", ".join(limit["kind"] for limit in shaped["limits"]) or "none"
            unknown = sorted(set(payload) - {
                "five_hour", "seven_day", "limits", "extra_usage", "spend"}
                - {key for key in payload if payload[key] is None})
            detail = f"{config.get('usage_url')}\n        limits: {kinds}"
            if unknown:
                detail += f"\n        unrecognised fields: {', '.join(unknown)}"
            report.add(OK, "usage endpoint", detail)
        except api.NeedsLogin:
            report.add(FAIL, "usage endpoint",
                       "token rejected — run `claude` to sign in again")
        except api.TransientError as exc:
            report.add(WARN, "usage endpoint", f"{exc}")
        except api.ApiError as exc:
            report.add(FAIL, "usage endpoint", str(exc)[:200])
    else:
        report.add(WARN if not fresh else OK, "usage endpoint", "not called")

    # ── transcripts ─────────────────────────────────────────────────────────
    directory = config.projects_dir()
    if not tokens.enabled():
        report.add(OK, "token ledger", "off (track_tokens is false)")
    elif not os.path.isdir(directory):
        report.add(WARN, "token ledger",
                   f"{directory} not found — token figures will read zero")
    else:
        added = tokens.sync()
        totals = tokens.totals()
        report.add(OK, "token ledger",
                   f"{directory}\n        {totals['turns']} turns recorded "
                   f"({added} new this run)")

    # ── overrides ───────────────────────────────────────────────────────────
    overrides = config.read_json(config.CONFIG_FILE, {}) or {}
    if not overrides:
        report.add(OK, "config overrides", "none (all defaults)")
    else:
        patched = sorted(set(overrides) - PREFERENCE_KEYS)
        if patched:
            report.add(WARN, "config overrides",
                       f"compatibility patches in effect: {', '.join(patched)}")
        else:
            report.add(OK, "config overrides",
                       f"preferences only: {', '.join(sorted(overrides))}")
    return report


def main(argv: list[str] | None = None) -> int:
    argv = argv if argv is not None else sys.argv[1:]
    report = run(deep="--quick" not in argv)

    if "--json" in argv:
        print(json.dumps({
            "generated_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
            "claude_usage": __version__,
            "verified_cli": VERIFIED_CLI_VERSION,
            "verdict": report.worst,
            "checks": report.checks,
        }, ensure_ascii=False, indent=2))
    else:
        print("Claude Code Usage doctor")
        print("=" * 60)
        print(report.render())
        print("=" * 60)
        print({OK: "All checks passed.",
               WARN: "Working, but something drifted from what this release expects.",
               FAIL: "Something is broken — details above."}[report.worst])
    return 0 if report.worst != FAIL else 1


if __name__ == "__main__":
    sys.exit(main())
