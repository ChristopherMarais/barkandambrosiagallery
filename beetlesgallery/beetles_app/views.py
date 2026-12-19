import os
import re
import mimetypes
import tempfile
import zipfile
import uuid
import json
import math
import logging
from urllib.parse import urlsplit
from beetlesgallery.tools import ibbi_models
from datetime import date, timedelta

from django.db.models import Exists, F, OuterRef, Q
from django.utils import dateformat, timezone
from django.utils.cache import patch_vary_headers
from django.utils.http import url_has_allowed_host_and_scheme, urlencode
from django.urls import reverse
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_GET
from django.db import transaction
from django.conf import settings
from django.contrib import messages
from django.http import HttpResponse, HttpResponseNotAllowed, FileResponse, Http404, JsonResponse
from django.shortcuts import render, get_object_or_404, redirect
from django.contrib.auth import update_session_auth_hash, get_user_model
from django.contrib.auth.decorators import login_required, user_passes_test
from django.contrib.auth.views import LoginView as DjangoLoginView, LogoutView
from django.contrib.auth.forms import AuthenticationForm
from django.core.cache import cache
from django.core.exceptions import ValidationError
from django.core.paginator import Paginator, EmptyPage, PageNotAnInteger
from django.core.files.base import ContentFile
from django.core.files.storage import default_storage
from django.core.management import CommandError, call_command

from beetlesgallery.cache_policy import MEDIA_IMAGE_CACHE
from . import chunked_upload, image_previews, knowledge_edits, scoped_access, taxonomy_cache
from .areas import (CURATOR_AREAS, page_groups, AI_IDENTIFY, AI_KEEP_PHOTO, AI_RECOMMEND, ANNOTATE, BOXES,
                    BROWSE_IMAGES, BULK_FACTS, FACTS, FLAG_IMAGES, LOAD_DATA, MY_DATA, PATHOGENS_VIEW, PREDICTIONS, TAXONOMY_BROWSE,
                    TAXONOMY_EDIT_AREAS, UPDATE, VALIDATE, DETAILS, DOWNLOAD, SPECIES, UPLOAD, INTERACTIONS, AREAS, area_required, has_area)
from .csv_columns import modern_columns
from .models import (
    Beetles, UploadBatch, DownloadJob, UpdateBatch, ImageAsset, ImageLock,
    KnowledgeEdit, KnowledgeEvidence, KnowledgeFact, KnowledgeRelease, SpeciesFeaturedImage,
    live_featured_asset_id_for_species,
)
from .schema import REQUIRED_COLS, MAX_ROWS
from .forms import TailwindUserCreationForm, PasswordChangeFormStyled, ValidSpeciesUploadForm, DescribedNamesUploadForm
from .predictions import import_predictions, suggestions_for
from .roi_reports import REASONS as REPORT_REASONS
from .site_sections import TAB_CURRENT_KEY
from .tasks import process_upload_task, process_update_task, build_downloads_task

import pandas as pd

logger = logging.getLogger(__name__)

# Custom decorator for superuser-only views
def superuser_required(view_func):
    """
    Decorator that requires the user to be a superuser.
    Redirects to login if not authenticated, raises 403 if not superuser.
    """
    decorated_view = user_passes_test(
        lambda u: u.is_superuser,
        login_url='login'
    )(view_func)
    return decorated_view

PENDING_ACCESS_REQUESTS_CACHE_KEY = "access:pending_count:v1"
PENDING_ACCESS_REQUESTS_CACHE_TTL = 120
ACCOUNT_GAME_PLAYER_CACHE_PREFIX = "account:game_player:v1:"
ACCOUNT_GAME_PLAYER_CACHE_TTL = 300
ACCOUNT_USER_DIR_P1_CACHE_KEY = "account:user_dir:p1:v1"
ACCOUNT_USER_DIR_CACHE_TTL = 120
USER_DIRECTORY_PAGE_SIZE = 25


def clear_pending_access_requests_cache():
    """Drop the cached count of verified pending access requests."""
    cache.delete(PENDING_ACCESS_REQUESTS_CACHE_KEY)


def clear_account_game_player_cache(user_or_ids):
    """Drop the cached My account game level summary for one or more users."""
    if user_or_ids is None:
        return
    if isinstance(user_or_ids, int):
        ids = [user_or_ids]
    elif hasattr(user_or_ids, "pk"):
        ids = [user_or_ids.pk] if user_or_ids.pk is not None else []
    else:
        ids = [getattr(item, "pk", item) for item in user_or_ids if item is not None]
    if ids:
        cache.delete_many([f"{ACCOUNT_GAME_PLAYER_CACHE_PREFIX}{uid}" for uid in ids])


def clear_account_directory_cache():
    """Drop the cached first page of the superuser Account user directory."""
    cache.delete(ACCOUNT_USER_DIR_P1_CACHE_KEY)


def _get_account_game_player(user):
    """Cached level and score badge shown on My account (invalidated on PlayerScore writes)."""
    cache_key = f"{ACCOUNT_GAME_PLAYER_CACHE_PREFIX}{user.pk}"
    cached = cache.get(cache_key)
    if cached is not None:
        return dict(cached)
    try:
        from .game_levels import describe
        from .models import PlayerScore

        row = PlayerScore.objects.filter(player=user).values_list("score", "rating").first()
        score, rating = row if row else (0.0, 0.0)
        level = describe(score, rating)
        info = {"level": level["level"], "name": level["name"], "score": round(score)}
        cache.set(cache_key, info, ACCOUNT_GAME_PLAYER_CACHE_TTL)
        return dict(info)
    except Exception:
        return None


def _build_user_directory_page(*, page=1, query="", page_size=USER_DIRECTORY_PAGE_SIZE, edit_user_id=None):
    """
    Return (rows, total_count, has_more) for the superuser Account user directory.
    Unfiltered page 1 without ?edit= pinning is cached and invalidated on User and AreaGrant writes.
    """
    from .models import AreaGrant

    query = (query or "").strip()[:100]
    page = max(1, int(page or 1))
    use_cache = (page == 1 and not query and not edit_user_id and page_size == USER_DIRECTORY_PAGE_SIZE)
    if use_cache:
        cached = cache.get(ACCOUNT_USER_DIR_P1_CACHE_KEY)
        if cached is not None:
            cached_rows, cached_total, cached_more = cached
            return [dict(r) for r in cached_rows], cached_total, cached_more

    User = get_user_model()
    qs = User.objects.all().order_by("-date_joined", "-id")
    if query:
        qs = qs.filter(Q(username__icontains=query) | Q(email__icontains=query))

    fields = ("id", "username", "email", "is_superuser", "is_staff", "is_active", "date_joined", "last_login")
    offset = (page - 1) * page_size
    slice_rows = list(qs.values(*fields)[offset : offset + page_size + 1])
    has_more = len(slice_rows) > page_size
    rows = slice_rows[:page_size]
    total_count = len(rows) if (page == 1 and not has_more) else qs.count()

    if page == 1 and edit_user_id and not any(r["id"] == edit_user_id for r in rows):
        extra = User.objects.filter(pk=edit_user_id).values(*fields).first()
        if extra is not None:
            rows.append(extra)

    page_ids = [r["id"] for r in rows]
    given, taken = {}, {}
    if page_ids:
        for uid, area, allowed in AreaGrant.objects.filter(user_id__in=page_ids).values_list("user_id", "area", "allowed"):
            (given if allowed else taken).setdefault(uid, []).append(area)
    for r in rows:
        r["pk"] = r["id"]
        r["granted_areas"] = ",".join(sorted(given.get(r["id"], [])))
        r["removed_areas"] = ",".join(sorted(taken.get(r["id"], [])))

    if use_cache:
        cache.set(ACCOUNT_USER_DIR_P1_CACHE_KEY, (rows, total_count, has_more), ACCOUNT_USER_DIR_CACHE_TTL)
    return [dict(r) for r in rows], total_count, has_more


def _serialize_user_directory_row(row):
    """JSON-ready representation of one Account user directory row."""
    role = "superuser" if row["is_superuser"] else ("staff" if row["is_staff"] else "standard")
    role_label = "Superuser" if row["is_superuser"] else ("Staff" if row["is_staff"] else "Standard")
    joined = row["date_joined"]
    last_login = row["last_login"]
    return {
        "id": row["id"],
        "username": row["username"],
        "email": row["email"] or "",
        "role": role,
        "role_label": role_label,
        "is_superuser": bool(row["is_superuser"]),
        "is_staff": bool(row["is_staff"]),
        "is_active": bool(row["is_active"]),
        "date_joined": dateformat.format(timezone.localtime(joined), "M d, Y") if joined else "",
        "last_login": dateformat.format(timezone.localtime(last_login), "M d, H:i") if last_login else "",
        "granted_areas": row["granted_areas"],
        "removed_areas": row["removed_areas"],
    }


@login_required
@never_cache
@require_GET
def my_account_users(request):
    """Superuser-only incremental JSON pagination and search endpoint for the Account user directory."""
    if not request.user.is_superuser:
        return JsonResponse({"error": "Permission denied."}, status=403)
    try:
        page = max(1, int(request.GET.get("page", 1)))
    except (ValueError, TypeError):
        page = 1
    query = (request.GET.get("q") or "").strip()[:100]
    rows, total_count, has_more = _build_user_directory_page(page=page, query=query)
    return JsonResponse({
        "users": [_serialize_user_directory_row(r) for r in rows],
        "page": page,
        "has_more": has_more,
        "next_page": page + 1 if has_more else None,
        "total_count": total_count,
    })


@login_required
@never_cache  # Back after creating a user or changing a password fetches the page afresh, with the windows empty
def my_account(request):
    user = request.user

    # Default: Initialize empty forms
    password_form = PasswordChangeFormStyled(user=user)
    create_user_form = TailwindUserCreationForm()
    active_modal = None

    if request.method == "POST":
        # --- CASE 1: Change Password ---
        if "action_change_password" in request.POST:
            password_form = PasswordChangeFormStyled(user=user, data=request.POST)
            if password_form.is_valid():
                user = password_form.save()
                update_session_auth_hash(request, user)  # Keep user logged in
                messages.success(request, "Password changed successfully.")
                return redirect("my_account")
            else:
                active_modal = "modal-password"
                messages.error(request, "Please correct the errors in the password form.")

        # --- CASE 2: Create User (Superusers Only) ---
        elif "action_create_user" in request.POST:
            if not user.is_superuser:
                messages.error(request, "You do not have permission to create users.")
                return redirect("my_account")

            create_user_form = TailwindUserCreationForm(request.POST)
            if create_user_form.is_valid():
                new_user = create_user_form.save()
                messages.success(request, f"User '{new_user.username}' created successfully.")
                return redirect("my_account")
            else:
                active_modal = "modal-create-user"
                messages.error(request, "Please correct the errors in the user creation form.")

        # --- CASE 3: Edit User (Superusers Only: role, status, username, password, extra access) ---
        elif "action_edit_user" in request.POST:
            if not user.is_superuser:
                messages.error(request, "Permission denied.")
                return redirect("my_account")
            
            target_id = request.POST.get("user_id")
            target_user = get_object_or_404(get_user_model(), pk=target_id)
            
            # 1. Update Username
            new_username = request.POST.get("username", "").strip()
            if new_username and new_username != target_user.username:
                if get_user_model().objects.filter(username=new_username).exists():
                    messages.error(request, f"Username '{new_username}' is already taken.")
                    return redirect("my_account")
                target_user.username = new_username

            # 1b. Update Email (if provided; enforce one unique email per user)
            if "email" in request.POST:
                new_email = request.POST.get("email", "").strip().lower()
                if new_email and get_user_model().objects.filter(email__iexact=new_email).exclude(pk=target_user.pk).exists():
                    messages.error(request, "An account with this email already exists.")
                    return redirect("my_account")
                target_user.email = new_email

            # 2. Update Role
            role = request.POST.get("role")
            if role == "superuser":
                target_user.is_staff = True
                target_user.is_superuser = True
            elif role == "staff":
                target_user.is_staff = True
                target_user.is_superuser = False
            else: # standard
                target_user.is_staff = False
                target_user.is_superuser = False

            # 3. Update Status (Active/Inactive)
            # Checkbox sends 'on' if checked; if unchecked, it sends nothing (None)
            target_user.is_active = (request.POST.get("is_active") == "on")

            # 4. Update Password (Optional)
            new_pw = request.POST.get("new_password", "").strip()
            if new_pw:
                target_user.set_password(new_pw)
                messages.info(request, f"Password for {target_user.username} has been reset.")

            target_user.save()

            # 5. The person's switches: given, taken away or as everyone. Only what differs is written, and it is
            #    logged (access_switches.py). A superuser has everything: nothing is changed for one.
            if user.is_superuser and not target_user.is_superuser:
                from . import access_switches
                access_switches.set_person(target_user, _switches_sent(request.POST, target_user), user,
                                           access_switches.ACCOUNT)
            messages.success(request, f"User '{target_user.username}' updated successfully.")
            return redirect("my_account")
        
    # --- Fetch User List (Superusers Only, paginated page 1 with incremental load-more) ---
    users_list = []
    users_total_count = 0
    users_has_more = False
    if user.is_superuser:
        raw_edit = (request.GET.get("edit") or "").strip()
        edit_user_id = int(raw_edit) if raw_edit.isdigit() else None
        users_list, users_total_count, users_has_more = _build_user_directory_page(
            page=1, edit_user_id=edit_user_id
        )

    # Game level badge shown on My account only (cached per user, invalidated on PlayerScore writes)
    game_player_info = _get_account_game_player(user)

    return render(
        request,
        "accounts/my_account.html",
        {
            "area_choices": AREAS,
            "permission_pages": page_groups(),
            "curator_areas": json.dumps(CURATOR_AREAS),
            "password_form": password_form,
            "create_user_form": create_user_form,
            "active_modal": active_modal,
            "users_list": users_list,
            "users_total_count": users_total_count,
            "users_has_more": users_has_more,
            "users_page_size": USER_DIRECTORY_PAGE_SIZE,
            "users_api_url": reverse("my_account_users"),
            "pending_access_requests": _pending_access_requests(user),
            "game_player": game_player_info,
        },
    )

def _switches_sent(post, person):
    """
    {switch key: state} from the person's window. A switch with a three-way choice sends switch_<key> (everyone,
    given or taken). One shown as a tick box sends areas=<key> when ticked, as before: ticked is given, and not ticked
    is "not given", which leaves a switch that was taken away as it is.
    """
    from . import access_switches
    from .areas import ALL_KEYS
    have, ticked, wanted = access_switches.states_of(person), set(post.getlist("areas")), {}
    for key in ALL_KEYS:
        choice = post.get(f"switch_{key}")
        if choice in access_switches.STATE_LABELS:
            wanted[key] = choice
        elif key in ticked:
            wanted[key] = access_switches.GIVEN
        elif have.get(key) == access_switches.GIVEN:
            wanted[key] = access_switches.EVERYONE
    return wanted


def _pending_access_requests(user):
    """How many verified requests wait for a decision (superusers only; everyone else sees 0)."""
    if not user.is_superuser:
        return 0
    cached = cache.get(PENDING_ACCESS_REQUESTS_CACHE_KEY)
    if cached is not None:
        return int(cached)
    from .models import AccessRequest

    count = AccessRequest.objects.filter(status=AccessRequest.Status.PENDING, email_verified_at__isnull=False).count()
    cache.set(PENDING_ACCESS_REQUESTS_CACHE_KEY, count, PENDING_ACCESS_REQUESTS_CACHE_TTL)
    return count


def account_reset_notice():
    """
    True while the sign-in page should say that accounts were reset (issue #393): until the date in
    ACCOUNT_RESET_NOTICE_UNTIL (YYYY-MM-DD, empty turns it off).
    """
    until = getattr(settings, "ACCOUNT_RESET_NOTICE_UNTIL", "")
    try:
        return bool(until) and timezone.localdate() <= date.fromisoformat(until)
    except ValueError:
        return False


