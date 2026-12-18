from django.conf import settings
from django.core.cache import cache
from django.utils import timezone
from beetlesgallery.beetles_app.models import Taxon

SPECIES_REF_LATEST_CACHE_KEY = "species_ref:latest_updated_at:v1"
SPECIES_REF_CACHE_TTL = 600
_NO_TAXON = "__none__"


def get_latest_taxon_updated_at():
    """Return the latest Taxon.updated_at timestamp, cached in Redis to avoid a DB query on every HTML request."""
    try:
        cached = cache.get(SPECIES_REF_LATEST_CACHE_KEY)
    except Exception:
        cached = None
    if cached is not None:
        return None if cached == _NO_TAXON else cached
    latest = Taxon.objects.order_by("-updated_at").values_list("updated_at", flat=True).first()
    try:
        cache.set(SPECIES_REF_LATEST_CACHE_KEY, latest if latest is not None else _NO_TAXON, SPECIES_REF_CACHE_TTL)
    except Exception:
        pass
    return latest


def clear_species_ref_cache():
    try:
        cache.delete(SPECIES_REF_LATEST_CACHE_KEY)
    except Exception:
        pass


def species_ref_status(request):
    """
    Expose the taxonomy reference status dict site-wide natively from Postgres (cached in Redis):
    {
      "version": "<version string>",
      "label": "<label with last sync in the viewer's timezone>",
      "updating": <bool>
    }
    """
    try:
        latest_updated_at = get_latest_taxon_updated_at()
        if latest_updated_at:
            t_label = f"Database Managed (Last Sync: {timezone.localtime(latest_updated_at).strftime('%Y-%m-%d %H:%M %Z')})"
        else:
            t_label = "Database Managed (v2.0)"
    except Exception:
        # Fallback during initial migrations or database unavailability
        t_label = "Database Managed"

    status_dict = {'label': t_label, 'version': 'v2.0', 'updating': False}

    return {
        "species_ref_status": status_dict,
        "described_names_ref_status": status_dict,
        "app_version": settings.APP_VERSION,
        "debug": settings.DEBUG,
    }


def game_player(request):
    """
    The game's name for every page. The signed-in user's game level and score are shown only on My account,
    so views.my_account loads PlayerScore instead of querying it on every authenticated page load.
    """
    return {"game_name": getattr(settings, "GAME_DISPLAY_NAME", "Beetle Detective")}


def scoped_access_flags(request):
    """Non-global UI flags for scoped image/taxonomy editors (never alters areas.*)."""
    from beetlesgallery.beetles_app import scoped_access

    user = getattr(request, "user", None)
    return {
        "scoped_can_annotate": scoped_access.can_open_annotate(user, cached=True),
        "scoped_can_edit_taxonomy": scoped_access.can_open_taxonomy_edit(user, cached=True),
    }
