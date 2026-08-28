# Changelog

Format follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/); this
project uses [semantic versioning](https://semver.org/spec/v2.0.0.html).

## [1.0.0] — 2026-08-28

First release. Verified against Claude Code 2.0.x.

### Added

- **Session and weekly limits**, from `GET /api/oauth/usage` — the call behind
  Claude Code's own `/usage` — with the percentage spent, the countdown, and the
  wall-clock moment each window refills.
- **A trail behind every number.** Readings are kept in
  `~/.claude-usage/history.db`, drawn as a sparkline scaled to the readings
  themselves, with the rate the limit is climbing and, when it matters, when it
  will be gone at that pace.
- **Token spend per window**, read from Claude Code's transcripts under
  `~/.claude/projects`. Sent counts fresh input plus cache writes, because
  Claude Code sends almost everything as a cache write; cache reads are reported
  separately. Turns are keyed by message id, so a streamed response counts once.
- **Context depth** of the conversation in front of you, against the model's
  window.
- **Extra usage**, when pay-as-you-go credits are switched on.
- **Compact mode, resizable.** A heads-up display with the leading limit as one
  large number; drag it short and wide and it becomes a strip. Each size keeps
  its own position, and the window grows from the corner it is parked against.
- **Tray icon** that is itself a gauge of the limit closest to being spent, with
  every figure in its tooltip.
- **`claude-usage` CLI**: `status`, `tokens` (`--by-day`, `--by-model`),
  `doctor`.

- **A watchdog instead of a repair button.** The widget this replaces would go
  quiet without saying so — process alive, poller stopped, hours-old numbers in
  the same font as fresh ones. Here every polling attempt marks the time it
  finished; if those marks stop coming for three intervals, the loop is replaced
  by a new one and the card says how old its figures are. The tray also carries
  **Restart widget** for the case nothing else covers.
- **Claude's own colours.** Warm all the way down — ground, cards and meter
  tracks — with flame, ember and red marking the thresholds. Its Antigravity
  sibling is cold blue-black on purpose: two widgets sharing one layout on one
  desk have to be told apart at a glance.

### Notes

- The OAuth token is read, never written. Refreshing and rotating it stays
  Claude Code's job — a widget racing it for that file is how somebody ends up
  signed out of their editor. An expired token is reported, not repaired.
- Everything degrades rather than disappears: no transcripts means no token
  figures, no history means no sparkline, and the limits still draw.
