"""
Command line entry point.

    claude-usage              open the widget
    claude-usage status       limits, reset times and tokens, once
    claude-usage tokens       token totals (--by-day [N], --by-model)
    claude-usage doctor       check every assumption and report what drifted
    claude-usage version
"""

from __future__ import annotations

import sys

from . import VERIFIED_CLI_VERSION, __version__


def _bar(fraction: float, width: int = 24) -> str:
    filled = round(max(0.0, min(1.0, fraction)) * width)
    return "█" * filled + "·" * (width - filled)


def _print_status() -> int:
    from . import api, history, tokens
    from .i18n import limit_label

    state = api.collect_state()
    error = state.get("error")
    if error == "signed_out":
        print("Claude Code is not signed in. Run `claude` and sign in.")
        return 1
    if error == "expired":
        print("The Claude Code token has expired. Run `claude` once to renew it.")
        return 1
    if error and not state.get("limits"):
        print(f"Could not read usage: {error}")
        return 1

    account = state.get("account") or {}
    if account.get("plan"):
        print(f"Plan: {account['plan']} · {account.get('tier', '')}\n")

    for limit in state["limits"]:
        used = limit["used"]
        reset = limit["reset"]
        when = reset.astimezone().strftime("%H:%M %d %b") if reset else "—"
        speed = history.rate(limit["kind"])
        trail = f"  {speed:+.1f}%/h" if speed is not None else ""
        print(f"{limit_label(limit['label']):<16} {_bar(used)} {used * 100:5.1f}%  "
              f"resets {when}{trail}")

        figures = (state.get("tokens") or {}).get(limit["kind"])
        if figures and figures.get("turns"):
            sent = figures["sent"] + figures["cache_new"]
            print(f"{'':<16} ↑ {tokens.human(sent):>7}  ↓ "
                  f"{tokens.human(figures['received']):>7}  cache "
                  f"{tokens.human(figures['cache_read']):>7}  "
                  f"{figures['turns']} turns")

    spend = state.get("spend")
    if spend:
        print(f"\nExtra usage: {spend['used']:.2f} / {spend['limit']:.0f} "
              f"{spend['currency']}")

    context = tokens.context_depth()
    if context:
        print(f"\nContext now: {tokens.human(context['used'])} "
              f"({context.get('model', '')})")
    return 0


def _print_tokens(argv: list[str]) -> int:
    from . import tokens

    tokens.sync()

    def line(label: str, figures: dict) -> str:
        sent = figures["sent"] + figures["cache_new"]
        return (f"{label:<26} ↑ {tokens.human(sent):>7}  "
                f"↓ {tokens.human(figures['received']):>7}  "
                f"cache {tokens.human(figures['cache_read']):>7}  "
                f"{figures['turns']:>5} turns")

    if "--by-day" in argv:
        position = argv.index("--by-day") + 1
        days = int(argv[position]) if position < len(argv) and argv[position].isdigit() else 14
        rows = tokens.by_day(days)
    elif "--by-model" in argv:
        rows = tokens.by_model()
    else:
        rows = [("all time", tokens.totals())]

    if not rows:
        print("No turns recorded yet.")
        return 0
    for label, figures in rows:
        print(line(label, figures))
    return 0


def main(argv: list[str] | None = None) -> int:
    argv = list(argv if argv is not None else sys.argv[1:])
    command = argv[0] if argv else "widget"

    if command in ("-h", "--help", "help"):
        print(__doc__.strip())
        return 0

    if command in ("-V", "--version", "version"):
        print(f"claude-usage {__version__} "
              f"(verified against Claude Code {VERIFIED_CLI_VERSION})")
        return 0

    if command == "status":
        return _print_status()

    if command == "tokens":
        return _print_tokens(argv[1:])

    if command == "doctor":
        from . import doctor
        return doctor.main(argv[1:])

    if command == "widget":
        from . import ui
        return ui.main()

    print(f"unknown command: {command}\n", file=sys.stderr)
    print(__doc__.strip(), file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main())
