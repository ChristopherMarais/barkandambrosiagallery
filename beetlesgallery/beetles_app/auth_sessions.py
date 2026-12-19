"""
Friendly CSRF failure handling and single-device login enforcement.

- ``csrf_failure`` replaces Django's raw 403 CSRF error page with a clean JSON
  403 for AJAX/API requests and a friendly message + safe redirect (with a
  ``csrf_retry=1`` loop guard) for browser HTML requests.
- ``UserActiveSession`` + ``user_logged_in`` / ``user_logged_out`` signals +
  ``SingleDeviceSessionMiddleware`` keep at most one active web session per user
  (exempting the shared staging account and stateless/token API requests).
"""
import ipaddress
from types import SimpleNamespace
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

from django.conf import settings
from django.contrib import messages
from django.contrib.auth import logout
from django.contrib.auth.decorators import login_required
from django.contrib.auth.signals import user_logged_in, user_logged_out
from django.contrib.messages.api import MessageFailure
from django.contrib.sessions.models import Session
from django.core.cache import cache
from django.db import transaction
from django.db.models.signals import post_delete, post_save
from django.db.utils import OperationalError, ProgrammingError
from django.http import JsonResponse
from django.middleware.csrf import get_token
from django.shortcuts import redirect
from django.urls import reverse
from django.utils import timezone
from django.utils.http import url_has_allowed_host_and_scheme
from django.views.decorators.http import require_POST

from beetlesgallery.beetles_app.models import UserActiveSession

CACHE_TTL = 60 * 60  # 1 hour
_MISSING = "__missing__"
DISPLACED_MESSAGE = "You were signed out because your account signed in on another device."
CSRF_AJAX_ERROR = "Your session expired. Please reload the page and try again."


def _active_cache_key(user_id):
    return f"active_session:{user_id}"


def _active_info_cache_key(user_id):
    return f"active_session_info:{user_id}"


def _displaced_cache_key(session_key):
    return f"displaced_session:{session_key}"


def _safe_message(request, text, level=messages.WARNING):
    """Attach a Django flash message if MessageMiddleware is active."""
    try:
        messages.add_message(request, level, text)
    except MessageFailure:
        pass


def is_exempt_staging_user(user):
    """Shared staging account allows multiple testers simultaneously."""
    if not user or not getattr(user, "is_authenticated", False):
        return False
    if not getattr(settings, "STAGING", False):
        return False
    staging_account = getattr(settings, "STAGING_ACCOUNT", "")
    return bool(staging_account and user.username == staging_account)


def is_ajax_or_api(request):
    """Return True for XHR, JSON-accepting fetch requests, or API/beacon endpoints."""
    if request.headers.get("X-Requested-With") == "XMLHttpRequest":
        return True
    accept = (request.headers.get("Accept") or "").lower()
    if "application/json" in accept and "text/html" not in accept:
        return True
    if (request.content_type or "").lower().startswith("application/json"):
        return True
    path = request.path or ""
    if path.startswith("/api/") or "/api/" in path:
        return True
    return False


def parse_device_label(user_agent):
    """Parse a concise human-readable browser + OS label from a User-Agent string."""
    ua = (user_agent or "").strip()
    if not ua:
        return "Web browser"

    if "Edg/" in ua or "EdgA/" in ua or "EdgiOS/" in ua or "Edge/" in ua:
        browser = "Edge"
    elif "OPR/" in ua or "Opera" in ua:
        browser = "Opera"
    elif "Firefox/" in ua or "FxiOS/" in ua:
        browser = "Firefox"
    elif "CriOS/" in ua or "Chrome/" in ua:
        browser = "Chrome"
    elif "Safari/" in ua:
        browser = "Safari"
    else:
        browser = "Web browser"

    if "iPhone" in ua:
        os_name = "iPhone"
    elif "iPad" in ua:
        os_name = "iPad"
    elif "Android" in ua:
        os_name = "Android"
    elif "Windows" in ua:
        os_name = "Windows"
    elif "Macintosh" in ua or "Mac OS X" in ua:
        os_name = "macOS"
    elif "CrOS" in ua:
        os_name = "ChromeOS"
    elif "Linux" in ua:
        os_name = "Linux"
    else:
        os_name = ""

    label = f"{browser} on {os_name}" if os_name else browser
    return label[:120]


def client_ip(request):
    """Extract a validated client IP address from Cloudflare/proxy headers or REMOTE_ADDR."""
    candidates = [
        request.META.get("HTTP_CF_CONNECTING_IP"),
        (request.META.get("HTTP_X_FORWARDED_FOR") or "").split(",")[0].strip(),
        request.META.get("REMOTE_ADDR"),
    ]
    for raw in candidates:
        raw = (raw or "").strip()
        if not raw:
            continue
        try:
            return str(ipaddress.ip_address(raw))
        except ValueError:
            continue
    return None