class ApprovalAwareAuthenticationForm(AuthenticationForm):
    """The normal sign-in form, except that someone whose request is still waiting is told so instead of "wrong password"."""

    def clean(self):
        try:
            return super().clean()
        except ValidationError:
            from .models import AccessRequest
            username, password = self.cleaned_data.get("username"), self.cleaned_data.get("password")
            # the username or, as sign-in takes either (auth_backends), the email
            match = Q(username__iexact=username)
            if "@" in (username or ""):
                match |= Q(email__iexact=username.strip())
            closed = get_user_model().objects.filter(match, is_active=False).order_by("id") if username else []
            # an email can be on a closed account and on a new sign-up: the one whose password this is
            user = next((u for u in closed if u.check_password(password or "")), None)
            if user is not None:
                waiting = AccessRequest.objects.filter(user=user, status=AccessRequest.Status.PENDING).first()
                if waiting is not None and waiting.email_verified_at is None:
                    raise ValidationError("Please confirm your email first: we sent a link to the address you gave.", code="unconfirmed")
                if waiting is not None:
                    raise ValidationError("Your request is waiting for approval. We will email you when it is decided.", code="pending")
            raise


class LoginViewWithRedirectMessage(DjangoLoginView):
    template_name = "accounts/signin.html"
    authentication_form = ApprovalAwareAuthenticationForm

    def get_context_data(self, **kwargs):
        return dict(super().get_context_data(**kwargs), reset_notice=account_reset_notice())


class PostOnlyLogoutView(LogoutView):
    def dispatch(self, request, *args, **kwargs):
        # Only allow POST; reject GET
        if request.method != "POST":
            return HttpResponseNotAllowed(["POST"])
        return super().dispatch(request, *args, **kwargs)


def landing(request):
    from django.core.cache import cache

    stats_cache_key = "landing:stats:v2"
    context = cache.get(stats_cache_key)
    if context is None:
        total_images = ImageAsset.objects.filter(is_deleted=False).count()

        # Count unique species and genera via native SQL Joins, bypassing Python memory
        total_species = Beetles.objects.filter(taxon__isnull=False).values('taxon_id').distinct().count()
        total_genera = Beetles.objects.filter(taxon__isnull=False).values('taxon__genus').distinct().count()

        type_status_count = Beetles.objects.exclude(specimen_type_status__isnull=True)\
                                           .exclude(specimen_type_status="")\
                                           .exclude(depicts_specimen__isnull=True)\
                                           .exclude(depicts_specimen="")\
                                           .values('depicts_specimen')\
                                           .distinct()\
                                           .count()

        # Count active literature records and distinct backing publications consistently with the Taxonomy Browser
        # (in_release=True covers both active release facts and active community-added facts; accepted removals excluded).
        removed_fact_edits = KnowledgeEdit.objects.filter(
            fact_id=OuterRef("pk"),
            kind=KnowledgeEdit.Kind.REMOVE,
            status=KnowledgeEdit.Status.ACCEPTED,
        )
        cited_records_count = KnowledgeFact.objects.filter(
            ~Exists(removed_fact_edits),
            in_release=True,
        ).count()

        if cited_records_count:
            removed_evidence_fact_edits = KnowledgeEdit.objects.filter(
                fact_id=OuterRef("fact_id"),
                kind=KnowledgeEdit.Kind.REMOVE,
                status=KnowledgeEdit.Status.ACCEPTED,
            )
            scientific_publications_count = (
                KnowledgeEvidence.objects.filter(
                    ~Exists(removed_evidence_fact_edits),
                    fact__in_release=True,
                )
                .values("source_id")
                .distinct()
                .count()
            )
        else:
            scientific_publications_count = 0

        context = {
            'total_images': total_images,
            'total_species': total_species,
            'total_genera': total_genera,
            'type_status_count': type_status_count,
            'cited_records_count': cited_records_count,
            'scientific_publications_count': scientific_publications_count,
        }
        cache.set(stats_cache_key, context, 60 * 10)

    return render(request, 'landing.html', context)


def _normalize_valid_id_for_lookup(v):
    """
    Normalize depicts_valid_name_id for lookup in species_ref.

    - Blank/None -> None
    - Floats like 123.0 -> "123"
    - Strings like "123.0" -> "123"
    - Otherwise -> stripped string
    """
    if v is None:
        return None

    # Handle blank strings
    if isinstance(v, str):
        s = v.strip()
        if not s:
            return None
    else:
        s = str(v).strip()

    # Try float interpretation to strip .0 where appropriate
    try:
        f = float(s)
        if math.isnan(f):
            return None
        if f.is_integer():
            return str(int(f))
    except ValueError:
        # Not a float-like string; just return stripped
        return s

    # Non-integer floats (e.g. "123.5") stay as their original string
    return s

UPLOAD_LIMIT_ADVICE = "Uploads must be under {limit} in total; please split your dataset into smaller batches."


def _reference_csv_max():
    """Taxonomy reference CSVs are a few MB; anything near this size is a mistake."""
    return getattr(settings, "MAX_UPLOAD_SIZE_TAXONOMY", 100 * 1024 * 1024)


def _format_size(num_bytes):
    """1536 -> "1.5 KB", 3_221_225_472 -> "3.00 GB" (for messages shown to users)."""
    if num_bytes >= 1024 ** 3:
        return f"{num_bytes / 1024 ** 3:.2f} GB"
    if num_bytes >= 1024 ** 2:
        return f"{num_bytes / 1024 ** 2:.1f} MB"
    return f"{max(1, round(num_bytes / 1024))} KB"


def _upload_return_target(request):
    """Go back to Images -> Data when the form was sent from there; otherwise My data (Account)."""
    images_data_path = reverse("images_data")
    for candidate in (request.POST.get("next"), request.META.get("HTTP_REFERER")):
        if candidate and url_has_allowed_host_and_scheme(candidate, allowed_hosts={request.get_host()}):
            if urlsplit(candidate).path == images_data_path:
                return "images_data"
    return "data_management"


def keep_messages_for_reload(view):
    """
    The uploads page sends these forms in the background (XMLHttpRequest) and then reloads itself. A background
    request follows the view's redirect, and the page it fetches out of sight would use up the message the view
    left ("Update file received", "Update rejected: ...") before the reload could show it. So a background send is
    answered with {"reload": true} instead, and the messages are kept for the reloaded page. A form sent the normal
    way (no JavaScript, or the admin tools pages) gets the view's own answer.
    """
    from functools import wraps

    @wraps(view)
    def wrapped(request, *args, **kwargs):
        response = view(request, *args, **kwargs)
        background = request.method == "POST" and request.headers.get("x-requested-with") == "XMLHttpRequest"
        page = response.status_code == 200 and response.get("Content-Type", "").startswith("text/html")
        if background and (response.status_code in (301, 302, 303) or page):
            messages.get_messages(request).used = False   # a page rendered for it was never seen
            return JsonResponse({"reload": True})
        return response
    return wrapped


@area_required(UPLOAD)
@keep_messages_for_reload
def upload_file(request):
    back = _upload_return_target(request)
    if request.method != "POST":
        return redirect(back)

    logger.debug("upload_file: POST keys %s, FILES keys %s", list(request.POST.keys()), list(request.FILES.keys()))

    # --- require both files present ---
    csv_file = request.FILES.get("csv_file") or request.FILES.get("csv")
    zipf = request.FILES.get("zip")
    # A big ZIP arrives in pieces first (chunked_upload.py) and the form names it by its upload id
    chunked_id = request.POST.get("zip_upload_id")
    if not zipf and chunked_id:
        zipf = chunked_upload.take(request.user, chunked_id, request.POST.get("zip_total"),
                                   name=os.path.basename(request.POST.get("zip_name") or "images.zip"))
        if zipf is None:
            messages.error(request, "The images ZIP did not arrive completely. Please upload it again.")
            return redirect(back)

    logger.debug("upload_file: csv_file=%s zip=%s", csv_file, zipf)

    if not csv_file or not zipf:
        messages.error(request, "Please attach both a .csv metadata file and a .zip of images.")
        return redirect(back)

    # --- allowlist + size guard ---
    ext_x = os.path.splitext(csv_file.name)[1].lower()
    ext_z = os.path.splitext(zipf.name)[1].lower()

    if ext_x != ".csv":
        messages.error(request, "The metadata file must be a .csv.")
        return redirect(back)
    if ext_z != ".zip":
        messages.error(request, "The images archive must be a .zip.")
        return redirect(back)

    CSV_MAX = getattr(settings, "MAX_UPLOAD_SIZE_CSV", 10 * 1024 * 1024)        # 10 MB
    ZIP_MAX  = getattr(settings, "MAX_UPLOAD_SIZE_ZIP",  2 * 1024 * 1024 * 1024)  # 2 GB
    TOTAL_MAX = getattr(settings, "MAX_UPLOAD_TOTAL_BYTES", 2 * 1024 * 1024 * 1024)  # CSV + ZIP together, 2 GB

    if csv_file.size and csv_file.size > CSV_MAX:
        messages.error(request, f"Metadata .csv is too large ({_format_size(csv_file.size)}); the limit is {_format_size(CSV_MAX)}.")
        return redirect(back)

    if zipf.size and zipf.size > ZIP_MAX:
        messages.error(request, f"Images .zip is too large ({_format_size(zipf.size)}). {UPLOAD_LIMIT_ADVICE.format(limit=_format_size(TOTAL_MAX))}")
        return redirect(back)

    if (csv_file.size or 0) + (zipf.size or 0) > TOTAL_MAX:
        messages.error(request, f"The upload is too large ({_format_size((csv_file.size or 0) + (zipf.size or 0))} in total). {UPLOAD_LIMIT_ADVICE.format(limit=_format_size(TOTAL_MAX))}")
        return redirect(back)
    # --- Quick check that ZIP is valid and contains at least one entry ---
    try:
        with zipfile.ZipFile(zipf) as z:
            names = z.namelist()
            if not names:
                messages.error(request, "The images ZIP is empty.")
                return redirect(back)
    except zipfile.BadZipFile:
        messages.error(request, "The images ZIP is corrupt or not a valid ZIP.")
        return redirect(back)

    # Reset pointer
    try:
        zipf.seek(0)
    except Exception:
        pass

    # --- create batch row first (to get a UUID id for both file names) ---
    batch = UploadBatch.objects.create(
        uploaded_by=request.user,
        original_filename=csv_file.name,     # keep CSV name for display
        status=UploadBatch.Status.STAGING,
    )

    # Saving will use your upload_to=staging_upload_path_csv/zip and name them <batch-id>.(csv|zip)
    batch.file.save(csv_file.name, csv_file, save=False)
    batch.zip_file.save(zipf.name, zipf, save=False)
    if chunked_id and not request.FILES.get("zip"):
        zipf.close()
        chunked_upload.discard(request.user, chunked_id)   # it now lives with the batch
    batch.size_bytes = csv_file.size or 0
    # Compute checksum of the CSV (used by your existing admin display)
    try:
        batch.compute_sha256_from_disk()
    except Exception:
        pass
    batch.save()
    logger.debug("upload_file: saved batch %s, status %s", batch.id, batch.status)

    # --- quick preflight of the XLSX (single sheet) ---
    if pd is None:
        logger.warning("upload_file: pandas is missing; batch %s saved without checks or processing", batch.id)
        messages.warning(request, "Uploaded. Note: server missing pandas; skipping quick XLSX checks.")
        return redirect(back)

    errors = []
    try:
        df = pd.read_csv(batch.file.path, dtype=str, keep_default_na=False)
        df.columns = modern_columns(df.columns)
    except Exception as e:
        batch.mark_rejected_and_move(f"Cannot open CSV: {e}")
        messages.error(request, "Upload rejected: cannot open CSV.")
        return redirect(back)

    # Required headers
    missing = REQUIRED_COLS - set(df.columns)
    if missing:
        errors.append(f"Missing required columns: {sorted(missing)}")

    # Optional size cap
    if MAX_ROWS is not None and len(df) > MAX_ROWS:
        errors.append(f"Sheet has {len(df)} rows (max {MAX_ROWS}).")

    logger.debug("upload_file: preflight of batch %s done, errors=%s", batch.id, errors)

    if errors:
        reason = "; ".join(map(str, errors))[:2000]
        batch.mark_rejected_and_move(reason)
        messages.error(request, "Upload rejected: " + reason)
        return redirect(back)

    # Pass preflight; full validator will hash images, check 1:1 mapping, etc.
    # Kick off background processing for this batch (validate + import)
    process_upload_task.delay(batch.id)
    logger.info("Queued process_single_upload for batch %s", batch.id)

    messages.success(request, "Files received. You can close this page: the server checks and imports them. "
                              "Track the upload status in Account -> My data.")
    return redirect(back)


def _filter_options_aggregates(cfg):
    """
    The aggregates that give one dropdown its options and whether it has blank rows, as {alias: aggregate}.
    "o_<param>" is the distinct, sorted values (sorted by the database, as before); "n_<param>" counts the blank rows.
    """
    from django.contrib.postgres.aggregates import ArrayAgg
    from django.db.models import Count, Q

    param, kind = cfg["param"], cfg["type"]
    if kind == "db":
        field = cfg["field"]
        blank = Q(**{f"{field}__isnull": True})
        if field not in ("image_asset__image_date_taken", "image_asset__resolution_in_ppmm"):   # text: "" is blank too
            blank |= Q(**{field: ""})
        return {f"o_{param}": ArrayAgg(field, distinct=True, order_by=field, filter=~blank),
                f"n_{param}": Count("pk", filter=blank)}
    if kind == "ref":
        field = f"taxon__{cfg['field']}"
        blank = Q(taxon__isnull=True) | Q(**{f"{field}__isnull": True}) | Q(**{field: ""})
        return {f"o_{param}": ArrayAgg(field, distinct=True, order_by=field, filter=~blank),
                f"n_{param}": Count("pk", filter=blank)}
    if kind == "bool":
        return {f"n_{param}": Count("pk", filter=Q(**{f"{cfg['field']}__isnull": True}))}
    return {}


def _build_gallery_filter_context(base_search_qs, active_filters):
    """Build the filter dropdown categories and options.

    Each dropdown lists the values found among the results of the search and of every *other* active filter (its own
    is left out, so ticking one country still lists the others). All the dropdowns whose filter isn't active see the
    same rows, so they are worked out together in one query; each active filter needs one more query of its own.
    This used to be two queries per dropdown (~44), each repeating the whole search, so a search took ~30 s.
    """
    from collections import defaultdict
    from .utils import filter_beetles_queryset, FILTERS_CONFIG, GAME_FILTER_CHOICES

    categories = list(dict.fromkeys(cfg["category"] for cfg in FILTERS_CONFIG))

    # Which rows each dropdown looks at: None for "every active filter" (shared), or its own param
    groups = defaultdict(list)
    for cfg in FILTERS_CONFIG:
        groups[cfg["param"] if cfg["param"] in active_filters else None].append(cfg)

    results = {}
    for exclude_param, cfgs in groups.items():
        aggregates = {}
        for cfg in cfgs:
            aggregates.update(_filter_options_aggregates(cfg))
        if aggregates:
            ctx_qs = filter_beetles_queryset(base_search_qs, active_filters, exclude_param=exclude_param)
            results.update(ctx_qs.order_by().aggregate(**aggregates))

    grouped_filters = defaultdict(list)
    for cfg in FILTERS_CONFIG:
        param = cfg["param"]
        options = []
        if cfg["type"] in ("db", "ref"):
            for o in results.get(f"o_{param}") or []:
                val = o.strftime("%Y-%m-%d") if hasattr(o, "strftime") else str(o).strip()
                if val and val not in options:
                    options.append(val)
        elif cfg["type"] in ("bool", "custom_has_rois", "custom_all_rois_val", "custom_has_type_status", "custom_from_ai"):
            options = ["Yes", "No"]
        elif cfg["type"] == "custom_label_source":
            options = ["None"] + [label for _, label in Beetles.LabelSource.choices]
        elif cfg["type"] == "custom_game_filter":
            options = [label for _, label in GAME_FILTER_CHOICES]
        has_na = bool(results.get(f"n_{param}"))

        if has_na:
            options.insert(0, "None")

        if options or active_filters.get(param):
            grouped_filters[cfg["category"]].append({
                "param": param,
                "label": cfg["label"],
                "options": options,
                "selected": active_filters.get(param, []),
            })

    filter_context = []
    for cat in categories:
        if grouped_filters[cat]:
            filter_context.append((cat, grouped_filters[cat]))
    return filter_context


