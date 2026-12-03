"""
Sign in with the username or the email address (owner, 2026-12-03).

People often made their email their username, because the username was the only thing sign-in took and they would
not forget their email; usernames show on the leaderboard, so their address did too. Taking either lets them pick a
player name without the worry of forgetting it.
"""
from django.contrib.auth import get_user_model
from django.contrib.auth.backends import ModelBackend


class EmailOrUsernameBackend(ModelBackend):
    """The usual username sign-in; failing that, an address with an "@" is tried as an account's email."""

    def authenticate(self, request, username=None, password=None, **kwargs):
        user = super().authenticate(request, username=username, password=password, **kwargs)
        if user is not None or not username or not password or "@" not in username:
            return user
        # emails are not unique on accounts: the one whose password this is (and which may sign in)
        for candidate in get_user_model()._default_manager.filter(email__iexact=username.strip()).order_by("id"):
            if candidate.check_password(password) and self.user_can_authenticate(candidate):
                return candidate
        return None