def _append_query_param(url, key, value):
    parts = urlsplit(url)
    params = [(k, v) for k, v in parse_qsl(parts.query, keep_blank_values=True) if k != key]
    params.append((key, value))
    return urlunsplit(("", "", parts.path or "/", urlencode(params), ""))


def _has_csrf_retry(url):
    if not url:
        return False
    params = dict(parse_qsl(urlsplit(url).query, keep_blank_values=True))
    return params.get("csrf_retry") == "1"


def _safe_relative_url(request, raw_url):
    if not raw_url:
        return ""
    if not url_has_allowed_host_and_scheme(
        raw_url,
        allowed_hosts={request.get_host()},
        require_https=request.is_secure(),
    ):
        return ""
    parts = urlsplit(raw_url)
    path = parts.path or "/"
    return urlunsplit(("", "", path, parts.query, ""))


def csrf_failure(request, reason=""):
    """Friendly replacement for Django's 403 CSRF Verification Failed response."""
    if is_ajax_or_api(request):
        return JsonResponse({"error": CSRF_AJAX_ERROR, "csrf_failed": True}, status=403)

    # Mint/refresh a CSRF cookie on the redirect response so the next submission succeeds
    get_token(request)

    user = getattr(request, "user", None)
    signed_in = bool(user and user.is_authenticated)
    login_url = reverse("login")
    home_url = reverse("image_browser")

    if signed_in:
        _safe_message(request, "That page expired. Please try again.")
    else:
        _safe_message(request, "Your session expired. Please sign in and try again.")

    referer_raw = request.META.get("HTTP_REFERER", "")
    referer_rel = _safe_relative_url(request, referer_raw)
    already_retried = request.GET.get("csrf_retry") == "1" or _has_csrf_retry(referer_rel)

    if already_retried:
        return redirect(home_url if signed_in else login_url)

    if not signed_in:
        next_raw = request.GET.get("next") or request.POST.get("next") or ""
        next_rel = _safe_relative_url(request, next_raw)
        if not next_rel and request.path != login_url:
            next_rel = _safe_relative_url(request, request.get_full_path())
        params = {}
        if next_rel and urlsplit(next_rel).path != login_url:
            params["next"] = next_rel
        params["csrf_retry"] = "1"
        return redirect(f"{login_url}?{urlencode(params)}")

    # Signed-in HTML request: return cleanly to same-origin referer or current page
    if referer_rel:
        return redirect(_append_query_param(referer_rel, "csrf_retry", "1"))

    post_only_paths = {reverse("logout"), reverse("sign_out_devices")}
    if request.path not in post_only_paths:
        current_rel = _safe_relative_url(request, request.get_full_path())
        if current_rel:
            return redirect(_append_query_param(current_rel, "csrf_retry", "1"))

    return redirect(home_url)


def get_active_session_key(user_id):
    """Fetch the active session key for ``user_id`` from cache with DB fallback."""
    ckey = _active_cache_key(user_id)
    cached = cache.get(ckey)
    if cached == _MISSING:
        return None
    if cached:
        return cached
    try:
        row = UserActiveSession.objects.filter(user_id=user_id).values_list("session_key", flat=True).first()
    except (OperationalError, ProgrammingError):
        return None
    cache.set(ckey, row or _MISSING, CACHE_TTL)
    return row


def get_user_active_session(user):
    """Return cached active-session display metadata for ``user`` (or None for anonymous users)."""
    if not user or not getattr(user, "is_authenticated", False):
        return None
    ckey = _active_info_cache_key(user.pk)
    try:
        cached = cache.get(ckey)
    except Exception:
        cached = None
    if cached == _MISSING:
        return None
    if isinstance(cached, dict):
        return SimpleNamespace(**cached)
    try:
        row = (
            UserActiveSession.objects.filter(user=user)
            .values("session_key", "device_label", "updated_at")
            .first()
        )
    except (OperationalError, ProgrammingError):
        return None
    try:
        cache.set(ckey, row if row is not None else _MISSING, CACHE_TTL)
    except Exception:
        pass
    return SimpleNamespace(**row) if row is not None else None


def record_active_session(user, request, delete_previous=True):
    """Record ``request.session`` as the user's sole active session and optionally remove the old one."""
    if not user or not getattr(user, "is_authenticated", False):
        return None
    if is_exempt_staging_user(user):
        return None
    session = getattr(request, "session", None)
    if session is None:
        return None
    if not session.session_key:
        session.save()
    session_key = session.session_key
    if not session_key:
        return None

    try:
        old_key = UserActiveSession.objects.filter(user=user).values_list("session_key", flat=True).first()
        if delete_previous and old_key and old_key != session_key:
            Session.objects.filter(session_key=old_key).delete()
            cache.set(_displaced_cache_key(old_key), 1, CACHE_TTL)
        active, _ = UserActiveSession.objects.update_or_create(
            user=user,
            defaults={
                "session_key": session_key,
                "device_label": parse_device_label(request.META.get("HTTP_USER_AGENT", "")),
                "ip_address": client_ip(request),
            },
        )
        cache.set(_active_cache_key(user.pk), session_key, CACHE_TTL)
        cache.set(
            _active_info_cache_key(user.pk),
            {
                "session_key": active.session_key,
                "device_label": active.device_label,
                "updated_at": active.updated_at,
            },
            CACHE_TTL,
        )
        return active
    except (OperationalError, ProgrammingError):
        return None