# sort key -> (label, ordering). Rows without a value go last.
GALLERY_SORTS = {
    "newest": ("Newest added", (F("image_asset__created_at").desc(nulls_last=True),)),
    "oldest": ("Oldest added", (F("image_asset__created_at").asc(nulls_last=True),)),
    "species": ("Species A\u2013Z", (F("taxon__scientific_name").asc(nulls_last=True),)),
    "species_desc": ("Species Z\u2013A", (F("taxon__scientific_name").desc(nulls_last=True),)),
    "date_taken": ("Date taken (newest)", (F("image_asset__image_date_taken").desc(nulls_last=True),)),
    "resolution": ("Largest image", (F("image_asset__image_width").desc(nulls_last=True),)),
    "file_size": ("Largest file", (F("image_asset__image_size_bytes").desc(nulls_last=True),)),
}


def _parse_gallery_query_dict(query_dict):
    """Parse Image Browser QueryDict parameters and cache keys without hitting the database."""
    import hashlib
    from .utils import FILTERS_CONFIG

    try:
        page_size = int(query_dict.get("per_page", 12))
    except (ValueError, TypeError):
        page_size = 12

    raw_q = query_dict.get("q", "").strip()

    active_filters = {}
    for cfg in FILTERS_CONFIG:
        vals = query_dict.getlist(cfg["param"])
        clean_vals = [v.strip() for v in vals if v.strip()]
        if clean_vals:
            active_filters[cfg["param"]] = clean_vals

    size_min = query_dict.get("size_min", "").strip()
    size_max = query_dict.get("size_max", "").strip()
    res_min = query_dict.get("res_min", "").strip()
    res_max = query_dict.get("res_max", "").strip()

    # How many filters are active, for the "Filters" button's pill (#618 browser-filter). One per
    # category-checked value, plus one each for the size/resolution ranges when set.
    active_filter_count = sum(len(v) for v in active_filters.values())
    if size_min or size_max:
        active_filter_count += 1
    if res_min or res_max:
        active_filter_count += 1

    # Human-readable active filter pills (matching Multi-validate: exact label + original value casing).
    from .templatetags.beetle_tags import aspect_label as format_aspect_label

    filter_labels = {cfg["param"]: cfg["label"] for cfg in FILTERS_CONFIG}
    active_filter_pills = [
        {
            "param": param,
            "value": val,
            "field_label": filter_labels.get(param, param),
            "label": (
                f"{filter_labels.get(param, param)}: "
                f"{format_aspect_label(val) if param == 'aspect' and val != 'None' else val}"
            ),
        }
        for param, vals in active_filters.items()
        for val in vals
    ]

    def _query_without(*params):
        q_copy = query_dict.copy()
        for p in params:
            q_copy.pop(p, None)
        q_copy.pop("page", None)
        q_copy.pop("partial", None)
        return q_copy.urlencode()

    clear_size_query = _query_without("size_min", "size_max") if (size_min or size_max) else ""
    clear_res_query = _query_without("res_min", "res_max") if (res_min or res_max) else ""

    sort = query_dict.get("sort", "")
    is_default_view = not raw_q and not active_filters and not any((size_min, size_max, res_min, res_max))
    query_sig_raw = f"q={raw_q}|f={sorted(active_filters.items())}|smin={size_min}|smax={size_max}|rmin={res_min}|rmax={res_max}"
    query_sig_hash = hashlib.md5(query_sig_raw.encode("utf-8")).hexdigest()

    if is_default_view:
        filters_cache_key = "gallery:default_filters:v4"
        filters_cache_ttl = 60 * 30  # 30 minutes for default view
    else:
        filters_cache_key = f"gallery:filters:{query_sig_hash}"
        filters_cache_ttl = 60 * 15  # 15 minutes for specific filtered sets

    return {
        "page_size": page_size,
        "raw_q": raw_q,
        "active_filters": active_filters,
        "size_min": size_min,
        "size_max": size_max,
        "res_min": res_min,
        "res_max": res_max,
        "active_filter_count": active_filter_count,
        "active_filter_pills": active_filter_pills,
        "clear_size_query": clear_size_query,
        "clear_res_query": clear_res_query,
        "sort": sort,
        "is_default_view": is_default_view,
        "query_sig_hash": query_sig_hash,
        "filters_cache_key": filters_cache_key,
        "filters_cache_ttl": filters_cache_ttl,
        "count_cache_key": f"gallery:count:{query_sig_hash}",
    }


def _parse_gallery_params(request):
    """Parse Image Browser query parameters and cache keys without hitting the database."""
    return _parse_gallery_query_dict(request.GET)


def _filtered_gallery_beetles_queryset(params, *, base_qs=None):
    """Apply Image Browser text search and facet/range filters to a Beetles queryset."""
    from .utils import build_query_q, filter_beetles_queryset

    if base_qs is None:
        base_qs = Beetles.objects.filter(
            is_deleted=False,
            image_asset__is_deleted=False,
            image_asset__isnull=False,
        )

    raw_q = params["raw_q"]
    if raw_q:
        q_obj, ignored_tokens = build_query_q(raw_q)
        base_search_qs = base_qs.filter(q_obj)
    else:
        base_search_qs = base_qs
        ignored_tokens = []

    final_qs = filter_beetles_queryset(
        base_search_qs,
        params["active_filters"],
        params["size_min"],
        params["size_max"],
        params["res_min"],
        params["res_max"],
        exclude_param=None,
    )
    return final_qs, ignored_tokens


def _build_gallery_filter_shells(active_filters):
    """Build zero-DB filter group metadata for the fast-shell Image Browser layout.

    Static-option filters include their fixed choices immediately; DB-backed filters include only
    currently-selected values (so form submits stay accurate before /beetles/filters/ hydrates).
    """
    from collections import defaultdict
    from .utils import FILTERS_CONFIG, GAME_FILTER_CHOICES

    categories = list(dict.fromkeys(cfg["category"] for cfg in FILTERS_CONFIG))
    grouped_filters = defaultdict(list)

    for cfg in FILTERS_CONFIG:
        param = cfg["param"]
        selected = active_filters.get(param, [])
        kind = cfg["type"]
        if kind in ("custom_has_rois", "custom_all_rois_val", "custom_has_type_status", "custom_from_ai"):
            options = ["Yes", "No"]
            dynamic = False
        elif kind == "custom_label_source":
            options = ["None"] + [label for _, label in Beetles.LabelSource.choices]
            dynamic = False
        elif kind == "custom_game_filter":
            options = [label for _, label in GAME_FILTER_CHOICES]
            dynamic = False
        else:
            options = list(selected)
            dynamic = True
        grouped_filters[cfg["category"]].append({
            "param": param,
            "label": cfg["label"],
            "options": options,
            "selected": selected,
            "dynamic": dynamic,
        })

    return [(cat, grouped_filters[cat]) for cat in categories if grouped_filters[cat]]


def _get_cached_gallery_filters(params):
    """Fetch or compute the Redis-cached filter dropdown options for an Image Browser query."""
    from django.core.cache import cache
    from .utils import build_query_q

    filter_context = cache.get(params["filters_cache_key"])
    if filter_context is not None:
        return filter_context

    base_qs = Beetles.objects.filter(is_deleted=False)
    if params["raw_q"]:
        q_obj, _ = build_query_q(params["raw_q"])
        base_search_qs = base_qs.filter(q_obj)
    else:
        base_search_qs = base_qs

    filter_context = _build_gallery_filter_context(base_search_qs, params["active_filters"])
    cache.set(params["filters_cache_key"], filter_context, params["filters_cache_ttl"])
    return filter_context


@area_required(BROWSE_IMAGES)
def gallery_filters(request):
    """Cached JSON endpoint returning dynamic filter dropdown options for the Image Browser."""
    if request.method != "GET":
        return HttpResponseNotAllowed(["GET"])

    params = _parse_gallery_params(request)
    filter_context = _get_cached_gallery_filters(params)
    response = JsonResponse({
        "filter_groups": [
            {"category": cat, "filters": flist}
            for cat, flist in filter_context
        ],
    })
    response["Cache-Control"] = "private, max-age=60"
    return response


ASSIGNABLE_USERS_CACHE_KEY = "users:active_assignable:v1"
ASSIGNABLE_USERS_CACHE_TTL = 300


def clear_assignable_users_cache():
    """Drop the cached list of active users used by superuser assignment pickers."""
    cache.delete(ASSIGNABLE_USERS_CACHE_KEY)


def _get_assignable_users():
    """Return active users ordered by username, cached briefly and invalidated on User writes."""
    cached = cache.get(ASSIGNABLE_USERS_CACHE_KEY)
    if cached is not None:
        return cached
    users = list(
        get_user_model()
        .objects.filter(is_active=True)
        .order_by("username")
        .values("id", "username", "email")
    )
    cache.set(ASSIGNABLE_USERS_CACHE_KEY, users, ASSIGNABLE_USERS_CACHE_TTL)
    return users


@area_required(BROWSE_IMAGES)
def gallery(request):
    from django.core.cache import cache
    from django.db.models import Prefetch

    WARN_IMAGE_SIZE_BYTES = getattr(settings, "WARN_IMAGE_SIZE_BYTES", 10 * 1024 * 1024)
    params = _parse_gallery_params(request)
    page_size = params["page_size"]
    raw_q = params["raw_q"]
    active_filters = params["active_filters"]
    size_min = params["size_min"]
    size_max = params["size_max"]
    res_min = params["res_min"]
    res_max = params["res_max"]
    sort = params["sort"]

    is_ajax = (
        request.GET.get("partial") == "1"
        or request.headers.get("x-requested-with") == "XMLHttpRequest"
    )
    wants_ssr = request.GET.get("ssr") == "1"

    base_context = {
        "q": raw_q,
        "warn_size_bytes": WARN_IMAGE_SIZE_BYTES,
        "selected_filters": active_filters,
        "active_filter_pills": params["active_filter_pills"],
        "clear_size_query": params["clear_size_query"],
        "clear_res_query": params["clear_res_query"],
        "active_filter_count": params["active_filter_count"],
        "has_active_filters": not params["is_default_view"],
        "per_page": page_size,
        "sort": sort,
        "sort_options": [(k, v[0]) for k, v in GALLERY_SORTS.items()],
        "size_min": size_min,
        "size_max": size_max,
        "res_min": res_min,
        "res_max": res_max,
        "filters_url": reverse("gallery_filters"),
    }
    if request.user.is_superuser and not is_ajax:
        base_context["assignable_users"] = _get_assignable_users()
        base_context["max_bulk_assign_images"] = 5000

    # Fast-shell initial navigation: paint the full layout and skeleton cards immediately with zero
    # specimen/filter DB queries, then hydrate results via AJAX and preload filters lazily.
    if not is_ajax and not wants_ssr:
        base_context.update({
            "shell_mode": True,
            "total_matches": None,
            "filter_groups": _build_gallery_filter_shells(active_filters),
        })
        response = render(request, "beetles/image_browser.html", base_context)
        patch_vary_headers(response, ("X-Requested-With",))
        return response

    # 1. Define exactly what a "Sibling" is (must not be deleted)
    sibling_prefetch = Prefetch(
        'image_asset__specimens',
        queryset=Beetles.objects.filter(is_deleted=False).select_related('taxon'),
        to_attr='active_siblings' # This stores them in a list, preventing recursion
    )

    # 2. Apply it to your main query
    base_qs = Beetles.objects.filter(is_deleted=False).select_related(
        'image_asset', 'taxon'
    ).prefetch_related(
        sibling_prefetch
    ).order_by("-id")

    # 3-4. Shared text search and facet/range filters
    final_qs, ignored_tokens = _filtered_gallery_beetles_queryset(params, base_qs=base_qs)

    # On AJAX requests, skip building the heavy filter dropdowns (loaded lazily via /beetles/filters/)
    filter_context = None
    if not is_ajax:
        filter_context = _get_cached_gallery_filters(params)

    # 5. Pagination
    final_qs = final_qs.order_by("image_asset", "id").distinct("image_asset")

    # Optional sort. DISTINCT ON (one row per image) needs its own ordering, so pick the rows first
    # and sort the picked rows. No sort asked for keeps the original (fast) order.
    if sort in GALLERY_SORTS:
        final_qs = base_qs.filter(pk__in=final_qs.values("pk")).order_by(*GALLERY_SORTS[sort][1], "id")

    # Critical: Fetch taxon in the same SQL call to guarantee O(1) performance
    final_qs = final_qs.select_related("image_asset", "taxon")

    # Cache total count by query signature to bypass expensive COUNT(*) SQL query on page flips
    count_cache_key = params["count_cache_key"]
    cached_total_count = cache.get(count_cache_key)

    paginator = Paginator(final_qs, page_size)
    if cached_total_count is not None:
        paginator.count = cached_total_count
    else:
        cached_total_count = paginator.count
        cache.set(count_cache_key, cached_total_count, params["filters_cache_ttl"])

    page = request.GET.get("page", 1)
    try:
        beetles_page = paginator.page(page)
    except PageNotAnInteger:
        beetles_page = paginator.page(1)
    except EmptyPage:
        beetles_page = paginator.page(paginator.num_pages)

    from django.utils.safestring import mark_safe

    from .templatetags.beetle_tags import digit_groups_text
    current_page = beetles_page.number
    page_options_html = mark_safe("".join(
        f'<option value="{p}"{" selected" if p == current_page else ""}>{digit_groups_text(p)}</option>'
        for p in range(1, paginator.num_pages + 1)
    ))

    # --- helper functions OUTSIDE the loop to prevent O(N) memory allocation ---
    def clean_val(val):
        return val if val and str(val).lower() != "unknown" else None

    # Enrichment
    for b in beetles_page.object_list:
        # 1. Resolve Reference natively from the database join
        if b.taxon:
            b.ref_scientificName = clean_val(b.taxon.scientific_name)
            b.ref_genus = clean_val(b.taxon.genus)
            b.ref_species = clean_val(b.taxon.species)
            b.ref_subfamily = clean_val(b.taxon.subfamily)
            b.ref_tribe = clean_val(b.taxon.tribe)
            b.ref_subtribe = clean_val(b.taxon.subtribe)
            b.ref_subspecies = clean_val(b.taxon.subspecies)
        else:
            b.ref_scientificName = b.ref_genus = b.ref_species = b.ref_subfamily = b.ref_tribe = b.ref_subtribe = b.ref_subspecies = None

        # 2. Aggregation Logic Initialization
        b.siblings_count = 0
        b.has_multiple_aspect = False
        b.has_multiple_country = False
        b.has_multiple_sex = False
        b.has_multiple_subfamily = False
        b.has_multiple_tribe = False
        b.has_multiple_subtribe = False
        b.has_multiple_genus = False
        b.has_multiple_species = False
        b.has_multiple_subspecies = False
        b.warn_large = False

        if b.image_asset:
            siblings = getattr(b.image_asset, 'active_siblings', None)
            if siblings is None:
                siblings = [s for s in b.image_asset.specimens.all() if not s.is_deleted]
            b.siblings_count = len(siblings)
            # Only the boxed ROIs are counted ("ROI badge" on the grid tile, #618 browser-roi-badge), same as
            # the "ROI n of m" count on the detail page: a sibling without a box doesn't make this one a duplicate.
            b.boxed_count = sum(1 for s in siblings if s.bbox_x is not None)

            # Only calculate multiple attributes if there is more than 1 sibling
            if b.siblings_count > 1:
                b.has_multiple_aspect = len({s.aspect for s in siblings}) > 1
                b.has_multiple_country = len({s.collection_country for s in siblings}) > 1
                b.has_multiple_sex = len({s.specimen_sex for s in siblings}) > 1

                # Taxonomy Aggregation via DB instances
                taxa = {s.taxon_id for s in siblings}
                if len(taxa) > 1:
                    b.has_multiple_subfamily = len({s.taxon.subfamily for s in siblings if s.taxon}) > 1
                    b.has_multiple_tribe = len({s.taxon.tribe for s in siblings if s.taxon}) > 1
                    b.has_multiple_subtribe = len({s.taxon.subtribe for s in siblings if s.taxon}) > 1
                    b.has_multiple_genus = len({s.taxon.genus for s in siblings if s.taxon}) > 1
                    b.has_multiple_species = len({s.taxon.species for s in siblings if s.taxon}) > 1
                    b.has_multiple_subspecies = len({s.taxon.subspecies for s in siblings if s.taxon}) > 1

            b.warn_large = (b.image_asset.image_size_bytes or 0) >= WARN_IMAGE_SIZE_BYTES
        else:
            b.siblings_count = 0
            b.boxed_count = 0
            b.warn_large = False

    context = {
        **base_context,
        "shell_mode": False,
        "beetles": beetles_page,
        "paginator": paginator,
        "page_obj": beetles_page,
        "is_paginated": beetles_page.has_other_pages(),
        "page_options_html": page_options_html,
        "ignored_tokens": ignored_tokens,
        "total_matches": paginator.count,
        "filter_groups": filter_context,
    }

    if is_ajax:
        response = render(request, "beetles/includes/gallery_results.html", context)
        response["Cache-Control"] = "private, no-store"
        patch_vary_headers(response, ("X-Requested-With",))
        return response

    response = render(request, "beetles/image_browser.html", context)
    patch_vary_headers(response, ("X-Requested-With",))
    return response


