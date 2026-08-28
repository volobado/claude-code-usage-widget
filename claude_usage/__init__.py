"""
Lagrange - Claude Code Usage.

Live session and weekly limits, token spend and context depth for Claude Code,
in a widget that stays out of the way.

Same shape as its sibling for Antigravity CLI: read the numbers the tool itself
reads, never estimate them, and never make the person go looking.
"""

__version__ = "1.0.0"

# The Claude Code build this release was developed and verified against. Shown
# by `claude-usage doctor` so a compatibility report carries both numbers.
VERIFIED_CLI_VERSION = "2.0.x"

__all__ = ["__version__", "VERIFIED_CLI_VERSION"]
