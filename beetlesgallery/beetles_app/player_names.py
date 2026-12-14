"""
A username as other players see it (owner, 2026-12-03). Many early players made their email their username, and
usernames show on the leaderboard and profiles: an email address is cut after the "@" ("jane@example.org" → "jane@…"),
and the leaderboard search only matches what is shown, so nobody can test a guessed address.
"""
import re

_EMAIL_NAME_RE = re.compile(r"^([^@\s]*)@[^@\s]+\.[^@\s]+$")


def shown_name(username):
    """``username`` with an email address cut after the "@"; any other username as it is."""
    match = _EMAIL_NAME_RE.match(str(username or ""))
    return f"{match.group(1)}@…" if match else username