@area_required(DETAILS)
def beetle_detail(request, beetle_id):

    # Fetch main object, aggressively joining taxon and image_asset to prevent extra queries
    beetle = get_object_or_404(
        Beetles.objects.filter(is_deleted=False).select_related("taxon", "image_asset"),
        pk=beetle_id,
    )

    # 1. Siblings (Same Image, different specimen records) - For Pagination inside the card
    siblings = []
    if beetle.image_asset:
        # Explicitly filter the database query to exclude soft-deleted siblings
        # so the details page count and pagination arrows remain perfectly accurate.
        siblings = list(
            beetle.image_asset.specimens.filter(is_deleted=False).order_by("id")
        )

    # Only the ROIs with a box are counted ("ROI n of m") and walked by the arrows. A beetle without a box is shown on
    # its own, with no count and no arrows.
    boxed = [s for s in siblings if s.bbox_x is not None]
    prev_sibling = None
    next_sibling = None
    current_index = 0
    total_siblings = len(boxed)

    for i, s in enumerate(boxed):
        if s.id == beetle.id:
            current_index = i + 1
            if i > 0:
                prev_sibling = boxed[i - 1]
            if i < total_siblings - 1:
                next_sibling = boxed[i + 1]
            break

    # Every boxed ROI of the photo, drawn on it as a link to its own page (#536). Numbered as in "ROI n of m"; the
    # biggest come first, so a box inside another is drawn over it and gets its own clicks.
    photo_boxes = sorted(
        ({"roi": s, "number": i, "current": s.id == beetle.id}
         for i, s in enumerate(boxed, start=1)),
        key=lambda b: -(b["roi"].bbox_width or 0) * (b["roi"].bbox_height or 0),
    )

    # 2. Related Specimens (Same Specimen ID, different Images) - For "More images" section
    related_specimens = []
    if beetle.depicts_specimen and beetle.depicts_specimen.strip():
        related_qs = (
            Beetles.objects
            .filter(depicts_specimen=beetle.depicts_specimen, is_deleted=False)
            .exclude(pk=beetle.id)  # Exclude current record
        )
        if beetle.image_asset_id:
            related_qs = related_qs.exclude(image_asset_id=beetle.image_asset_id)
        related_specimens = list(
            related_qs
            .order_by("image_asset", "id")
            .distinct("image_asset")  # One card per image
            .select_related("image_asset")[:24]
        )

    # Database-based enrichment (Replaces CSV-based species_ref)
    ref_species = None
    if beetle.taxon:
        ref_species = {
            "scientificName": beetle.taxon.scientific_name,
            "scientificNameAuthority": beetle.taxon.scientific_name_authority,
            "subfamily": beetle.taxon.subfamily,
            "tribe": beetle.taxon.tribe,
            "subtribe": beetle.taxon.subtribe,
            "genus": beetle.taxon.genus,
            "species": beetle.taxon.species,
            "subspecies": beetle.taxon.subspecies,
            "authority": beetle.taxon.authority,
            "authorityYear": beetle.taxon.authority_year,
            "originalGenus": beetle.taxon.original_genus,
        }
    # Reuse cached Taxon latest update timestamp (avoids an extra unindexed query on every detail view)
    from .context_processors import get_latest_taxon_updated_at
    latest_taxon_update = get_latest_taxon_updated_at()
    if latest_taxon_update:
        ref_version = f"Database Managed (Last CSV Sync: {timezone.localtime(latest_taxon_update).strftime('%Y-%m-%d %H:%M %Z')})"
    else:
        ref_version = "Database Managed (No Sync History)"

    can_download_original = image_previews.can_access_originals(request.user)
    photo_url = beetle.display_url if can_download_original else beetle.preview_url

    return render(
        request,
        "beetles/detail.html",
        {
            "report_reasons": REPORT_REASONS,
            "beetle": beetle, 
            "photo_url": photo_url,
            "can_download_original": can_download_original,
            # every other name this ROI was given, most recent first (the shown one is the most reliable)
            "other_names": list(beetle.names.exclude(valid_species_id=beetle.depicts_valid_name_id or "").select_related("taxon")[:20]),
            "ref_species": ref_species, 
            "ref_version": ref_version,
            "siblings": siblings,
            "total_siblings": total_siblings,
            "current_sibling_index": current_index,
            "prev_sibling": prev_sibling,
            "next_sibling": next_sibling,
            "photo_boxes": photo_boxes,
            "related_specimens": related_specimens,
            "ai_suggestions": suggestions_for([beetle]).get(beetle.id, []),
            # Edit opens the annotation page: shown to global box curators or scoped users who can edit this unvalidated image
            "can_annotate": has_area(request.user, BOXES) or scoped_access.can_edit_image(request.user, beetle.image_asset),
            # Deselect Browse in the Images tab strip so clicking Browse clearly returns to the Image Browser
            TAB_CURRENT_KEY: "__none__",
        },
    )


def _serve_asset_preview(request, asset_id, max_side):
    asset = ImageAsset.objects.filter(pk=asset_id, is_deleted=False).first()
    if asset is None or not asset.image_file:
        raise Http404("Image not found.")
    path, content_type = image_previews.ensure_preview(asset, max_side=max_side)
    if path is not None:
        response = FileResponse(open(path, "rb"), content_type=content_type)
        response["Cache-Control"] = MEDIA_IMAGE_CACHE
        return response
    if asset.thumb_small and asset.thumb_small.name:
        try:
            if asset.thumb_small.storage.exists(asset.thumb_small.name):
                ctype = mimetypes.guess_type(asset.thumb_small.name)[0] or "image/webp"
                response = FileResponse(asset.thumb_small.open("rb"), content_type=ctype)
                response["Cache-Control"] = "public, max-age=300"
                return response
        except OSError:
            logger.warning("Could not open fallback thumbnail for image %s", asset.id, exc_info=True)
    raise Http404("Preview not available.")


@require_GET
def image_preview_serve(request, asset_id):
    """Serve a cached ~720px WebP web preview for an ImageAsset (publicly cacheable)."""
    return _serve_asset_preview(request, asset_id, image_previews.PREVIEW_MAX_SIDE)


@require_GET
def image_card_preview_serve(request, asset_id):
    """Serve a cached ~320px WebP card preview for an ImageAsset (publicly cacheable)."""
    return _serve_asset_preview(request, asset_id, image_previews.CARD_PREVIEW_MAX_SIDE)


@never_cache
def create_account(request):
    """A superuser makes an account for someone (people make their own on the Sign up page).

    An account that is made redirects to ?created=<username> (post, redirect, get), which shows the confirmation
    only: the form comes back through "Create another account", and refreshing never sends it again. never_cache:
    going Back fetches a blank form instead of the browser's copy with what was typed.
    """
    # --- Security Check: only superusers make accounts for others ---
    if not request.user.is_superuser:
        messages.info(request, "Use \"Sign up\" to make an account.")
        return redirect("login")
    # ---------------------------------------------
    
    if request.method == "POST":
        form = TailwindUserCreationForm(request.POST)
        if form.is_valid():
            user = form.save()
            return redirect(f"{reverse('create_account')}?{urlencode({'created': user.username})}")
    else:
        created = request.GET.get("created", "")
        if created and get_user_model().objects.filter(username=created).exists():
            return render(request, "accounts/signup.html", {"created_username": created})
        form = TailwindUserCreationForm()
    return render(request, "accounts/signup.html", {"form": form})

@area_required(DOWNLOAD)
def start_batch_download(request):
    # --- Handle GET requests gracefully (Fixes Login Redirect 405) ---
    if request.method != "POST":
        # If a user arrives here via GET (e.g. after logging in), 
        # redirect them to the gallery to try again.
        messages.info(request, "Please select items to download.")
        return redirect("beetles_image_browser")
    # ----------------------------------------------------------------------

    from .utils import FILTERS_CONFIG

    """
    Create a DownloadJob for either:
      - selection_mode=ids: comma-separated UUIDs in 'selected_ids'
      - selection_mode=query: current q string in 'q' PLUS any advanced filters in POST
    This records intent only; files are built later by a worker/command.
    """
    mode = (request.POST.get("selection_mode") or "").strip()
    q_str = (request.POST.get("q") or "").strip()

    # Anyone who can download may leave the images out ("Metadata only")
    include_images = request.POST.get("download_type") != "metadata_only"

    total = request.POST.get("total_matches")
    try:
        total = int(total) if total is not None else 0
    except ValueError:
        total = 0

    if mode not in ("ids", "query"):
        messages.error(request, "Invalid selection mode.")
        return redirect("beetles_image_browser")

    # If query mode, we need to capture ALL filters, not just 'q'.
    # We will serialize them into query_string as JSON.
    final_query_string = ""
    
    if mode == "query":
        # 1. Harvest Facet Filters
        active_filters = {}
        for cfg in FILTERS_CONFIG:
            vals = request.POST.getlist(cfg["param"])
            clean_vals = [v.strip() for v in vals if v.strip()]
            if clean_vals:
                active_filters[cfg["param"]] = clean_vals

        # 2. Harvest Ranges
        ranges = {
            "size_min": request.POST.get("size_min", "").strip(),
            "size_max": request.POST.get("size_max", "").strip(),
            "res_min": request.POST.get("res_min", "").strip(),
            "res_max": request.POST.get("res_max", "").strip(),
        }
        
        # 3. Pack into JSON
        query_payload = {
            "q": q_str,
            "filters": active_filters,
            "ranges": ranges
        }
        final_query_string = json.dumps(query_payload)

    job = DownloadJob.objects.create(
        requested_by=request.user,
        selection_mode=mode,
        query_string=final_query_string if mode == "query" else "",
        total_requested=total if mode == "query" else 0,
        status=DownloadJob.Status.PENDING,
        include_images=include_images,
    )

    if mode == "ids":
        # Accept common patterns
        raw_ids_str = ",".join(request.POST.getlist("selected_ids")).strip()

        if not raw_ids_str:
            alt_list = (
                request.POST.getlist("selected_ids[]")
                or request.POST.getlist("selected")
                or []
            )
            if alt_list:
                raw_ids_str = ",".join(alt_list)

        # Parse UUIDs from CSV string
        ids = []
        seen = set()
        for s in [x.strip() for x in raw_ids_str.split(",") if x.strip()]:
            try:
                uuid.UUID(s)
                if s not in seen:
                    ids.append(s)
                    seen.add(s)
            except Exception:
                pass

        # --- LAST-CHANCE RESCUE ---
        # If still empty, scan ALL POST fields for anything that looks like a UUID.
        if not ids:
            for k in request.POST.keys():
                for v in request.POST.getlist(k):
                    sv = (v or "").strip()
                    try:
                        uuid.UUID(sv)
                        if sv not in seen:
                            ids.append(sv)
                            seen.add(sv)
                    except Exception:
                        continue
        
        if not ids:
            # Keep the job (FAILED) so it appears in My Files for visibility.
            job.status = DownloadJob.Status.FAILED
            job.error_message = "No valid rows were selected (IDs missing or malformed)."
            job.save(update_fields=["status", "error_message"])
            messages.error(request, "No valid rows were selected.")
            return redirect("data_management")

        job.set_ids(ids)
        job.total_requested = len(ids)
        job.save(update_fields=["selected_ids_json", "total_requested"])


    build_downloads_task.delay(job.id)
    messages.success(request, "Download started. Track progress below in the Activity Logs.")
    return redirect("data_management")
    

def _species_tables_context(user):
    """Version info and archive lists for the Species tables tool (Taxonomy -> Data)."""
    if not has_area(user, SPECIES):
        return {
            "valid_species_archives": "[]",
            "described_names_archives": "[]",
            "current_valid_species": "null",
            "current_described_names": "null",
            "species_ref_status": {},
            "described_names_ref_status": {},
            "initial_archives": [],
            "initial_current": None,
        }

    try:
        from .context_processors import get_latest_taxon_updated_at
        latest_updated_at = get_latest_taxon_updated_at()
        if latest_updated_at:
            t_label = f"Database Managed (Last Sync: {timezone.localtime(latest_updated_at).strftime('%Y-%m-%d %H:%M %Z')})"
            t_timestamp = latest_updated_at.isoformat()
        else:
            t_label = "Database Managed (v2.0)"
            t_timestamp = timezone.now().isoformat()
    except Exception:
        logger.warning("Could not read the taxonomy's last update for the data page", exc_info=True)
        t_label = "Database Managed (v2.0)"
        t_timestamp = timezone.now().isoformat()

    species_ref_status = {"label": t_label, "version": "v2.0"}
    described_names_ref_status = {"label": t_label, "version": "v2.0"}
    current_file_obj = {"timestamp": t_timestamp, "filename": "Active_Database_Export.csv"}

    def fetch_archives(ref_type):
        archive_dir = f"reference/archive/{ref_type}"
        archives = []
        try:
            if default_storage.exists(archive_dir):
                _, files = default_storage.listdir(archive_dir)
                for f in files:
                    if f.endswith(".csv"):
                        try:
                            mtime = default_storage.get_modified_time(f"{archive_dir}/{f}")
                            ts = mtime.isoformat()
                        except Exception:
                            ts = timezone.now().isoformat()
                        archives.append({"filename": f, "timestamp": ts})
                archives.sort(key=lambda x: x["filename"], reverse=True)
        except Exception:
            logger.warning("Could not list the %s archives", ref_type, exc_info=True)
        return archives

    vs_archives = fetch_archives("valid_species")
    dn_archives = fetch_archives("described_names")
    return {
        "valid_species_archives": json.dumps(vs_archives),
        "described_names_archives": json.dumps(dn_archives),
        "current_valid_species": json.dumps(current_file_obj),
        "current_described_names": json.dumps(current_file_obj),
        "species_ref_status": species_ref_status,
        "described_names_ref_status": described_names_ref_status,
        "initial_archives": vs_archives,
        "initial_current": current_file_obj,
    }


@area_required((UPLOAD, UPDATE))
def images_data(request):
    """Images -> Data: upload new images (ZIP + CSV), update metadata (CSV), and field definitions."""
    return render(request, "beetles/images_data.html", {
        "chunk_bytes": chunked_upload.CHUNK_BYTES,
    })


