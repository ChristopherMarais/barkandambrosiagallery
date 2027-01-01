from functools import lru_cache
import os
import re
import zoneinfo

from django.middleware.gzip import GZipMiddleware
from django.utils import timezone

# Set in the browser by static/js/timezone_cookie.js
TIMEZONE_COOKIE = "django_timezone"

_TZ_NAME_RE = re.compile(r"^[A-Za-z0-9_+-]+(?:/[A-Za-z0-9_+-]+)*$")
_DISALLOWED_ZONES = frozenset({"Factory"})

# Fallback for environments without tzdata.zi on zoneinfo.TZPATH (e.g. minimal
# Windows installs). When tzdata.zi is present (all Linux/Pixi/Docker builds),
# its complete official IANA Link table supersedes this subset.
_FALLBACK_LEGACY_ALIASES = {
    "America/Buenos_Aires": "America/Argentina/Buenos_Aires",
    "America/Catamarca": "America/Argentina/Catamarca",
    "America/Coral_Harbour": "America/Panama",
    "America/Cordoba": "America/Argentina/Cordoba",
    "America/Fort_Wayne": "America/Indiana/Indianapolis",
    "America/Godthab": "America/Nuuk",
    "America/Indianapolis": "America/Indiana/Indianapolis",
    "America/Jujuy": "America/Argentina/Jujuy",
    "America/Knox_IN": "America/Indiana/Knox",
    "America/Louisville": "America/Kentucky/Louisville",
    "America/Mendoza": "America/Argentina/Mendoza",
    "America/Montreal": "America/Toronto",
    "America/Nipigon": "America/Toronto",
    "America/Pangnirtung": "America/Iqaluit",
    "America/Porto_Acre": "America/Rio_Branco",
    "America/Rainy_River": "America/Winnipeg",
    "America/Rosario": "America/Argentina/Cordoba",
    "America/Santa_Isabel": "America/Tijuana",
    "America/Shiprock": "America/Denver",
    "America/Thunder_Bay": "America/Toronto",
    "America/Virgin": "America/Puerto_Rico",
    "America/Yellowknife": "America/Edmonton",
    "Asia/Ashkhabad": "Asia/Ashgabat",
    "Asia/Calcutta": "Asia/Kolkata",
    "Asia/Chongqing": "Asia/Shanghai",
    "Asia/Chungking": "Asia/Shanghai",
    "Asia/Dacca": "Asia/Dhaka",
    "Asia/Harbin": "Asia/Shanghai",
    "Asia/Kashgar": "Asia/Urumqi",
    "Asia/Katmandu": "Asia/Kathmandu",
    "Asia/Macao": "Asia/Macau",
    "Asia/Rangoon": "Asia/Yangon",
    "Asia/Saigon": "Asia/Ho_Chi_Minh",
    "Asia/Thimbu": "Asia/Thimphu",
    "Asia/Ujung_Pandang": "Asia/Makassar",
    "Asia/Ulan_Bator": "Asia/Ulaanbaatar",
    "Atlantic/Faeroe": "Atlantic/Faroe",
    "Atlantic/Jan_Mayen": "Europe/Berlin",
    "Australia/Canberra": "Australia/Sydney",
    "Europe/Kiev": "Europe/Kyiv",
    "Europe/Uzhgorod": "Europe/Kyiv",
    "Europe/Zaporozhye": "Europe/Kyiv",
    "Pacific/Enderbury": "Pacific/Kanton",
    "Pacific/Johnston": "Pacific/Honolulu",
    "Pacific/Ponape": "Pacific/Pohnpei",
    "Pacific/Truk": "Pacific/Chuuk",
    "US/Alaska": "America/Anchorage",
    "US/Arizona": "America/Phoenix",
    "US/Central": "America/Chicago",
    "US/Eastern": "America/New_York",
    "US/Hawaii": "Pacific/Honolulu",
    "US/Mountain": "America/Denver",
    "US/Pacific": "America/Los_Angeles",
}