def _on_user_logged_in(sender, request, user, **kwargs):
    record_active_session(user, request, delete_previous=True)


def _on_user_logged_out(sender, request, user, **kwargs):
    if not user or not getattr(user, "pk", None) or request is None:
        return
    session = getattr(request, "session", None)
    session_key = getattr(session, "session_key", None)
    if not session_key:
        return
    try:
        deleted, _ = UserActiveSession.objects.filter(user=user, session_key=session_key).delete()
        if deleted:
            cache.delete_many([_active_cache_key(user.pk), _active_info_cache_key(user.pk)])
    except (OperationalError, ProgrammingError):
        pass


def _on_active_session_changed(sender, instance, **kwargs):
    uid = getattr(instance, "user_id", None)
    if not uid:
        return

    def _clear():
        try:
            cache.delete(_active_info_cache_key(uid))
        except Exception:
            pass

    _clear()
    transaction.on_commit(_clear)


def register_signals():
    user_logged_in.connect(_on_user_logged_in, dispatch_uid="beetles_single_device_login")
    user_logged_out.connect(_on_user_logged_out, dispatch_uid="beetles_single_device_logout")
    post_save.connect(_on_active_session_changed, sender=UserActiveSession, dispatch_uid="beetles_active_session_save")
    post_delete.connect(_on_active_session_changed, sender=UserActiveSession, dispatch_uid="beetles_active_session_delete")


class SingleDeviceSessionMiddleware:
    """Sign out any browser session that has been superseded by a newer login on another device."""

    def __init__(self, get_response):
        self.get_response = get_response

    def _reject_displaced(self, request, clear_cookie=False):
        if is_ajax_or_api(request):
            response = JsonResponse(
                {"error": DISPLACED_MESSAGE, "session_displaced": True},
                status=401,
            )
        else:
            _safe_message(request, DISPLACED_MESSAGE)
            login_url = reverse("login")
            if request.path == login_url:
                response = self.get_response(request)
            else:
                response = redirect(login_url)
        if clear_cookie:
            response.delete_cookie(
                settings.SESSION_COOKIE_NAME,
                path=settings.SESSION_COOKIE_PATH,
                domain=settings.SESSION_COOKIE_DOMAIN,
            )
        return response

    def __call__(self, request):
        user = getattr(request, "user", None)
        if not user or not user.is_authenticated:
            # If the browser carries a session cookie that was just displaced by another device, inform it once.
            cookie_key = request.COOKIES.get(settings.SESSION_COOKIE_NAME)
            if cookie_key and cache.get(_displaced_cache_key(cookie_key)):
                cache.delete(_displaced_cache_key(cookie_key))
                return self._reject_displaced(request, clear_cookie=True)
            return self.get_response(request)

        if is_exempt_staging_user(user):
            return self.get_response(request)

        session = getattr(request, "session", None)
        session_key = getattr(session, "session_key", None)
        if not session_key:
            # Stateless / token-authenticated requests have no Django session key
            return self.get_response(request)

        active_key = get_active_session_key(user.pk)
        if active_key is None:
            # Existing session from before single-device tracking: adopt cleanly without kicking the user out
            record_active_session(user, request, delete_previous=False)
            return self.get_response(request)

        if active_key != session_key:
            logout(request)
            return self._reject_displaced(request, clear_cookie=False)

        return self.get_response(request)


@login_required
@require_POST
def sign_out_other_devices(request):
    """Rotate the current session and invalidate any other active DB sessions for this user."""
    if is_exempt_staging_user(request.user):
        messages.info(request, "Shared staging account sessions stay active for all testers.")
        return redirect("my_account")

    # Cycle current session key so any copied/older session cookie is invalidated
    request.session.cycle_key()
    if not request.session.session_key:
        request.session.save()
    current_key = request.session.session_key
    user_id_str = str(request.user.pk)

    other_keys = []
    for sess in Session.objects.filter(expire_date__gte=timezone.now()).exclude(session_key=current_key).iterator():
        try:
            data = sess.get_decoded()
        except Exception:
            continue
        if str(data.get("_auth_user_id", "")) == user_id_str:
            other_keys.append(sess.session_key)

    if other_keys:
        Session.objects.filter(session_key__in=other_keys).delete()
        for key in other_keys:
            cache.set(_displaced_cache_key(key), 1, CACHE_TTL)

    record_active_session(request.user, request, delete_previous=True)
    messages.success(request, "Signed out of all other devices.")
    return redirect("my_account")