@area_required((BULK_FACTS, SPECIES, LOAD_DATA))
def taxonomy_data(request):
    """Taxonomy -> Data: modal hub for bulk facts upload, bulk spreadsheet edits, species tables, and edit history."""
    from django.db.models import Count
    from . import knowledge_sheet, knowledge_words, morph_alignment_upload, morph_game
    from .knowledge_models import KnowledgeLoadJob, KnowledgeUpload
    from .knowledge_people import shown_name

    can_load = has_area(request.user, LOAD_DATA)
    can_bulk = has_area(request.user, BULK_FACTS)
    latest_release = KnowledgeRelease.objects.first() if can_load else None
    active_load_job = (
        KnowledgeLoadJob.objects.filter(
            status__in=(KnowledgeLoadJob.Status.QUEUED, KnowledgeLoadJob.Status.LOADING)
        ).first()
        if can_load
        else None
    )
    load_history = (
        list(KnowledgeLoadJob.objects.select_related("uploaded_by").all()[:20])
        if can_load
        else []
    )
    bulk_uploads = []
    if can_bulk:
        bulk_uploads = list(KnowledgeUpload.objects.select_related("user").order_by("-pk")[:20])
        for upload in bulk_uploads:
            upload.by = shown_name(upload.user.username) if upload.user else "a former member"

    history_statuses = (
        KnowledgeEdit.Status.ACCEPTED,
        KnowledgeEdit.Status.TAKEN,
        KnowledgeEdit.Status.DECLINED,
        KnowledgeEdit.Status.UNDONE,
    )
    counts = dict(
        KnowledgeEdit.objects.filter(status__in=history_statuses)
        .values_list("status")
        .annotate(n=Count("pk"))
    )
    history_counts = {
        "accepted": counts.get(KnowledgeEdit.Status.ACCEPTED, 0),
        "taken": counts.get(KnowledgeEdit.Status.TAKEN, 0),
        "declined": counts.get(KnowledgeEdit.Status.DECLINED, 0),
        "undone": counts.get(KnowledgeEdit.Status.UNDONE, 0),
    }
    history_counts["all"] = sum(history_counts.values())
    history_edits = list(
        KnowledgeEdit.objects.filter(status__in=history_statuses)
        .select_related("fact", "user", "decided_by")
        .order_by("-decided_at", "-id")[:50]
    )
    is_facts_editor = has_area(request.user, FACTS)
    knowledge_edits.described(history_edits, request.user, is_facts_editor)
    morph_upload_max_bytes = morph_alignment_upload.max_upload_bytes()
    morph_upload_max_mb = max(1, morph_upload_max_bytes // (1024 * 1024))
    return render(request, "beetles/taxonomy_data.html", {
        **_species_tables_context(request.user),
        "latest_release": latest_release,
        "active_load_job": active_load_job,
        "load_history": load_history,
        "bulk_max_mb": knowledge_sheet.MAX_BYTES // 1024 // 1024,
        "bulk_max_changes": knowledge_sheet.MAX_CHANGES,
        "bulk_kinds": [one.title for one in knowledge_words.ADDABLE],
        "bulk_uploads": bulk_uploads,
        "chunk_bytes": chunked_upload.CHUNK_BYTES,
        "history_edits": history_edits,
        "history_counts": history_counts,
        "is_facts_editor": is_facts_editor,
        "morph_export": morph_game.export_summary(request.user),
        "morph_upload_max_bytes": morph_upload_max_bytes,
        "morph_upload_max_mb": morph_upload_max_mb,
        "morph_upload_hint": f".csv, .csv.gz, or .json, up to {morph_upload_max_mb} MB",
    })


@area_required(MY_DATA)
def data_management(request):
    """Account -> My data: personal activity logs (downloads, image uploads, metadata updates)."""
    batches = list(UploadBatch.objects.filter(uploaded_by=request.user).order_by("-created_at"))
    download_jobs = list(DownloadJob.objects.filter(requested_by=request.user).order_by("-created_at"))
    update_batches = list(UpdateBatch.objects.filter(uploaded_by=request.user).order_by("-created_at"))

    show_uploads = has_area(request.user, UPLOAD) or bool(batches)
    show_updates = has_area(request.user, UPDATE) or bool(update_batches)

    return render(
        request,
        "beetles/data_management.html",
        {
            "batches": batches if show_uploads else [],
            "download_jobs": download_jobs,
            "update_batches": update_batches if show_updates else [],
            "show_uploads": show_uploads,
            "show_updates": show_updates,
        }
    )


@area_required(SPECIES)
def download_taxonomy_ref(request):
    storage_key = getattr(settings, "VALID_SPECIES_PATH", "reference/valid_species.csv")
    try:
        f = default_storage.open(storage_key, "rb")
    except Exception:
        raise Http404("Taxonomy reference file is not available.")

    filename = f"valid_species_{timezone.localtime().strftime('%Y%m%d_%H%M%S')}.csv"
    resp = FileResponse(f, content_type="text/csv")
    resp["Content-Disposition"] = f'attachment; filename="{filename}"'
    return resp

@area_required(SPECIES)
def download_described_names_ref(request):
    storage_key = getattr(settings, "DESCRIBED_NAMES_PATH", "reference/described_names.csv")
    try:
        f = default_storage.open(storage_key, "rb")
    except Exception:
        raise Http404("Described names reference file is not available.")

    filename = f"described_names_{timezone.localtime().strftime('%Y%m%d_%H%M%S')}.csv"
    resp = FileResponse(f, content_type="text/csv")
    resp["Content-Disposition"] = f'attachment; filename="{filename}"'
    return resp

@area_required(SPECIES)
def download_taxonomy_archive(request, ref_type, filename):
    """
    Download an archived version of a taxonomy reference CSV.
    ref_type: 'valid_species' or 'described_names'
    filename: the archived filename
    """
    # Validate ref_type
    if ref_type not in ['valid_species', 'described_names']:
        raise Http404("Invalid reference type")

    # Construct path
    archive_path = f"reference/archive/{ref_type}/{filename}"

    # Security: ensure filename doesn't contain path traversal
    if '..' in filename or '/' in filename or '\\' in filename:
        raise Http404("Invalid filename")

    # Ensure file exists
    if not default_storage.exists(archive_path):
        raise Http404("Archive file not found")

    # Open and stream the file
    try:
        f = default_storage.open(archive_path, "rb")
    except Exception:
        raise Http404("Could not open archive file")

    resp = FileResponse(f, content_type="text/csv")
    resp["Content-Disposition"] = f'attachment; filename="{filename}"'

    return resp

def _sanitize_archive_label(label: str) -> str:
    cleaned = re.sub(r"[^A-Za-z0-9._-]+", "_", (label or "").strip()).strip("._-")
    return cleaned[:60]


def _replace_taxonomy_reference(ref_type: str, storage_key: str, uploaded_file, label: str = "") -> str:
    """
    Stage an uploaded taxonomy reference CSV in a temporary file, run migrate_taxonomy_to_db
    against it, and only after the rebuild succeeds archive the previous live file and replace storage_key.
    """
    from . import species_draft
    from .models import Synonym, Taxon

    previous_bytes = None
    if default_storage.exists(storage_key):
        with default_storage.open(storage_key, "rb") as fh:
            previous_bytes = fh.read()
    elif ref_type == "valid_species" and Taxon.objects.exists():
        previous_bytes = species_draft.export_valid_species_csv()
    elif ref_type == "described_names" and Synonym.objects.exists():
        previous_bytes = species_draft.export_described_names_csv()

    new_bytes = uploaded_file.read()
    tmp_path = None
    try:
        with tempfile.NamedTemporaryFile(mode="wb", suffix=".csv", delete=False) as tmp:
            tmp.write(new_bytes)
            tmp_path = tmp.name
        cmd_kw = {"species": tmp_path} if ref_type == "valid_species" else {"synonyms": tmp_path}
        call_command("migrate_taxonomy_to_db", **cmd_kw)
    finally:
        if tmp_path and os.path.exists(tmp_path):
            try:
                os.unlink(tmp_path)
            except OSError:
                pass

    archived_path = ""
    if previous_bytes is not None:
        now = timezone.now()
        stamp = timezone.localtime(now).strftime("%Y%m%d_%H%M%S")
        safe_label = _sanitize_archive_label(label)
        base = f"{ref_type}_{stamp}_{safe_label}" if safe_label else f"{ref_type}_{stamp}"
        archive_dir = f"reference/archive/{ref_type}"
        archive_path = f"{archive_dir}/{base}.csv"
        if default_storage.exists(archive_path):
            archive_path = f"{archive_dir}/{base}_{now.microsecond:06d}.csv"
        default_storage.save(archive_path, ContentFile(previous_bytes))
        archived_path = archive_path

    if default_storage.exists(storage_key):
        default_storage.delete(storage_key)
    default_storage.save(storage_key, ContentFile(new_bytes))
    return archived_path


@area_required(SPECIES)
@keep_messages_for_reload
def admin_valid_species(request):
    current_status = {'label': 'Database Managed (v2.0)', 'version': 'v2.0'}

    if request.method == "POST":
        form = ValidSpeciesUploadForm(request.POST, request.FILES)
        if form.is_valid() and request.FILES:
            # Extract the uploaded file gracefully
            uploaded_file = request.FILES.get('file') or list(request.FILES.values())[0]
            if uploaded_file.size and uploaded_file.size > _reference_csv_max():
                messages.error(request, f"Reference .csv is too large ({_format_size(uploaded_file.size)}); the limit is {_format_size(_reference_csv_max())}.")
                return redirect("admin_valid_species")

            storage_key = getattr(settings, "VALID_SPECIES_PATH", "reference/valid_species.csv")
            label = form.cleaned_data.get("label", "")

            # Validate & rebuild DB from a temporary staged file BEFORE archiving/replacing the live CSV
            try:
                _replace_taxonomy_reference("valid_species", storage_key, uploaded_file, label=label)
                messages.success(request, "Accepted species uploaded: the taxonomy was successfully rebuilt and every beetle re-linked.")
            except CommandError as e:
                # The command's own words for a file it refuses, e.g. "... The existing taxonomy was kept."
                messages.error(request, f"Upload rejected; database rebuild failed: {e}")
            except Exception:
                # Anything else goes to the server log, not into the page (CodeQL py/stack-trace-exposure)
                logger.exception("Taxonomy rebuild after a reference upload failed")
                messages.error(request, "Upload rejected; database rebuild failed. The existing reference file was kept. The server log has the details.")

            return redirect("admin_valid_species")
        else:
            messages.error(request, "Invalid file submission.")
    else:
        form = ValidSpeciesUploadForm()

    return render(request, "admin/tools_valid_species.html", {"form": form, "status": current_status})


@area_required(SPECIES)
@keep_messages_for_reload
def admin_described_names(request):
    current_status = {'label': 'Database Managed (v2.0)', 'version': 'v2.0'}

    if request.method == "POST":
        form = DescribedNamesUploadForm(request.POST, request.FILES)
        if form.is_valid() and request.FILES:
            uploaded_file = request.FILES.get('file') or list(request.FILES.values())[0]
            if uploaded_file.size and uploaded_file.size > _reference_csv_max():
                messages.error(request, f"Reference .csv is too large ({_format_size(uploaded_file.size)}); the limit is {_format_size(_reference_csv_max())}.")
                return redirect("admin_described_names")

            storage_key = getattr(settings, "DESCRIBED_NAMES_PATH", "reference/described_names.csv")
            label = form.cleaned_data.get("label", "")

            try:
                _replace_taxonomy_reference("described_names", storage_key, uploaded_file, label=label)
                messages.success(request, "Synonyms and old names uploaded: the taxonomy was successfully rebuilt and every beetle re-linked.")
            except CommandError as e:
                # The command's own words for a file it refuses, e.g. "... The existing taxonomy was kept."
                messages.error(request, f"Upload rejected; database rebuild failed: {e}")
            except Exception:
                # Anything else goes to the server log, not into the page (CodeQL py/stack-trace-exposure)
                logger.exception("Taxonomy rebuild after a reference upload failed")
                messages.error(request, "Upload rejected; database rebuild failed. The existing reference file was kept. The server log has the details.")

            return redirect("admin_described_names")
        else:
            messages.error(request, "Invalid file submission.")
    else:
        form = DescribedNamesUploadForm()

    return render(request, "admin/tools_described_names.html", {"form": form, "status": current_status})
    
UPDATE_ALLOWED_FIELDS = [
    "alias_id", "image_institution", "photographer", "image_email", 
    "photo_usage_statement", "aspect", "resolution_in_ppmm", "image_notes", 
    "image_date_taken", "image_has_multiple_individuals", "depicts_specimen", 
    "depicts_valid_name_id", "depicts_described_name_id", "depicts_name_verbatim", 
    "collection_country", "collection_stateProvince", "specimen_sex", 
    "specimen_type_status", "specimen_notes",
    "bbox_x", "bbox_y", "bbox_width", "bbox_height",
    "bbox_is_validated", "is_validated"
]
UPDATE_REQUIRED_COLS = {"record_id"} | set(UPDATE_ALLOWED_FIELDS)
UPDATE_OPTIONAL_COLS = {"update_notes", "label_source", "label_source_detail"}
UPDATE_IGNORED_COLS = {
    "image_id", "taxonomy_scientific_name", "taxonomy_subfamily", 
    "taxonomy_tribe", "taxonomy_genus", "taxonomy_species", "original_filename"
}

@area_required(UPDATE)
@keep_messages_for_reload
def update_upload(request):
    """
    Staff-only portal to submit a CSV of metadata updates by Record ID (UUID).
    Quick preflight:
      - .csv present and within size limit
      - headers match exactly (required set + optional 'update_notes', no extras)
      - pandas can open CSV
    Creates an UpdateBatch in 'staging'. Full validation/diff/apply comes next steps.
    """
    back = _upload_return_target(request)
    if request.method != "POST":
        return redirect(back)

    csv_file = request.FILES.get("csv_file") or request.FILES.get("csv")
    if not csv_file:
        messages.error(request, "Please attach a .csv file.")
        return redirect(back)

    ext = os.path.splitext(csv_file.name)[1].lower()
    if ext != ".csv":
        messages.error(request, "The update file must be a .csv.")
        return redirect(back)

    CSV_MAX = getattr(settings, "MAX_UPLOAD_SIZE_CSV", 10 * 1024 * 1024)  # 10 MB default
    if csv_file.size and csv_file.size > CSV_MAX:
        messages.error(request, f"Update .csv is too large ({_format_size(csv_file.size)}); the limit is {_format_size(CSV_MAX)}.")
        return redirect(back)

    # Create the UpdateBatch row so we have an ID + on-disk path
    batch = UpdateBatch.objects.create(
        uploaded_by=request.user,
        original_filename=csv_file.name,
        status=UpdateBatch.Status.STAGING,
    )
    batch.file.save(csv_file.name, csv_file, save=False)
    batch.size_bytes = batch.file.size or 0
    # Best-effort checksum for idempotency later
    try:
        batch.compute_sha256_from_disk()
    except Exception:
        pass
    batch.save()

    # Quick preflight with pandas (header checks only)
    if pd is None:
        messages.warning(request, "File received. Note: server missing pandas; skipping quick checks.")
        return redirect(back)

    errors = []
    try:
        df = pd.read_csv(batch.file.path, dtype=str, keep_default_na=False)
        # normalize headers (strip whitespace and UTF-8 BOM)
        df.columns = modern_columns(df.columns)
    except Exception as e:
        batch.mark_rejected_and_move(f"Cannot open CSV: {e}")
        messages.error(request, "Update rejected: cannot open CSV.")
        return redirect(back)

    # Header contract: exact match = required set + optional 'update_notes'; no extras, no missing.
    cols = set(df.columns)

    missing = UPDATE_REQUIRED_COLS - cols
    extras = cols - (UPDATE_REQUIRED_COLS | UPDATE_OPTIONAL_COLS | UPDATE_IGNORED_COLS)

    if missing:
        errors.append(f"Missing required columns: {sorted(missing)}")
    if extras:
        errors.append(f"Unexpected extra columns: {sorted(extras)}")

    if "record_id" in cols:
        # light sanity: looks like UUIDs?
        sample_ids = [s for s in (str(v).strip() for v in df["record_id"].head(20).tolist()) if s]
        badly_formed = []
        for s in sample_ids:
            if str(s).strip().lower() == "new":
                continue  # a row that adds a specimen/box to an image (see process_single_update)
            try:
                uuid.UUID(str(s).strip())
            except Exception:
                badly_formed.append(s)
                if len(badly_formed) >= 3:
                    break
        if badly_formed:
            errors.append(f"'record_id' appears to contain non-UUID values (examples: {badly_formed[:3]})")

    if errors:
        reason = "; ".join(map(str, errors))[:2000]
        batch.mark_rejected_and_move(reason)
        messages.error(request, "Update rejected: " + reason)
        return redirect(back)

    # -- Starting background validate+apply for this update batch --
    process_update_task.delay(batch.id)

    messages.success(
        request,
            "Update file received. Full validation will run in the background; "
            "track the status in Account -> My data."
    )
    return redirect(back)


def _hourly_saves(request):
    """The cache key and count of what the AI page kept for this person (or address) this hour."""
    from django.core.cache import cache
    who = request.user.pk if request.user.is_authenticated else request.META.get("REMOTE_ADDR", "")
    key = f"classifier-saves:{who}"
    return key, cache.get(key, 0)


def _prepare_to_keep(request, image_bytes):
    """
    Start making a submitted image ready to keep while IBBI-AI answers (classify_assist.prepare_ahead), so that work
    no longer adds to the wait for the answer. None, and nothing is done, when the image will not be kept whatever
    IBBI-AI finds: the person opted out, an example, the hourly limit, too large. Never fails the classification.
    """
    from . import classify_assist

    try:
        if not has_area(request.user, AI_KEEP_PHOTO):
            return None
        if request.POST.get("keep_image") == "0" or len(image_bytes) > classify_assist.MAX_SUBMISSION_BYTES:
            return None
        if _hourly_saves(request)[1] >= classify_assist.SUBMISSIONS_PER_HOUR:
            return None
        return classify_assist.prepare_ahead(image_bytes)
    except Exception:
        logger.exception("Could not start making the image sent to the classifier ready to keep")
        return None


def _keep_classifier_image(request, image_bytes, filename, data, ahead=None):
    """
    Keep a submitted image that has a beetle in it (unvalidated, with the proposed labels). Never fails the
    classification, and is limited per person so the public page cannot be used to fill the disk. ``ahead`` is the
    work on the image that was started before IBBI-AI answered (_prepare_to_keep), if any.
    """
    from django.core.cache import cache
    from . import classify_assist

    try:
        if not has_area(request.user, AI_KEEP_PHOTO):
            return classify_assist.NOT_SAVED
        if request.POST.get("keep_image") == "0":
            return classify_assist.OPTED_OUT   # the person asked us not to keep it (or it is a built-in example)
        if data.get("status") != "success" or not classify_assist.keepable(data):
            return classify_assist.NOT_SAVED
        key, count = _hourly_saves(request)
        if count >= classify_assist.SUBMISSIONS_PER_HOUR:
            return classify_assist.NOT_SAVED
        prepared = ahead.wait() if ahead is not None else None   # ready long before the answer, as a rule
        outcome = classify_assist.save_classifier_submission(image_bytes, filename, data, request.user, prepared)
        if outcome == classify_assist.SAVED:
            cache.set(key, count + 1, 3600)
        return outcome
    except Exception:
        logger.exception("Could not keep the image sent to the classifier")
        return "not_saved"


def _keep_ai_suggestions(request, asset, data):
    """
    A gallery photo run from its specimen page: keep the AI's names on its ROIs that have none as good yet.
    Limited like kept images (not for accounts that may generate AI recommendations on the annotation page anyway),
    and never fails the classification. Returns (outcome, how many ROIs got one).
    """
    from django.core.cache import cache
    from . import classify_assist

    try:
        if not classify_assist.keepable(data):
            return classify_assist.NOT_SAVED, 0
        limited = not has_area(request.user, AI_RECOMMEND)
        key, count = _hourly_saves(request)
        if limited and count >= classify_assist.SUBMISSIONS_PER_HOUR:
            return classify_assist.NOT_SAVED, 0
        user = request.user if request.user.is_authenticated else None
        attached = classify_assist.attach_suggestions(asset, data, user)
        if not attached:
            return classify_assist.NOTHING_NEW, 0
        if limited:
            cache.set(key, count + 1, 3600)
        return classify_assist.ATTACHED, attached
    except Exception:
        logger.exception("Could not keep the AI's names for a gallery photo")
        return classify_assist.NOT_SAVED, 0


def _gallery_photo(asset_id):
    """The gallery photo (ImageAsset) with this id, if it is there and has a file; else None."""
    if not asset_id:
        return None
    try:
        asset = ImageAsset.objects.filter(pk=asset_id, is_deleted=False).first()
    except (ValueError, ValidationError):
        return None
    return asset if asset is not None and asset.image_file else None


# Built-in examples on the classifier page (files in static/img/classifier_examples/). They are never kept.
CLASSIFIER_EXAMPLES = [
    {"file": "monarthrum_nudum.jpg", "title": "Monarthrum nudum", "credit": "SL Wood, Brigham Young University", "licence": "CC-BY-NC 4.0"},
    {"file": "phloeosinus_deleoni.jpg", "title": "Phloeosinus deleoni", "credit": "TH Atkinson, University of Texas at Austin", "licence": "CC-BY-NC 4.0"},
    {"file": "xyleborinus_saxesenii.jpg", "title": "Xyleborinus saxesenii", "credit": "Christina Boser, Centre for Biodiversity Genomics", "licence": "CC-BY-SA"},
]
# Gallery photos that are examples too (ImageAsset ids), shown while they are in the gallery. Never kept again either.
CLASSIFIER_GALLERY_EXAMPLES = [
    {"asset": "0050ca5a-e88d-4d09-8ff6-9644f2a10775", "title": "Several beetles"},
    {"asset": "02086a56-985b-4828-b1ff-9bd6c9713aa6", "title": "Multiple species"},
    {"asset": "0d863bbb-b11f-4c6d-a055-1ad693fa9686", "title": ""},
]


def _gallery_example_title(asset, explicit=""):
    """Short tooltip title for a gallery example: explicit label, else derived from its species annotations."""
    if explicit:
        return explicit
    names = []
    seen = set()
    count = 0
    for roi in asset.specimens.filter(is_deleted=False).select_related("taxon"):
        count += 1
        name = (roi.taxon.scientific_name if roi.taxon_id and roi.taxon else "") or (roi.depicts_name_verbatim or "")
        name = name.strip()
        if name and name not in seen:
            seen.add(name)
            names.append(name)
    if len(names) > 1:
        return "Multiple species"
    if len(names) == 1:
        return names[0]
    return "Several beetles" if count > 1 else "Gallery example"


def _classifier_gallery_example_ids():
    """Allowlisted ImageAsset UUIDs that may be classified via POST example_asset (read-only, never saved)."""
    return {uuid.UUID(ex["asset"]) for ex in CLASSIFIER_GALLERY_EXAMPLES}


def _asset_image_size(asset, image_bytes):
    """Upright pixel dimensions of the image sent to IBBI-AI, so previews at another scale map boxes cleanly."""
    from . import classify_assist

    w, h = classify_assist.upright_image_size(image_bytes)
    if w and h:
        return w, h
    if asset is not None and asset.image_width and asset.image_height:
        return asset.image_width, asset.image_height
    return None, None


def _gallery_example_title_from_rois(rois, explicit=""):
    """Short tooltip title for a gallery example from preloaded specimen rows."""
    if explicit:
        return explicit
    names = []
    seen = set()
    count = 0
    for roi in rois:
        count += 1
        name = (roi.taxon.scientific_name if roi.taxon_id and roi.taxon else "") or (roi.depicts_name_verbatim or "")
        name = name.strip()
        if name and name not in seen:
            seen.add(name)
            names.append(name)
    if len(names) > 1:
        return "Multiple species"
    if len(names) == 1:
        return names[0]
    return "Several beetles" if count > 1 else "Gallery example"


def _cached_classifier_gallery_examples():
    """
    Fetch and cache metadata for the allowlisted gallery examples in at most 2 batched queries,
    versioned by taxonomy_cache media/taxa versions and MEDIA_ROOT. Both display_src and preview_src
    are stored so each request picks the appropriate URL for the caller's original-access rights.
    """
    import hashlib

    media_ver, _, taxa_ver = taxonomy_cache.get_versions()
    media_tag = hashlib.md5(str(getattr(settings, "MEDIA_ROOT", "")).encode("utf-8"), usedforsecurity=False).hexdigest()[:8]
    cache_key = f"classifier:gallery_examples:v1:{media_ver}:{taxa_ver}:{media_tag}"
    cached = cache.get(cache_key)
    if cached is not None:
        return cached

    ordered_ids = []
    for ex in CLASSIFIER_GALLERY_EXAMPLES:
        try:
            ordered_ids.append(uuid.UUID(ex["asset"]))
        except (ValueError, TypeError, AttributeError):
            continue

    assets_by_id = {}
    if ordered_ids:
        for asset in ImageAsset.objects.filter(pk__in=ordered_ids, is_deleted=False):
            if asset.image_file:
                assets_by_id[str(asset.pk)] = asset

    untitled_ids = [
        asset.pk
        for ex in CLASSIFIER_GALLERY_EXAMPLES
        if not ex.get("title") and (asset := assets_by_id.get(ex["asset"])) is not None
    ]
    rois_by_asset = {}
    if untitled_ids:
        for roi in Beetles.objects.filter(image_asset_id__in=untitled_ids, is_deleted=False).select_related("taxon"):
            rois_by_asset.setdefault(roi.image_asset_id, []).append(roi)

    items = []
    for ex in CLASSIFIER_GALLERY_EXAMPLES:
        asset = assets_by_id.get(ex["asset"])
        if asset is None:
            continue
        preview_src = image_previews.preview_url(asset)
        display_src = asset.display_url
        thumb = asset.thumb_small.url if asset.thumb_small else preview_src
        items.append({
            **ex,
            "title": _gallery_example_title_from_rois(rois_by_asset.get(asset.pk, ()), ex.get("title", "")),
            "display_src": display_src,
            "preview_src": preview_src,
            "thumb": thumb,
            "credit": asset.photographer or asset.image_institution or "",
            "licence": "",
        })
    cache.set(cache_key, items, 3600)
    return items


def _classifier_examples(user=None):
    """The examples with lightweight button thumbnails and full display addresses: built-in files, then gallery photos."""
    from django.templatetags.static import static

    examples = [
        {
            **ex,
            "src": static(f"img/classifier_examples/{ex['file']}"),
            "thumb": static(f"img/classifier_examples/thumbs/{os.path.splitext(ex['file'])[0]}.webp"),
        }
        for ex in CLASSIFIER_EXAMPLES
    ]
    can_originals = image_previews.can_access_originals(user)
    for item in _cached_classifier_gallery_examples():
        src = item["display_src"] if can_originals else item["preview_src"]
        entry = {k: v for k, v in item.items() if k not in ("display_src", "preview_src")}
        entry["src"] = src
        entry["file"] = os.path.basename(src.split("?")[0]) or "example.jpg"
        examples.append(entry)
    return examples


# Open to everyone by default (switch ai_identify); a signed-in visitor is recorded with what the page keeps.
@area_required(AI_IDENTIFY)
def tool_classify(request):
    """
    The AI page (IBBI-AI). GET shows it, with a gallery photo ready when ?asset=<image id> names one (the specimen
    page's "Generate AI recommendation"). POST classifies the uploaded image, or with ``asset`` that gallery photo as
    stored here (never an upload, so a record only gets the AI's names for its own photo), or with ``example_asset``
    an allowlisted gallery example as stored here (full quality, never kept or saved). Answers in JSON, with what
    was kept in "saved".
    """
    from . import classify_assist

    # A POST names the gallery photo in its form: the page posts to its own address, which keeps ?asset= even after
    # the visitor has picked another image instead.
    if request.method == 'POST':
        raw_asset = (request.POST.get("asset") or "").strip()
        raw_example_asset = (request.POST.get("example_asset") or "").strip()
        asset = _gallery_photo(raw_asset) if raw_asset else None
        example_asset = None

        if raw_asset and asset is None:
            return JsonResponse({"status": "error", "message": "That photo is not in the gallery."}, status=404)

        if not raw_asset and raw_example_asset:
            try:
                wanted_example = uuid.UUID(raw_example_asset)
            except (ValueError, TypeError, AttributeError):
                return JsonResponse({"status": "error", "message": "That example photo is not available."}, status=400)
            if wanted_example not in _classifier_gallery_example_ids():
                return JsonResponse({"status": "error", "message": "That example photo is not available."}, status=400)
            example_asset = _gallery_photo(wanted_example)
            if example_asset is None:
                return JsonResponse({"status": "error", "message": "That example photo is not in the gallery."}, status=404)

        if asset is not None or example_asset is not None or request.FILES.get('image'):
            architecture = ibbi_models.resolve(request.POST.get('architecture')) or ibbi_models.DEFAULT
            # Every box down to the lowest threshold: the page's slider filters them without asking again
            threshold = classify_assist.LOWEST_THRESHOLD
            try:
                if asset is not None:
                    with asset.image_file.open('rb') as fh:
                        image_bytes = fh.read()
                    data = classify_assist.call_classifier(image_bytes, os.path.basename(asset.image_file.name),
                                                           'image/jpeg', architecture, threshold)
                    data["saved"], data["attached"] = _keep_ai_suggestions(request, asset, data)
                    if not (data.get("image_width") and data.get("image_height")):
                        w, h = _asset_image_size(asset, image_bytes)
                        if w and h:
                            data["image_width"], data["image_height"] = w, h
                elif example_asset is not None:
                    with example_asset.image_file.open('rb') as fh:
                        image_bytes = fh.read()
                    data = classify_assist.call_classifier(image_bytes, os.path.basename(example_asset.image_file.name),
                                                           'image/jpeg', architecture, threshold)
                    # Gallery examples are never kept or saved back onto gallery records.
                    data["saved"] = classify_assist.OPTED_OUT
                    if not (data.get("image_width") and data.get("image_height")):
                        w, h = _asset_image_size(example_asset, image_bytes)
                        if w and h:
                            data["image_width"], data["image_height"] = w, h
                else:
                    image_file = request.FILES['image']
                    image_bytes = image_file.read()
                    # An image that may be kept is made ready while IBBI-AI answers: keeping it adds little to the wait
                    ahead = _prepare_to_keep(request, image_bytes)
                    data = classify_assist.call_classifier(image_bytes, image_file.name, image_file.content_type,
                                                           architecture, threshold)
                    data["saved"] = _keep_classifier_image(request, image_bytes, image_file.name, data, ahead)
                    if not (data.get("image_width") and data.get("image_height")):
                        w, h = _asset_image_size(None, image_bytes)
                        if w and h:
                            data["image_width"], data["image_height"] = w, h
            except classify_assist.ClassifyTimeout:
                # The one hint worth giving: the model is starting up. A fixed text, so nothing of the error leaks.
                logger.warning("AI classification service timed out")
                # "waking" lets the page try again by itself.
                return JsonResponse({"status": "error", "message": classify_assist.TIMEOUT_MESSAGE, "waking": True},
                                    status=502)
            except classify_assist.ClassifyError as exc:
                logger.warning("AI classification service error: %s", exc, exc_info=True)
                return JsonResponse({
                    "status": "error",
                    "message": "Classification service is temporarily unavailable. Please try again later."
                }, status=502)
            except Exception:
                # Details go to the server log, not to the browser.
                logger.exception("AI classification request failed")
                return JsonResponse({
                    "status": "error",
                    "message": "Processing failed. Please try again later."
                }, status=500)
            data["keep_threshold"] = classify_assist.KEEP_THRESHOLD   # what was kept, whatever the slider says
            resolved_key = ibbi_models.resolve(data.get("model_used") or architecture)
            data["model_kind"] = (
                ibbi_models.MODELS[resolved_key]["kind"]
                if resolved_key
                else (
                    "pipeline"
                    if any(isinstance(d, dict) and isinstance(d.get("levels"), dict) for d in (data.get("detections") or []))
                    else "detector"
                )
            )
            # Only users allowed to flag images get roi_id for kept / existing ROIs on the AI page
            if example_asset is not None or not has_area(request.user, FLAG_IMAGES):
                for det in data.get("detections") or []:
                    det.pop("roi_id", None)
            else:
                flag_asset = asset
                if flag_asset is None and data.get("saved") in (classify_assist.SAVED, classify_assist.DUPLICATE):
                    import hashlib

                    digest = hashlib.sha256(image_bytes).hexdigest()
                    flag_asset = ImageAsset.objects.filter(image_sha256=digest, is_deleted=False).first()
                if flag_asset is not None:
                    classify_assist.link_existing_rois(flag_asset, data)
            from . import taxon_links
            taxon_links.add_links(data)   # each name that is in our species list leads to it; never fails the answer
            return JsonResponse(data)

    # GET request: Render the page
    asset = _gallery_photo(request.GET.get("asset")) if request.method != 'POST' else None
    gallery_photo = None
    if asset is not None:
        # its thumbnail and size too, so the page shows the small one at once, at its full size, until the photo is in (#607)
        gallery_photo = {"id": str(asset.id), "url": image_previews.best_url_for(asset, request.user),
                         "thumb": asset.thumb_small.url if asset.thumb_small else "",
                         "width": asset.image_width, "height": asset.image_height}
    from . import ibbi_species

    return render(request, 'beetles/tool_classify.html', {
        'examples': _classifier_examples(request.user),
        'ibbi_docs_url': ibbi_models.IBBI_DOCS_URL,
        'ibbi_benchmark_url': ibbi_models.IBBI_BENCHMARK_URL,
        'ibbi_models_url': ibbi_models.IBBI_MODELS_URL,
        'gallery_photo': gallery_photo,
        'keep_threshold': classify_assist.KEEP_THRESHOLD, 'lowest_threshold': classify_assist.LOWEST_THRESHOLD,
        # what each model can name ("See which" under the model picker)
        'model_taxa': ibbi_species.page_data(), 'model_summary': ibbi_species.summary(ibbi_models.DEFAULT),
    })


@area_required(AI_IDENTIFY, on_denied="json")
def tool_classify_warm(request):
    """The AI page asks for this as it opens: IBBI-AI starts waking up before the visitor's photo is sent."""
    from . import classify_assist

    if request.method != "POST":
        return HttpResponseNotAllowed(["POST"])
    started = classify_assist.warm_up(request.POST.get("architecture"))
    return JsonResponse({"status": "warming" if started else "already_warming"})

def _parse_uuid_param(raw, limit=50):
    """Parse a comma-separated list of UUID strings from a query parameter safely."""
    ids = []
    if not raw:
        return ids
    for token in str(raw).split(","):
        token = token.strip()
        if not token:
            continue
        try:
            ids.append(uuid.UUID(token))
        except (ValueError, TypeError):
            continue
        if len(ids) >= limit:
            break
    return ids


@area_required(MY_DATA, on_denied="json")
def stream_updates(request):
    """
    Standard AJAX endpoint for status polling.
    Replaced SSE to prevent Gunicorn synchronous worker starvation.
    """
    FINAL_STATES = {
        'imported', 'rejected', 'import_failed',
        'applied', 'apply_failed',
        'ready', 'failed', 'expired',
    }

    data = {}
    now = timezone.now()
    recent_cutoff = now - timedelta(minutes=5)

    tracked_downloads = _parse_uuid_param(request.GET.get("download_ids"))
    tracked_uploads = _parse_uuid_param(request.GET.get("upload_ids"))
    tracked_updates = _parse_uuid_param(request.GET.get("update_ids"))

    # --- A. DOWNLOAD JOBS ---
    dl_filter = ~Q(status__in=FINAL_STATES) | Q(finished_at__gte=recent_cutoff)
    if tracked_downloads:
        dl_filter |= Q(id__in=tracked_downloads)
    downloads = DownloadJob.objects.filter(requested_by=request.user).filter(dl_filter).order_by('-created_at')

    for job in downloads:
        data[f"download_{job.id}"] = {
            "status": job.status,
            "status_display": job.get_status_display(),
            "csv_url": job.csv_file.url if job.csv_file else None,
            "zip_url": job.zip_file.url if job.zip_file else None,
            "expires_at": dateformat.format(timezone.localtime(job.expires_at), "M d, H:i") if job.expires_at else None,
            "error_message": job.error_message,
        }

    # --- B. UPLOAD BATCHES ---
    up_filter = ~Q(status__in=FINAL_STATES) | Q(updated_at__gte=recent_cutoff)
    if tracked_uploads:
        up_filter |= Q(id__in=tracked_uploads)
    uploads = UploadBatch.objects.filter(uploaded_by=request.user).filter(up_filter).order_by('-created_at')

    for batch in uploads:
        data[f"upload_{batch.id}"] = {
            "status": batch.status,
            "status_display": batch.get_status_display(),
            "error_log_url": batch.error_report_file.url if batch.error_report_file else None,
            "error_message": batch.error_message,
        }

    # --- C. UPDATE BATCHES ---
    if has_area(request.user, UPDATE):
        upd_filter = ~Q(status__in=FINAL_STATES) | Q(updated_at__gte=recent_cutoff)
        if tracked_updates:
            upd_filter |= Q(id__in=tracked_updates)
        updates = UpdateBatch.objects.filter(uploaded_by=request.user).filter(upd_filter).order_by('-created_at')

        for batch in updates:
            data[f"update_{batch.id}"] = {
                "status": batch.status,
                "status_display": batch.get_status_display(),
                "report_url": batch.report_file.url if batch.report_file else None,
                "error_message": batch.error_message,
            }

    return JsonResponse(data)

TAXONOMY_BROWSER_CACHE_KEY = taxonomy_cache.LEGACY_TREE_KEY
TAXONOMY_OVERVIEW_CACHE_KEY = taxonomy_cache.LEGACY_OVERVIEW_KEY
TAXONOMY_BROWSER_CACHE_TTL = taxonomy_cache.CACHE_TTL


def clear_taxonomy_browser_cache():
    from .bulk_validate import bump_bulk_validate_cache
    taxonomy_cache.invalidate_taxonomy_browser(warm=True)
    bump_bulk_validate_cache()


def _build_taxonomy_browser_payload():
    """Serialize the nested taxonomy tree and species map JSON strings for taxonomy_browser."""
    from beetlesgallery.beetles_app.models import Beetles, Taxon
    from django.core.serializers.json import DjangoJSONEncoder
    from django.db.models import Count
    from collections import defaultdict

    # 1. Fetch only the columns needed for the tree and detail panel (avoids 7,800+ full model allocations)
    taxa_rows = Taxon.objects.values_list(
        "valid_species_id",
        "scientific_name",
        "scientific_name_authority",
        "authority",
        "authority_year",
        "subfamily",
        "tribe",
        "subtribe",
        "genus",
        "species",
        "subspecies",
        "original_genus",
    )

    # How many images depict each species (#618 tax-counts: species counts already showed on every node; this adds
    # image counts alongside them, summed up the tree the same way). One image can hold several specimens of the
    # same species, so distinct image assets are counted, not rows.
    image_counts = dict(
        Beetles.objects
        .filter(is_deleted=False)
        .exclude(depicts_valid_name_id__isnull=True)
        .exclude(depicts_valid_name_id="")
        .values("depicts_valid_name_id")
        .annotate(n=Count("image_asset_id", distinct=True))
        .values_list("depicts_valid_name_id", "n")
    )

    # 2. Build nested dictionary: Subfamily -> Tribe -> Genus -> list of Species
    tree_dict = defaultdict(lambda: defaultdict(lambda: defaultdict(list)))
    species_map = {}

    for (
        valid_species_id,
        scientific_name,
        scientific_name_authority,
        authority,
        authority_year,
        subfamily,
        tribe,
        subtribe,
        genus,
        species,
        subspecies,
        original_genus,
    ) in taxa_rows:
        subf = subfamily.strip() if subfamily else "Unknown Subfamily"
        tribe_clean = tribe.strip() if tribe else "Unknown Tribe"
        genus_clean = genus.strip() if genus else "Unknown Genus"

        # Build display name with subspecies if available
        species_name = species.strip() if species else "sp."
        subspecies_clean = subspecies.strip() if subspecies else None
        display_name = f"{species_name} {subspecies_clean}" if subspecies_clean else species_name

        # Add to tree
        tree_dict[subf][tribe_clean][genus_clean].append({
            "name": display_name,
            "level": "species",
            "species_id": valid_species_id,
            "scientific_name": scientific_name,
            "subspecies": subspecies_clean,
            "imageCount": image_counts.get(valid_species_id, 0),
        })

        auth_display = scientific_name_authority or (
            ", ".join(p for p in ((authority or "").strip(), (authority_year or "").strip()) if p) or None
        )
        # Pre-fetch for the UI detail pane & local search
        species_map[valid_species_id] = {
            "scientificName": scientific_name,
            "scientificNameAuthority": auth_display,
            "authority": authority,
            "authorityYear": authority_year,
            "subfamily": subfamily,
            "tribe": tribe,
            "subtribe": subtribe,
            "genus": genus,
            "species": species,
            "subspecies": subspecies,
            "originalGenus": original_genus,
        }

    # 3. Recursively convert nested dicts to arrays with speciesCount and imageCount
    next_level_map = {
        "subfamily": "tribe",
        "tribe": "genus",
        "genus": "species",
    }

    def dict_to_tree(d, current_level):
        next_level = next_level_map.get(current_level)
        result = []
        for key, value in sorted(d.items()):
            if current_level == "genus":
                sorted_species = sorted(value, key=lambda x: x["name"])
                result.append({
                    "name": key,
                    "level": "genus",
                    "speciesCount": len(sorted_species),
                    "imageCount": sum(s.get("imageCount", 0) for s in sorted_species),
                    "children": sorted_species,
                })
            else:
                children = dict_to_tree(value, next_level)
                total_count = sum(c.get("speciesCount", 1) for c in children)
                total_images = sum(c.get("imageCount", 0) for c in children)
                result.append({
                    "name": key,
                    "level": current_level,
                    "speciesCount": total_count,
                    "imageCount": total_images,
                    "children": children,
                })
        return result

    tree_data = dict_to_tree(tree_dict, "subfamily")
    return (
        json.dumps(tree_data, cls=DjangoJSONEncoder, ensure_ascii=False),
        json.dumps(species_map, cls=DjangoJSONEncoder, ensure_ascii=False),
    )


def _get_taxonomy_browser_payload():
    """Return cached (tree_json, species_map_json) strings, building on cache miss."""
    return taxonomy_cache.get_tree_payload()


def _get_taxonomy_overview():
    """Return cached subfamily overview cards list, building on cache miss."""
    return taxonomy_cache.get_overview()


def _render_taxonomy_browser(request, *, edit_mode=False):
    """
    Shared fast-shell renderer for the read-only Taxonomy browser (/taxonomy/) and Taxonomy Edit tab (/taxonomy/edit/).

    Renders the two-column page shell immediately without embedding the multi-megabyte tree/species JSON or
    running the subfamily thumbnail / flagged queries synchronously; the client hydrates overview cards and
    tree data in parallel from /taxonomy/overview/ and /taxonomy/tree-data/.
    """
    has_taxa, facts_loaded = taxonomy_cache.get_browser_shell_flags()
    return render(request, 'beetles/taxonomy_browser.html', {
        'has_taxa': has_taxa,
        'facts_loaded': facts_loaded,   # the empty panel says what will appear in it
        'edit_mode': edit_mode,
        'can_edit_facts': edit_mode and scoped_access.can_open_taxonomy_edit(request.user),
        'is_scoped_taxonomy_editor': edit_mode and scoped_access.is_scoped_only_taxonomy_editor(request.user),
        'assigned_taxon_branches': scoped_access.user_assigned_taxon_branches(request.user) if edit_mode else [],
        'tree_data_url': reverse('taxonomy_tree_data'),
        'overview_url': reverse('taxonomy_overview'),
    })


def _filter_tree_nodes(nodes, allowed_subjects):
    """Filter serialized taxonomy tree nodes to taxa in allowed_subjects (propagating species -> genus -> tribe -> subfamily)."""
    result = []
    for node in nodes:
        if node.get("level") == "species":
            if f"species:{node.get('species_id', '')}" in allowed_subjects:
                result.append(node)
        else:
            key = f"{node.get('level', '')}:{node.get('name', '')}"
            filtered_children = _filter_tree_nodes(node.get("children") or (), allowed_subjects)
            if key in allowed_subjects or filtered_children:
                filtered_species = sum(
                    1 if child.get("level") == "species" else child.get("speciesCount", 0)
                    for child in filtered_children
                )
                result.append({
                    **node,
                    "speciesCount": filtered_species if filtered_children else node.get("speciesCount", 0),
                    "children": filtered_children,
                })
    return result


@scoped_access.area_or_scoped_required((TAXONOMY_BROWSE, *TAXONOMY_EDIT_AREAS), scoped_access.has_any_taxon_assignment)
def taxonomy_overview(request):
    """Lightweight cached JSON endpoint for the Taxonomy Browser's subfamily overview cards."""
    if request.method != "GET":
        return HttpResponseNotAllowed(["GET"])

    subfamilies = _get_taxonomy_overview()
    can_edit_tax = any(has_area(request.user, a) for a in TAXONOMY_EDIT_AREAS) or scoped_access.has_any_taxon_assignment(request.user)
    include_edit = request.GET.get("edit") == "1" and can_edit_tax
    flagged_count = len(taxonomy_cache.get_flagged_subjects()) if include_edit else 0
    contentious_count = len(taxonomy_cache.get_contentious_subjects()) if include_edit else 0
    response = JsonResponse({
        "subfamilies": subfamilies,
        "facts_loaded": taxonomy_cache.has_facts_release(),
        "flagged_count": flagged_count,
        "contentious_count": contentious_count,
    })
    response["Cache-Control"] = "private, no-cache" if include_edit else "private, max-age=30"
    return response


@scoped_access.area_or_scoped_required((TAXONOMY_BROWSE, *TAXONOMY_EDIT_AREAS), scoped_access.has_any_taxon_assignment)
def taxonomy_tree_data(request):
    """Cached JSON endpoint returning the taxonomy tree and species metadata map."""
    if request.method != "GET":
        return HttpResponseNotAllowed(["GET"])

    tree_json, species_map_json = _get_taxonomy_browser_payload()
    can_edit_tax = any(has_area(request.user, a) for a in TAXONOMY_EDIT_AREAS) or scoped_access.has_any_taxon_assignment(request.user)
    include_edit = request.GET.get("edit") == "1" and can_edit_tax
    want_flagged = (request.GET.get("flagged") or "").strip().lower() in ("1", "true", "yes")
    want_contentious = (request.GET.get("contentious") or "").strip().lower() in ("1", "true", "yes")
    apply_filter = can_edit_tax and (want_flagged or want_contentious)
    flagged_list = taxonomy_cache.get_flagged_subjects() if (include_edit or (apply_filter and want_flagged)) else []
    contentious_list = (
        taxonomy_cache.get_contentious_subjects() if (include_edit or (apply_filter and want_contentious)) else []
    )
    if apply_filter:
        allowed = None
        if want_flagged:
            allowed = set(flagged_list)
        if want_contentious:
            cset = set(contentious_list)
            allowed = cset if allowed is None else (allowed & cset)
        filtered_tree = _filter_tree_nodes(json.loads(tree_json), allowed or set())
        tree_json = json.dumps(filtered_tree, ensure_ascii=False)
    flagged_json = json.dumps(flagged_list if include_edit else [], ensure_ascii=False)
    contentious_json = json.dumps(contentious_list if include_edit else [], ensure_ascii=False)
    # Splice the pre-serialized cached JSON fragments directly to avoid re-parsing/re-dumping megabytes per request.
    body = (
        f'{{"tree":{tree_json},"species_map":{species_map_json},'
        f'"flagged_subjects":{flagged_json},"contentious_subjects":{contentious_json}}}'
    )
    response = HttpResponse(body, content_type="application/json; charset=utf-8")
    response["Cache-Control"] = "private, no-cache" if (include_edit or apply_filter) else "private, max-age=60"
    return response


@area_required(TAXONOMY_BROWSE)
def taxonomy_browser(request):
    """
    Display the strictly read-only taxonomy browser page shell; tree & overview cards hydrate asynchronously.
    """
    return _render_taxonomy_browser(request, edit_mode=False)


@scoped_access.area_or_scoped_required(TAXONOMY_EDIT_AREAS, scoped_access.has_any_taxon_assignment)
def taxonomy_edit(request):
    """
    Display the dedicated Taxonomy Edit tab using the same browser template in persistent editing mode.
    """
    return _render_taxonomy_browser(request, edit_mode=True)


def described_names_for_species(request):
    """
    AJAX endpoint: return all described (synonym) names for a species from the 24h versioned cache.
    """
    if request.method != "GET":
        return HttpResponseNotAllowed(["GET"])

    species_id = (request.GET.get("species_id") or "").strip()
    if not species_id:
        return JsonResponse({"error": "species_id is required"}, status=400)

    names = taxonomy_cache.get_described_names(species_id)
    response = JsonResponse({"names": names})
    response["Cache-Control"] = "private, max-age=120"
    return response


def species_images(request):
    """
    AJAX endpoint: return ordered thumbnail and preview URLs for all images tagged to a species.
    GET /taxonomy/species-images/?species_id=<valid_species_id>
    Returns: { "images": [ { "beetle_id", "thumb_url", "full_url", "detail_url" }, ... ] }
    """
    if request.method != "GET":
        return HttpResponseNotAllowed(["GET"])

    species_id = (request.GET.get("species_id") or "").strip()
    if not species_id:
        return JsonResponse({"error": "species_id is required"}, status=400)

    images = taxonomy_cache.get_species_images(species_id)
    response = JsonResponse({"images": images})
    response["Cache-Control"] = "private, max-age=120"
    return response


def taxonomy_search(request):
    """
    AJAX endpoint: search by original genus or described scientific name via the precomputed search index.
    """
    if request.method != "GET":
        return HttpResponseNotAllowed(["GET"])

    field = (request.GET.get("field") or "").strip()
    query = (request.GET.get("query") or "").strip()

    if not field or not query:
        return JsonResponse({"error": "field and query are required"}, status=400)
    if field not in ("original_genus", "described_name"):
        return JsonResponse({"error": "invalid field"}, status=400)

    payload = taxonomy_cache.taxonomy_search_fast(field, query)
    response = JsonResponse(payload)
    response["Cache-Control"] = "private, max-age=120"
    return response


def _build_annotate_filter_context():
    from .utils import FILTERS_CONFIG
    from collections import defaultdict

    # Single-query aggregation over active records (matching _build_gallery_filter_context)
    base_qs = Beetles.objects.filter(is_deleted=False)
    # tool_annotate.html has its own dedicated #game-filter dropdown above filter_groups
    annotate_cfgs = [cfg for cfg in FILTERS_CONFIG if cfg["type"] != "custom_game_filter"]
    categories = list(dict.fromkeys(cfg["category"] for cfg in annotate_cfgs))

    aggregates = {}
    for cfg in annotate_cfgs:
        aggregates.update(_filter_options_aggregates(cfg))
    results = base_qs.order_by().aggregate(**aggregates) if aggregates else {}

    grouped_filters = defaultdict(list)
    for cfg in annotate_cfgs:
        param = cfg["param"]
        options = []
        if cfg["type"] in ("db", "ref"):
            for o in results.get(f"o_{param}") or []:
                val = o.strftime("%Y-%m-%d") if hasattr(o, "strftime") else str(o).strip()
                if val and val not in options:
                    options.append(val)
        elif cfg["type"] in ("bool", "custom_has_rois", "custom_all_rois_val", "custom_has_type_status", "custom_from_ai"):
            options = ["Yes", "No"]
        elif cfg["type"] == "custom_label_source":
            options = ["None"] + [label for _, label in Beetles.LabelSource.choices]

        if results.get(f"n_{param}"):
            options.insert(0, "None")

        if options:
            grouped_filters[cfg["category"]].append({
                "param": param,
                "label": cfg["label"],
                "options": options,
                "selected": [],  # Default to no filters selected initially
            })

    return [(cat, grouped_filters[cat]) for cat in categories if grouped_filters[cat]]


@scoped_access.area_or_scoped_required(BOXES, scoped_access.has_any_scoped_image_access)
def tool_annotate(request):
    """
    Data annotation tool page (global box curators and scoped image uploaders/assignees).
    """
    from django.core.cache import cache

    filters_cache_key = "annotate:default_filters:v3"
    filter_context = cache.get(filters_cache_key)
    if filter_context is None:
        filter_context = _build_annotate_filter_context()
        cache.set(filters_cache_key, filter_context, 60 * 30)

    is_scoped = scoped_access.is_scoped_only_annotator(request.user)
    return render(request, 'beetles/tool_annotate.html', {
        # someone who may only edit boxes sees names and details read-only (the API refuses changes to them)
        'can_edit_records': scoped_access.can_edit_image_records(request.user),
        'can_validate': has_area(request.user, VALIDATE),
        'can_ai_recommend': has_area(request.user, AI_RECOMMEND),
        'can_delete_image': has_area(request.user, ANNOTATE),
        'can_feature_photo': has_area(request.user, ANNOTATE),
        'is_scoped_annotator': is_scoped,
        'filter_groups': filter_context
    })


def _parse_bool_flag(raw):
    if isinstance(raw, bool):
        return raw
    if raw is None:
        return None
    text = str(raw).strip().lower()
    if text in ("true", "1", "yes", "on"):
        return True
    if text in ("false", "0", "no", "off"):
        return False
    return None


@area_required(ANNOTATE, on_denied="json")
def toggle_species_featured_photo(request):
    """
    Set or clear a manual representative Taxonomy Browser photo for a species.
    POST /tools/annotate/featured-species-photo/
    Accepts JSON or form POST: image_asset_id (or beetle_id), valid_species_id, featured (true/false).
    """
    if request.method != "POST":
        return HttpResponseNotAllowed(["POST"])

    if request.content_type and "application/json" in request.content_type.lower():
        try:
            data = json.loads((request.body or b"{}").decode("utf-8"))
        except (ValueError, UnicodeDecodeError):
            return JsonResponse({"ok": False, "error": "Invalid JSON payload."}, status=400)
        if not isinstance(data, dict):
            return JsonResponse({"ok": False, "error": "Expected a JSON object."}, status=400)
    else:
        data = request.POST

    image_asset_id = str(data.get("image_asset_id") or "").strip()
    beetle_id = str(data.get("beetle_id") or "").strip()
    valid_species_id = str(data.get("valid_species_id") or "").strip()
    featured = _parse_bool_flag(data.get("featured"))

    if not image_asset_id and not beetle_id:
        return JsonResponse({"ok": False, "error": "image_asset_id or beetle_id is required."}, status=400)
    if not valid_species_id:
        return JsonResponse(
            {"ok": False, "error": "Select and save a species before setting a taxonomy photo."},
            status=400,
        )
    if featured is None:
        return JsonResponse({"ok": False, "error": "featured must be true or false."}, status=400)

    req_beetle = None
    asset = None
    if beetle_id:
        try:
            parsed_beetle_id = uuid.UUID(beetle_id)
        except ValueError:
            return JsonResponse({"ok": False, "error": "Invalid beetle_id."}, status=400)
        req_beetle = (
            Beetles.objects.select_related("image_asset")
            .filter(id=parsed_beetle_id, is_deleted=False, image_asset__is_deleted=False)
            .first()
        )
        if req_beetle is None or req_beetle.image_asset is None:
            return JsonResponse({"ok": False, "error": "ROI or image not found."}, status=404)
        asset = req_beetle.image_asset
        if image_asset_id:
            try:
                parsed_asset_id = uuid.UUID(image_asset_id)
            except ValueError:
                return JsonResponse({"ok": False, "error": "Invalid image_asset_id."}, status=400)
            if asset.id != parsed_asset_id:
                return JsonResponse({"ok": False, "error": "ROI does not belong to this image."}, status=400)
    else:
        try:
            parsed_asset_id = uuid.UUID(image_asset_id)
        except ValueError:
            return JsonResponse({"ok": False, "error": "Invalid image_asset_id."}, status=400)
        asset = ImageAsset.objects.filter(id=parsed_asset_id, is_deleted=False).first()
        if asset is None:
            return JsonResponse({"ok": False, "error": "Image not found."}, status=404)

    lock = ImageLock.objects.filter(image_asset=asset).select_related("locked_by").first()
    if lock and lock.locked_by_id != request.user.id and not lock.is_expired():
        return JsonResponse(
            {"ok": False, "error": f"Being edited by {lock.locked_by.username}."},
            status=409,
        )

    if req_beetle is not None and (req_beetle.depicts_valid_name_id or "").strip() == valid_species_id:
        matching_beetle = req_beetle
    else:
        matching_beetle = (
            Beetles.objects.filter(
                image_asset=asset,
                is_deleted=False,
                depicts_valid_name_id=valid_species_id,
            )
            .order_by("-bbox_is_validated", "id")
            .first()
        )
    if matching_beetle is None:
        return JsonResponse(
            {
                "ok": False,
                "error": "This image does not have a saved ROI for that species. Save the species assignment first.",
            },
            status=400,
        )

    replaced_previous = False
    with transaction.atomic():
        existing = (
            SpeciesFeaturedImage.objects.select_for_update()
            .filter(valid_species_id=valid_species_id)
            .first()
        )
        if featured:
            if existing is not None and existing.image_asset_id != asset.id:
                replaced_previous = Beetles.objects.filter(
                    image_asset_id=existing.image_asset_id,
                    image_asset__is_deleted=False,
                    is_deleted=False,
                    depicts_valid_name_id=valid_species_id,
                ).exists()
            SpeciesFeaturedImage.objects.update_or_create(
                valid_species_id=valid_species_id,
                defaults={
                    "image_asset": asset,
                    "beetle": matching_beetle,
                    "chosen_by": request.user,
                },
            )
        else:
            if existing is not None and existing.image_asset_id == asset.id:
                existing.delete()

    taxonomy_cache.bump_media_version()

    other_featured_exists = False
    if not featured:
        other_holder = live_featured_asset_id_for_species(valid_species_id)
        other_featured_exists = other_holder is not None and other_holder != asset.id

    return JsonResponse({
        "ok": True,
        "featured": featured,
        "valid_species_id": valid_species_id,
        "replaced_previous": replaced_previous,
        "other_featured_exists": other_featured_exists,
        "image_asset_id": str(asset.id),
        "beetle_id": str(matching_beetle.id),
    })


WAITING_INTERACTION_PROPOSALS_CACHE_KEY = "interactions:waiting_proposals:v1"
WAITING_INTERACTION_PROPOSALS_CACHE_TTL = 120


def clear_waiting_interaction_proposals_cache():
    """Drop the cached count of waiting interaction proposals shown on the Pathogens page."""
    cache.delete(WAITING_INTERACTION_PROPOSALS_CACHE_KEY)


def _waiting_interaction_proposals_count():
    cached = cache.get(WAITING_INTERACTION_PROPOSALS_CACHE_KEY)
    if cached is not None:
        return int(cached)
    from .models import InteractionProposal

    count = InteractionProposal.objects.filter(status=InteractionProposal.Status.PROPOSED).count()
    cache.set(WAITING_INTERACTION_PROPOSALS_CACHE_KEY, count, WAITING_INTERACTION_PROPOSALS_CACHE_TTL)
    return count


@area_required(PATHOGENS_VIEW)
def interactions_preview(request):
    """
    Serves the Bark and Ambrosia Beetle Pathogen Dataset page. The published v1.0 dataset
    (DOI: 10.6084/m9.figshare.33869104) lives in the database, with everything added since (interaction_data.py).
    """
    from . import interaction_data

    summary = interaction_data.page_summary()
    context = {
        'page_title': 'Bark and Ambrosia Beetle Pathogen Dataset',
        'meta_description': 'A literature-derived resource compiling reported pathogens and parasites associated with bark and ambrosia beetles (Scolytinae).',
        'stats': summary['stats'],
        'groups': summary['groups'],
    }
    if has_area(request.user, INTERACTIONS):
        context['waiting_interaction_proposals'] = _waiting_interaction_proposals_count()
    return render(request, 'beetles/interactions_preview.html', context)





@area_required(PREDICTIONS)
def upload_predictions(request):
    """
    Upload classifier predictions (species suggestions for ROIs) from a CSV (the "Model predictions" permission).
    Everything is checked first; if any row is wrong nothing is saved and each problem is listed.
    """
    context = {"max_mb": getattr(settings, "MAX_UPLOAD_SIZE_PREDICTIONS", 50 * 1024 * 1024) // (1024 * 1024)}
    if request.user.is_superuser:
        from .knowledge_models import KeyLogicRule

        context["key_rules_active_count"] = KeyLogicRule.objects.filter(active=True).count()
    if request.method == "POST":
        csv_file = request.FILES.get("csv_file")
        limit = getattr(settings, "MAX_UPLOAD_SIZE_PREDICTIONS", 50 * 1024 * 1024)
        if not csv_file:
            context["error"] = "Please attach a .csv file."
        elif os.path.splitext(csv_file.name)[1].lower() != ".csv":
            context["error"] = "The predictions file must be a .csv."
        elif csv_file.size and csv_file.size > limit:
            context["error"] = f"The file is too large ({_format_size(csv_file.size)}); the limit is {_format_size(limit)}."
        else:
            if request.headers.get("x-requested-with") == "XMLHttpRequest":
                return _start_prediction_upload(request, csv_file)
            context["result"] = import_predictions(
                csv_file, user=request.user,
                default_model=request.POST.get("model_name", "").strip(),
                default_version=request.POST.get("model_version", "").strip(),
                dry_run=bool(request.POST.get("dry_run")),
            )
            context["filename"] = csv_file.name
        if context.get("error") and request.headers.get("x-requested-with") == "XMLHttpRequest":
            return JsonResponse({"success": False, "error": context["error"]}, status=400)
    return render(request, "beetles/upload_predictions.html", context)


def _start_prediction_upload(request, csv_file):
    """The Data Management dialog: save the file, check and save it in the background, and say where to follow it."""
    from .models import PredictionUpload
    from .tasks import import_predictions_task
    job = PredictionUpload(
        original_filename=csv_file.name[:255], uploaded_by=request.user,
        model_name=request.POST.get("model_name", "").strip()[:100],
        model_version=request.POST.get("model_version", "").strip()[:50],
        dry_run=bool(request.POST.get("dry_run")),
    )
    job.file.save(csv_file.name, csv_file, save=False)
    job.save()
    transaction.on_commit(lambda: import_predictions_task.delay(str(job.id)))
    return JsonResponse({"success": True, "status_url": reverse("upload_predictions_status", args=[job.id])})


@area_required(PREDICTIONS)
def upload_predictions_status(request, job_id):
    """How far a predictions upload is, and its result when done (the uploader's own, or any for a superuser)."""
    from .models import PredictionUpload
    jobs = PredictionUpload.objects.all() if request.user.is_superuser else PredictionUpload.objects.filter(uploaded_by=request.user)
    job = get_object_or_404(jobs, pk=job_id)
    return JsonResponse({
        "status": job.status, "phase": job.phase, "percent": job.percent, "filename": job.original_filename,
        "dry_run": job.dry_run, "done": job.status in ("done", "failed"), "result": job.result,
    })