@lru_cache(maxsize=1)
def _load_iana_canonical_maps():
    """
    Parse the installed IANA tzdata.zi file into (canonical_zones, alias_map).

    Browsers (notably Chromium/Brave on Android via ICU/CLDR) frequently emit
    legacy IANA Link names such as "America/Buenos_Aires", "Asia/Calcutta",
    "Asia/Saigon", or "Europe/Kiev". Python's tzdata accepts those legacy links,
    but Debian-based postgres:15 images ship tzdata without tzdata-legacy, so
    passing a legacy link into AT TIME ZONE (via TruncDate/TruncMonth) raises
    DataError. Canonicalizing Link -> Zone before activation keeps the viewer's
    exact local timezone while guaranteeing PostgreSQL recognizes the zone name.
    """
    candidates = [os.path.join(base, "tzdata.zi") for base in zoneinfo.TZPATH]
    candidates.append("/usr/share/zoneinfo/tzdata.zi")
    zi_path = next((p for p in candidates if os.path.isfile(p)), None)
    if not zi_path:
        return frozenset(), dict(_FALLBACK_LEGACY_ALIASES)

    canonical_zones = {"UTC"}
    raw_links = {}
    with open(zi_path, encoding="utf-8", errors="ignore") as fh:
        for line in fh:
            if line.startswith("Z "):
                parts = line.split()
                if len(parts) >= 2 and parts[1] not in _DISALLOWED_ZONES:
                    canonical_zones.add(parts[1])
            elif line.startswith("L "):
                parts = line.split()
                if len(parts) >= 3:
                    target, alias = parts[1], parts[2]
                    if alias != "UTC":
                        raw_links[alias] = target

    # Resolve any multi-hop links safely (bounded to avoid cycles).
    alias_map = {}
    for alias, target in raw_links.items():
        seen = {alias}
        cur = target
        while cur in raw_links and cur not in seen and len(seen) < 6:
            seen.add(cur)
            cur = raw_links[cur]
        if cur in canonical_zones:
            alias_map[alias] = cur

    return frozenset(canonical_zones), alias_map


@lru_cache(maxsize=512)
def resolve_timezone(tzname):
    """
    Resolve a browser timezone cookie string to a canonical ZoneInfo, or None.
    """
    if not isinstance(tzname, str):
        return None
    cleaned = tzname.strip()
    if not cleaned or len(cleaned) > 64 or not _TZ_NAME_RE.match(cleaned):
        return None
    if cleaned in _DISALLOWED_ZONES:
        return None

    canonical_zones, alias_map = _load_iana_canonical_maps()
    canonical = alias_map.get(cleaned, cleaned)
    if canonical in _DISALLOWED_ZONES:
        return None
    if canonical_zones and canonical not in canonical_zones:
        return None

    try:
        return zoneinfo.ZoneInfo(canonical)
    except (zoneinfo.ZoneInfoNotFoundError, ValueError, KeyError):
        return None


class UserTimezoneMiddleware:
    """
    Render datetimes in the viewer's own timezone.

    Reads the IANA timezone name (e.g. "America/New_York") from the cookie set
    by timezone_cookie.js, canonicalizes any legacy IANA link (e.g.
    "America/Buenos_Aires" -> "America/Argentina/Buenos_Aires") so PostgreSQL
    AT TIME ZONE queries always recognize it, and activates it for this request.
    Falls back to settings.TIME_ZONE (UTC) when the cookie is missing or invalid.
    """

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        tz = resolve_timezone(request.COOKIES.get(TIMEZONE_COOKIE))
        if tz is not None:
            timezone.activate(tz)
        else:
            timezone.deactivate()
        return self.get_response(request)


class CompressPagesMiddleware(GZipMiddleware):
    """
    Send pages and JSON compressed to Cloudflare, which is a long way from the server.

    The start of an answer leaves in small batches, one per trip there and back (0.13 s to Florida), so a page of 50 KB
    took two trips more than a compressed one. Photos and Excel files are compressed already, and a file that is sent in
    pieces keeps its size and starts at once: they pass as they are.
    """

    def process_response(self, request, response):
        kind = response.get("Content-Type", "").partition(";")[0]
        if response.streaming or not (kind.startswith("text/") or kind == "application/json"):
            return response
        return super().process_response(request, response)
