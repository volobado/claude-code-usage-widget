"""
Interface strings.

The widget speaks English. Other languages are opt-in through
`"language": "ru"` in `~/.claude-usage/config.json`; keys missing from a
translation fall back to English rather than showing a placeholder.
"""

from __future__ import annotations

from . import config

STRINGS: dict[str, dict[str, str]] = {
    "en": {
        "title": "C L A U D E",
        "subtitle": "Claude Code usage",
        "subtitle_short": "usage",
        "product": "Lagrange - Claude Code Usage",
        "session": "session",
        "weekly": "weekly",
        "used": "used",
        "left": "left",
        "active": "ACTIVE",
        "loading": "loading…",
        "refreshing": "refreshing…",
        "next_refresh": "next refresh in {seconds}s",
        "refreshing_now": "refreshing",
        "resets_at": "resets at",
        "today": "today",
        "tomorrow": "tomorrow",
        "date_short": "{month} {day}",
        "days_short": "{days}d {hours}h",
        "hours_short": "{hours}h {minutes}m",
        "minutes_short": "{minutes}m",
        "tokens": "Tokens",
        "context": "Context",
        "context_idle": "idle {age}",
        "no_turns": "nothing sent in this window",
        "spend": "Extra usage",
        "burn": "{rate}%/h",
        "eta": "spent by {when}",
        "plan": "{plan} · {tier}",
        "signed_out": "Claude Code is not signed in.\nRun `claude` and sign in, "
                      "then this fills itself in.",
        "expired": "The Claude Code token has expired.\nRun `claude` once — it "
                   "renews the token by itself.",
        "offline": "no connection to Anthropic",
        "last_good": "showing the last figures, {age} old",
        "tip_pin": "Keep on top",
        "tip_compact": "Compact",
        "tip_expand": "Full view",
        "tip_tray": "Hide to tray",
        "tip_close": "Quit",
        "tip_refresh": "Refresh now",
        "tray_show": "Show widget",
        "tray_pin": "Always on top",
        "tray_refresh": "Refresh now",
        "tray_restart": "Restart widget",
        "tray_quit": "Quit",
        "tray_tip_signed_out": "Lagrange - Claude Code Usage — not signed in",
        "tray_hint": "Still running in the tray — click the icon to bring it back.",
        "expand_all": "▤  Full view",
    },
    "ru": {
        "title": "C L A U D E",
        "subtitle": "расход Claude Code",
        "subtitle_short": "расход",
        "product": "Lagrange - Claude Code Usage",
        "session": "сессия",
        "weekly": "неделя",
        "used": "израсходовано",
        "left": "осталось",
        "active": "АКТИВЕН",
        "loading": "загружаю…",
        "refreshing": "обновляю…",
        "next_refresh": "обновление через {seconds} с",
        "refreshing_now": "обновляю",
        "resets_at": "сброс",
        "today": "сегодня",
        "tomorrow": "завтра",
        "date_short": "{day} {month}",
        "days_short": "{days} д {hours} ч",
        "hours_short": "{hours} ч {minutes} м",
        "minutes_short": "{minutes} м",
        "tokens": "Токены",
        "context": "Контекст",
        "context_idle": "простой {age}",
        "no_turns": "в этом окне ничего не отправлялось",
        "spend": "Доп. расход",
        "burn": "{rate}%/ч",
        "eta": "кончится к {when}",
        "plan": "{plan} · {tier}",
        "signed_out": "Claude Code не залогинен.\nЗапусти `claude` и войди — "
                      "дальше виджет заполнится сам.",
        "expired": "Токен Claude Code истёк.\nЗапусти `claude` — он обновит токен сам.",
        "offline": "нет связи с Anthropic",
        "last_good": "показаны последние цифры, им {age}",
        "tip_pin": "Поверх всех окон",
        "tip_compact": "Компактно",
        "tip_expand": "Развернуть",
        "tip_tray": "Свернуть в трей",
        "tip_close": "Выход",
        "tip_refresh": "Обновить сейчас",
        "tray_show": "Показать виджет",
        "tray_pin": "Поверх всех окон",
        "tray_refresh": "Обновить сейчас",
        "tray_restart": "Перезапустить виджет",
        "tray_quit": "Выход",
        "tray_tip_signed_out": "Lagrange - Claude Code Usage — не залогинен",
        "tray_hint": "Виджет остался в трее — кликни по значку, чтобы вернуть окно.",
        "expand_all": "▤  Полный вид",
    },
}

# Month abbreviations are spelled out rather than taken from strftime("%b"),
# which follows the machine's locale.
MONTHS: dict[str, tuple[str, ...]] = {
    "en": ("Jan", "Feb", "Mar", "Apr", "May", "Jun",
           "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"),
    "ru": ("янв", "фев", "мар", "апр", "мая", "июн",
           "июл", "авг", "сен", "окт", "ноя", "дек"),
}

DEFAULT_LANGUAGE = "en"


def _detect() -> str:
    configured = (config.get("language") or "").strip().lower()
    return configured if configured in STRINGS else DEFAULT_LANGUAGE


_lang = _detect()


def t(key: str, **params) -> str:
    template = STRINGS.get(_lang, {}).get(key) or STRINGS["en"][key]
    return template.format(**params) if params else template


def limit_label(label: str) -> str:
    """
    The API's own wording, translated where there is a translation.

    `weekly · Opus` keeps the model name and translates only the word in front
    of it, so a limit Anthropic adds tomorrow still reads sensibly.
    """
    head, sep, tail = label.partition(" · ")
    return t(head) + sep + tail if head in ("session", "weekly") else label


def month(index: int) -> str:
    names = MONTHS.get(_lang) or MONTHS["en"]
    return names[max(1, min(12, index)) - 1]


def language() -> str:
    return _lang
