"""
Who may use what: the access switches (owner, 14 Dec 2026; docs/access.md).

Every page, tab and function that is checked here is a switch (SWITCHES, the one list). A switch has a default for
the whole site: "Visitors too", "Every account" or "Only people I tick". A superuser can change that default on
Account -> Access, and can give a switch to one person or take it away from them, whatever the default says, in the
person's window on the Account page. The code asks one question, has_area(user, key):

1. a superuser has everything, always (only the lab's samples can be for one of them alone at first: SAMPLES_FOR);
2. a switch given to the person, or taken away from them, decides (and where one needs another, NEEDED, taking that
   other one away takes both);
3. a switch they were given that includes this one gives it too (INCLUDED: editing names and records includes
   boxes; bulk validation includes validating one at a time);
4. otherwise the switch's default: "Visitors too" is yes for everybody, signed in or not; "Every account" is yes for
   a signed-in, active account; "Only people I tick" is no.

The defaults written here are the rules the site had before there were switches, so nothing changes until a
superuser changes a setting:

* Basic (every account, approved automatically once the email is confirmed): the image browser with every specimen's
  page, downloads, the taxonomy browser, the interactions page, IBBI-AI and the game (Beetle Detective). Everything
  there is to read or download (owner, 2026-11-18: signing up should be simple, nobody picks permissions). Of these,
  specimen pages ("details") and downloads ("download") are switches already, at "Every account".
* Everything that changes something is at "Only people I tick" (KEYS), given one by one (AreaGrant), to anyone, staff
  or not, so two curators can have different access. "Staff" is only a preset that ticks the usual curator areas
  (and lets someone into Django's own admin pages).
* Validation is separate from editing: VALIDATE for one record at a time, BULK_VALIDATE for many at once. New
  uploads always arrive unvalidated.
* So is updating facts: FACTS for one fact at a time, BULK_FACTS for many at once. Neither comes with the other.
* The lab's samples (docs/samples.md) are for selected people, also just to read: only a superuser gives those switches.

Someone signed in can ask for more with a short note; an approver picks from requestable(): the switches that are
at "Only people I tick" right now and are not site-level tools.
"""
import logging
from dataclasses import dataclass
from functools import wraps

from django.contrib.auth.views import redirect_to_login
from django.core.cache import cache
from django.http import Http404, JsonResponse
from django.shortcuts import render
from django.utils.cache import add_never_cache_headers

logger = logging.getLogger(__name__)

BROWSE_IMAGES, DETAILS, DOWNLOAD, FLAG_IMAGES = "browse_images", "details", "download", "flag_images"
BOXES, ANNOTATE, VALIDATE, AI_RECOMMEND = "boxes", "annotate", "validate", "ai_recommend"
UPLOAD, UPDATE, BULK_VALIDATE, PREDICTIONS, SPECIES = "upload", "update", "bulk_validate", "predictions", "species_tables"
COVERAGE = "coverage"
TAXONOMY_BROWSE, TAXONOMY_DOWNLOAD, FACTS_VOTE, FACTS_COMMENT = (
    "taxonomy_browse", "taxonomy_download", "facts_vote", "facts_comment",
)
AI_IDENTIFY, AI_KEEP_PHOTO = "ai_identify", "ai_keep_photo"
GAME_PLAY, GAME_FLAG, GAME_STATISTICS, GAME_UNLOCKS, GAME_EXPERTISE, GAME_HISTORY, GAME_ADMIN = (
    "game_play", "game_flag", "game_statistics", "game_unlocks", "game_expertise", "game_history", "game_admin",
)
MY_DATA, ACCESS_REQUESTS = "my_data", "access_requests"
SAMPLES_BROWSE, SAMPLES_PRIVATE, SAMPLES_DOWNLOAD, SAMPLES_EDIT, SAMPLES_NAMES, SAMPLES_BULK, SAMPLES_LOAD, SAMPLES_DOWNLOADS = (
    "samples_browse", "samples_private", "samples_download", "samples_edit", "samples_names", "samples_bulk", "samples_load", "samples_downloads",
)
PATHOGENS_VIEW, PATHOGENS_DOWNLOAD, PATHOGENS_PROPOSALS = (
    "pathogens_view", "pathogens_download", "pathogens_proposals",
)
INTERACTIONS, NOTICE, FACTS, BULK_FACTS, LOAD_DATA = "interactions", "site_notice", "facts", "bulk_facts", "load_data"
FACTS_HOSTS, FACTS_FUNGI, FACTS_ORGANISMS, FACTS_PLACES, FACTS_SIZE, FACTS_TRAITS, FACTS_DNA = (
    "facts_hosts", "facts_fungi", "facts_organisms", "facts_places", "facts_size", "facts_traits", "facts_dna",
)
FACT_SECTION_KEYS = (
    FACTS_HOSTS, FACTS_FUNGI, FACTS_ORGANISMS, FACTS_PLACES, FACTS_SIZE, FACTS_TRAITS, FACTS_DNA,
)
FACT_EDIT_AREAS = (FACTS, *FACT_SECTION_KEYS)
TAXONOMY_EDIT_AREAS = (*FACT_EDIT_AREAS, SPECIES)

# The default of a switch for the whole site: who has it without anybody giving it to them
VISITORS, ACCOUNTS, TICKED = "visitors", "accounts", "ticked"
LEVEL_LABELS = {VISITORS: "Visitors too", ACCOUNTS: "Every account", TICKED: "Only people I tick"}
# Which defaults a switch may take, by what it opens.
PUBLIC = (VISITORS, ACCOUNTS, TICKED)   # pages that work without an account
READING = (ACCOUNTS, TICKED)            # reading or downloading that needs an account
EDITING = (TICKED, ACCOUNTS)            # changing curated data: never visitors
SITE_TOOLS = (TICKED,)                  # site-level tools: only people a superuser ticks

# Where a switch is listed: its section, then its tab. The keys are the ones of site_sections.py (a test keeps the
# names the same as its tabs'). Pathogens is outside the sections, as "Site" would be.
SECTION_LABELS = {"images": "Images", "taxonomy": "Taxonomy", "samples": "Samples", "ai": "AI", "game": "Game",
                  "account": "Account", "pathogens": "Pathogens", "site": "Site"}
TAB_LABELS = {
    ("images", "browse"): "Image browser", ("images", "annotate"): "Annotate", ("images", "bulk_validate"): "Multi-validate",
    ("images", "coverage"): "Coverage",
    ("images", "data"): "Data", ("taxonomy", "browse"): "Taxonomy browser", ("taxonomy", "edit"): "Edit",
    ("taxonomy", "data"): "Data", ("samples", "browse"): "Browse", ("samples", "names"): "Names",
    ("samples", "data"): "Data",
    ("ai", "identify"): "Identify", ("ai", "predictions"): "Data",
    ("game", "play"): "Play", ("game", "statistics"): "Statistics", ("game", "unlocks"): "Unlocks",
    ("game", "history"): "History", ("game", "settings"): "Settings",
    ("account", "data"): "My data", ("account", "access_requests"): "Requests", ("account", "site_notice"): "Notice",
    ("pathogens", "records"): "Records",
}


@dataclass(frozen=True)
class Switch:
    key: str            # what the code asks for: has_area(user, key), @area_required(key), {{ areas.<key> }}
    label: str
    description: str    # what it lets a person do
    section: str        # where it is listed (SECTION_LABELS)
    tab: str            # and under which tab of that section (TAB_LABELS)
    default: str        # the code's default: who has it while no superuser has changed it
    levels: tuple       # the defaults it may take
    site_tool: bool = False   # only a superuser gives it, never an access request: site-level tools, the lab's samples

    @property
    def page(self):
        """The heading it is listed under: "Images: Annotate"."""
        return f"{SECTION_LABELS[self.section]}: {TAB_LABELS[self.section, self.tab]}"


# The one list of switches. To add one for a new page, tab or action: a line here, then check it in the view with
# @area_required(key) or has_area(user, key). Nothing else (AreaGrant.area is plain text: no migration).
SWITCHES = (
    Switch(BROWSE_IMAGES, "Browse images", "Explore the image gallery and filter specimen photos.",
           "images", "browse", VISITORS, PUBLIC),
    Switch(DETAILS, "Specimen pages", "Open each specimen's page with all its details.",
           "images", "browse", ACCOUNTS, READING),
    Switch(DOWNLOAD, "Downloads", "Download images and their metadata in batches.",
           "images", "browse", ACCOUNTS, READING),
    Switch(FLAG_IMAGES, "Flag a wrong label or box", "Flag a wrong box or species name on specimen pages and AI results.",
           "images", "browse", ACCOUNTS, READING),
    Switch(BOXES, "Edit bounding boxes", "Draw, move and remove boxes (not names or other details).",
           "images", "annotate", TICKED, EDITING),
    Switch(ANNOTATE, "Edit names and records", "Change species names and image and ROI details (includes editing boxes).",
           "images", "annotate", TICKED, EDITING),
    Switch(VALIDATE, "Validate", "Mark images and ROIs as validated, or take that back, one at a time.",
           "images", "annotate", TICKED, EDITING),
    Switch(AI_RECOMMEND, "AI recommendations", "Generate AI recommendations: boxes and suggested names.",
           "images", "annotate", TICKED, EDITING),
    Switch(BULK_VALIDATE, "Bulk validate", "Validate many records at once, from an update CSV or the validation list.",
           "images", "bulk_validate", TICKED, EDITING),
    Switch(COVERAGE, "Coverage", "See which groups, species and pests have a validated photo, and what to review next.",
           "images", "coverage", TICKED, READING),
    Switch(UPLOAD, "Upload new images", "Upload new images with their details (CSV and ZIP). They arrive unvalidated.",
           "images", "data", TICKED, EDITING),
    Switch(UPDATE, "Update metadata", "Change existing records from a CSV (not their validation).",
           "images", "data", TICKED, EDITING),
    Switch(TAXONOMY_BROWSE, "Taxonomy browser and taxon pages", "Browse the taxonomy tree and open species and group pages.",
           "taxonomy", "browse", ACCOUNTS, READING),
    Switch(TAXONOMY_DOWNLOAD, "Download taxon facts", "Download CSV files of facts for species and groups, and morphology alignment exports.",
           "taxonomy", "browse", ACCOUNTS, READING),
    Switch(FACTS_VOTE, "Vote on facts", "Agree with or question facts on open taxon groups.",
           "taxonomy", "browse", ACCOUNTS, READING),
    Switch(FACTS_COMMENT, "Comment on facts", "Add comments on facts in open taxon groups.",
           "taxonomy", "browse", ACCOUNTS, READING),
    Switch(FACTS, "Facts from publications", "Update facts, decide about the updates others suggest, open a genus for votes and comments, and hide comments.",
           "taxonomy", "edit", TICKED, EDITING),
    Switch(FACTS_HOSTS, "Edit host plants", "Add, correct, and remove host plant facts.",
           "taxonomy", "edit", TICKED, EDITING),
    Switch(FACTS_FUNGI, "Edit fungi", "Add, correct, and remove fungal associate facts.",
           "taxonomy", "edit", TICKED, EDITING),
    Switch(FACTS_ORGANISMS, "Edit pathogens, parasites and associates", "Add, correct, and remove pathogen, parasite, predator, and associated organism facts.",
           "taxonomy", "edit", TICKED, EDITING),
    Switch(FACTS_PLACES, "Edit distribution", "Add, correct, and remove distribution and geographic facts.",
           "taxonomy", "edit", TICKED, EDITING),
    Switch(FACTS_SIZE, "Edit size", "Add, correct, and remove body size measurement facts.",
           "taxonomy", "edit", TICKED, EDITING),
    Switch(FACTS_TRAITS, "Edit morphology", "Add, correct, and remove morphological character facts.",
           "taxonomy", "edit", TICKED, EDITING),
    Switch(FACTS_DNA, "Edit genetic resources", "Remove or add sources to genetic resource facts (GenBank/NCBI links).",
           "taxonomy", "edit", TICKED, EDITING),
    Switch(BULK_FACTS, "Bulk update facts", "Update many facts on species pages from a CSV, and upload morphology alignments. Changes apply without another editor's review.",
           "taxonomy", "data", TICKED, EDITING),
    Switch(SPECIES, "Species tables", "Upload and download the accepted species and the synonyms and old names.",
           "taxonomy", "data", TICKED, SITE_TOOLS, site_tool=True),
    Switch(LOAD_DATA, "Bulk upload facts", "Bulk upload and load facts from an edge-list CSV (.csv or .csv.gz) or a legacy release ZIP.",
           "taxonomy", "data", TICKED, SITE_TOOLS, site_tool=True),
    Switch(SAMPLES_BROWSE, "Browse samples", "Find and read the lab's samples that are public.",
           "samples", "browse", TICKED, SITE_TOOLS, site_tool=True),
    Switch(SAMPLES_PRIVATE, "See private samples", "Also see samples that are not public, the lab notes, and where all samples are kept (includes browsing samples).",
           "samples", "browse", TICKED, SITE_TOOLS, site_tool=True),
    Switch(SAMPLES_DOWNLOAD, "Download samples", "Download what a search in the samples finds as a table for Excel (includes seeing private samples).",
           "samples", "browse", TICKED, SITE_TOOLS, site_tool=True),
    Switch(SAMPLES_EDIT, "Edit samples", "Add, correct, move and remove samples, and the places where they are kept (includes seeing private samples).",
           "samples", "browse", TICKED, SITE_TOOLS, site_tool=True),
    Switch(SAMPLES_NAMES, "Decide names", "Say once which of our species a name of the lab is, for all samples with it. Shows the names of private samples too, and how many there are, but not those samples.",
           "samples", "names", TICKED, SITE_TOOLS, site_tool=True),
    Switch(SAMPLES_BULK, "Edit many samples", "Add or edit many samples at once: with a table, or with one new value for all that a search finds. All of it can be undone (includes editing and downloading samples).",
           "samples", "data", TICKED, SITE_TOOLS, site_tool=True),
    Switch(SAMPLES_LOAD, "Load samples", "Load a copy of the lab's database, after a check of what it updates, and take samples out (includes downloading and seeing private samples).",
           "samples", "data", TICKED, SITE_TOOLS, site_tool=True),
    Switch(SAMPLES_DOWNLOADS, "See downloads", "See who downloaded samples, when, and what they searched for. Not the samples themselves.",
           "samples", "data", TICKED, SITE_TOOLS, site_tool=True),
    Switch(AI_IDENTIFY, "Identify with IBBI-AI", "Upload or choose a photo to identify beetles with IBBI-AI.",
           "ai", "identify", VISITORS, PUBLIC),
    Switch(AI_KEEP_PHOTO, "Keep uploaded AI photos", "Save submitted AI photos (unvalidated) when the person allows it.",
           "ai", "identify", VISITORS, PUBLIC),
    Switch(PREDICTIONS, "Model predictions", "Upload AI model predictions for many images.",
           "ai", "predictions", TICKED, SITE_TOOLS, site_tool=True),
    Switch(GAME_PLAY, "Play the game", "Play Beetle Detective, Aspect, Morphology, and Fact Check.",
           "game", "play", ACCOUNTS, READING),
    Switch(GAME_FLAG, "Flag a game item", "Flag a beetle photo, box, or fact while playing.",
           "game", "play", ACCOUNTS, READING),
    Switch(GAME_STATISTICS, "Game statistics", "View game leaderboards and personal statistics.",
           "game", "statistics", ACCOUNTS, READING),
    Switch(GAME_EXPERTISE, "Game expertise", "View taxon expertise progress and badges.",
           "game", "statistics", ACCOUNTS, READING),
    Switch(GAME_UNLOCKS, "Game unlocks", "View game levels, badges, and mode unlocks.",
           "game", "unlocks", ACCOUNTS, READING),
    Switch(GAME_HISTORY, "Game history", "Review past game sessions and round details.",
           "game", "history", ACCOUNTS, READING),
    Switch(GAME_ADMIN, "Game settings and scoring", "Manage game settings, scoring, staff unlocks, and exports.",
           "game", "settings", TICKED, SITE_TOOLS, site_tool=True),
    Switch(MY_DATA, "My data", "View your upload batches, downloads, and account activity.",
           "account", "data", ACCOUNTS, READING),
    Switch(ACCESS_REQUESTS, "Approve access requests", "Review and approve or deny account and access requests.",
           "account", "access_requests", TICKED, SITE_TOOLS, site_tool=True),
    Switch(NOTICE, "Site notice", "Switch the notice at the top of every page on and off.",
           "account", "site_notice", TICKED, SITE_TOOLS, site_tool=True),
    Switch(PATHOGENS_VIEW, "View Pathogens page", "Open the ecological interactions preview page and read its tables.",
           "pathogens", "records", VISITORS, PUBLIC),
    Switch(PATHOGENS_DOWNLOAD, "Download pathogen records", "Download CSV and Excel exports of pathogen interactions.",
           "pathogens", "records", ACCOUNTS, READING),
    Switch(INTERACTIONS, "Pathogen records", "Review proposed records, and upload or update records.",
           "pathogens", "records", TICKED, EDITING),
    Switch(PATHOGENS_PROPOSALS, "Upload pathogen proposals", "Upload proposed pathogen interaction CSVs for review.",
           "pathogens", "records", TICKED, SITE_TOOLS, site_tool=True),
)
BY_KEY = {switch.key: switch for switch in SWITCHES}
ALL_KEYS = [switch.key for switch in SWITCHES]

# Views of the list, under the names the code has always used: (key, label, description).
# Part of every account by the code's default (nothing to give while that default stands)
BASIC_AREAS = [(s.key, s.label, s.description) for s in SWITCHES if s.default in (VISITORS, ACCOUNTS)]
BASIC_KEYS = {key for key, _, _ in BASIC_AREAS}
# Given one by one by the code's default: everything that changes something
AREAS = [(s.key, s.label, s.description) for s in SWITCHES if s.default == TICKED]
KEYS = [key for key, _, _ in AREAS]
LABELS = {s.key: s.label for s in SWITCHES}
# Every switch, grouped by section and tab: (heading, [(key, label, description), ...])
PAGES = []
for _switch in SWITCHES:
    if not PAGES or PAGES[-1][0] != _switch.page:
        PAGES.append((_switch.page, []))
    PAGES[-1][1].append((_switch.key, _switch.label, _switch.description))


def group_of(key):
    """For an access request: reading (Viewing), what you change (Editing) or site-level configuration (Admin)."""
    switch = BY_KEY[key]
    return "Admin" if switch.site_tool else "Viewing" if switch.levels in (READING, PUBLIC) else "Editing"


# The same areas, grouped (acc-groups, #618): what you change (Editing) and site-level configuration (Admin).
GROUP_ORDER = ["Viewing", "Editing", "Admin"]
GROUP_OF = {key: group_of(key) for key in KEYS}
# What an approver can give through an access request while the code's defaults stand: never the Admin areas (owner,
# 2026-11-18). A superuser can still give those to someone by hand on the Account page. requestable() is the list
# right now, which follows the defaults a superuser has changed.
REQUESTABLE = [s.key for s in SWITCHES if s.default == TICKED and not s.site_tool]
# Areas that come with another one: editing names and records includes boxes; bulk validation includes validating one at a time;
# Facts from publications includes all seven per-category fact editing switches; seeing private samples includes browsing, and
# downloading, editing and loading samples each include both. Loading includes downloading: it also takes all samples out. Editing
# many samples includes editing, and downloading: the table that people edit is a download.
# Deciding names comes with none of these, and none of these comes with it (owner, 25 Dec 2026). So does seeing who downloaded samples
# (owner, 30 Dec 2026).
INCLUDED = {
    BOXES: {ANNOTATE},
    VALIDATE: {BULK_VALIDATE},
    FACTS_HOSTS: {FACTS},
    FACTS_FUNGI: {FACTS},
    FACTS_ORGANISMS: {FACTS},
    FACTS_PLACES: {FACTS},
    FACTS_SIZE: {FACTS},
    FACTS_TRAITS: {FACTS},
    FACTS_DNA: {FACTS},
    SAMPLES_BROWSE: {SAMPLES_PRIVATE, SAMPLES_DOWNLOAD, SAMPLES_EDIT, SAMPLES_BULK, SAMPLES_LOAD},
    SAMPLES_PRIVATE: {SAMPLES_DOWNLOAD, SAMPLES_EDIT, SAMPLES_BULK, SAMPLES_LOAD},
    SAMPLES_DOWNLOAD: {SAMPLES_BULK, SAMPLES_LOAD},
    SAMPLES_EDIT: {SAMPLES_BULK},
}
# The switches for the lab's samples are layers: {a switch: those that it does nothing without}. When one of them was taken away
# from somebody, this one is gone too, even if it was given. (Elsewhere the two are apart: annotating works without boxes.)
NEEDED = {SAMPLES_PRIVATE: [SAMPLES_BROWSE], SAMPLES_DOWNLOAD: [SAMPLES_PRIVATE], SAMPLES_EDIT: [SAMPLES_PRIVATE],
          SAMPLES_BULK: [SAMPLES_EDIT, SAMPLES_DOWNLOAD], SAMPLES_LOAD: [SAMPLES_DOWNLOAD]}
# The "Staff" preset on the account page (what a curator usually needs); every box can still be changed one by one.
# Before areas were granted one by one, a curator ("staff") had these.
CURATOR_AREAS = [BOXES, ANNOTATE, VALIDATE, AI_RECOMMEND, UPLOAD, UPDATE, INTERACTIONS]

# The lab's samples can be for one superuser alone, until somebody opens them to all of them on Account -> Permissions (owner,
# 30 Dec 2026: "only me at first"). This is a row among the changed defaults: the id of that superuser, or NOBODY. Without
# the row all superusers have them. People who were given the switches have them in any case.
SAMPLES_FOR, NOBODY = "samples_superusers", "0"
SAMPLES_AREAS = frozenset(switch.key for switch in SWITCHES if switch.section == "samples")

# The defaults a superuser changed (models.AccessDefault) are asked for on every request, so they are kept in the
# cache. The cache is cleared when one changes (models.py); the short life covers a clearing that did not get through.
DEFAULTS_CACHE_KEY = "access:defaults:v1"
DEFAULTS_CACHE_SECONDS = 60
PERSON_CACHE_PREFIX = "access:person:v1:"
PERSON_CACHE_SECONDS = 300


def stored_defaults():
    """
    {switch key: level} for the defaults a superuser changed: from the cache, or from the table when the cache has
    nothing (or cannot be reached). When the table cannot be read either, {}: the code's defaults, and a line in the log.
    """
    try:
        stored = cache.get(DEFAULTS_CACHE_KEY)
    except Exception:
        logger.exception("Could not read the access defaults from the cache")
        stored = None
    if stored is None:
        try:
            from .models import AccessDefault
            stored = dict(AccessDefault.objects.values_list("key", "level"))
        except Exception:
            logger.exception("Could not read the access defaults from the database: using the code's defaults")
            return {}
        try:
            cache.set(DEFAULTS_CACHE_KEY, stored, DEFAULTS_CACHE_SECONDS)
        except Exception:
            logger.exception("Could not keep the access defaults in the cache")
    return stored


def clear_defaults_cache():
    try:
        cache.delete(DEFAULTS_CACHE_KEY)
    except Exception:
        pass


def person_cache_key(user_id):
    return f"{PERSON_CACHE_PREFIX}{user_id}"


def clear_person_cache(user_or_ids):
    """Invalidate cached per-user AreaGrant switches (both in-memory attributes and Django cache)."""
    if user_or_ids is None:
        return
    if isinstance(user_or_ids, (int, str)) or hasattr(user_or_ids, "pk"):
        items = (user_or_ids,)
    else:
        items = user_or_ids
    keys = []
    seen = set()
    for item in items:
        if hasattr(item, "pk"):
            wrapped = getattr(item, "_wrapped", None)
            for target in (wrapped, item):
                if target is not None and hasattr(target, "__dict__"):
                    target.__dict__.pop("_granted_areas", None)
                    target.__dict__.pop("_removed_areas", None)
            uid = item.pk
        else:
            uid = item
        if uid is not None and uid not in seen:
            seen.add(uid)
            keys.append(person_cache_key(uid))
    if not keys:
        return
    try:
        if len(keys) == 1:
            cache.delete(keys[0])
        else:
            cache.delete_many(keys)
    except Exception:
        pass


def current_levels(user=None):
    """
    {switch key: level} right now: the default a superuser set where the switch may take it, else the code's.
    Remembered on the user object, so one request asks the cache once however many switches it checks.
    """
    levels = getattr(user, "_switch_levels", None) if user is not None else None
    if levels is None:
        stored = stored_defaults()
        levels = {s.key: stored[s.key] if stored.get(s.key) in s.levels else s.default for s in SWITCHES}
        if user is not None:
            try:
                user._switch_levels = levels
            except AttributeError:
                pass
    return levels


def _signed_in(user):
    return bool(getattr(user, "is_authenticated", False) and getattr(user, "is_active", False))


def person_switches(user):
    """(given, taken away): the switches set for this one account, read once per request and cached per user."""
    if not getattr(user, "is_authenticated", False):
        return set(), set()
    given, taken = getattr(user, "_granted_areas", None), getattr(user, "_removed_areas", None)
    if given is not None and taken is not None:
        return given, taken
    uid = getattr(user, "pk", None)
    cached = None
    if uid is not None:
        try:
            cached = cache.get(person_cache_key(uid))
        except Exception:
            cached = None
    if isinstance(cached, (tuple, list)) and len(cached) == 2:
        given = set(cached[0])
        taken = set(cached[1])
    else:
        from .models import AreaGrant
        rows = list(AreaGrant.objects.filter(user=user).values_list("area", "allowed"))
        given = {area for area, allowed in rows if allowed}
        taken = {area for area, allowed in rows if not allowed}
        if uid is not None:
            try:
                cache.set(person_cache_key(uid), (tuple(sorted(given)), tuple(sorted(taken))), PERSON_CACHE_SECONDS)
            except Exception:
                pass
    try:
        user._granted_areas = given
        user._removed_areas = taken
    except AttributeError:
        pass
    return given, taken


def granted_areas(user):
    """The areas explicitly given to this user (not counting their role, or what every account has)."""
    return person_switches(user)[0]


def superuser_has(user, area):
    """
    A superuser has everything, but for the lab's samples while they are for another superuser alone, or for nobody yet.
    Remembered on the user object, like the levels.
    """
    if area not in SAMPLES_AREAS:
        return True
    if not hasattr(user, "_samples_for"):
        user._samples_for = stored_defaults().get(SAMPLES_FOR)
    return user._samples_for in (None, str(user.pk))


def has_area(user, area):
    """
    May this person (or visitor) use this switch? The rule at the top of this file: superusers have everything; a
    switch given to or taken from the person decides (never without those it needs, NEEDED); then a given switch that
    includes it (INCLUDED); then the switch's default for the whole site. An account that is switched off counts as a visitor.
    """
    signed_in = _signed_in(user)
    if signed_in:
        if user.is_superuser:
            return superuser_has(user, area)
        given, taken = person_switches(user)
        if not all(has_area(user, needed) for needed in NEEDED.get(area, ())):
            return False
        if area in given:
            return True
        if area in taken:
            return False
        if INCLUDED.get(area, set()) & given:
            return True
    level = current_levels(user).get(area, TICKED)   # a key that is not in the list: only people it was given to
    return level == VISITORS or (level == ACCOUNTS and signed_in)


def no_cache_with_samples(request, response):
    """A page that can hold samples of the lab: then no cache on the way may keep it (Cloudflare is in front of the site)."""
    if has_area(request.user, SAMPLES_BROWSE):
        add_never_cache_headers(response)
    return response


def area_required(area, page="accounts/needs_access.html", on_denied="page"):
    """
    For a page or endpoint that needs an area (or any one of a tuple of areas): people not signed in go to the login
    page; signed-in people without the area get:
      - on_denied="page"  (default): a short 403 page saying what it needs and where to ask for it
      - on_denied="json": a 403 JSON response (for AJAX/API endpoints)
      - on_denied="login": redirect to the login page (legacy superuser-only pages)
      - on_denied="404": Http404 (hidden game admin pages)
    """
    keys = area if isinstance(area, (tuple, list)) else (area,)

    def decorator(view):
        @wraps(view)
        def wrapped(request, *args, **kwargs):
            if any(has_area(request.user, key) for key in keys):
                return view(request, *args, **kwargs)
            if not getattr(request.user, "is_authenticated", False):
                return redirect_to_login(request.get_full_path(), "login")
            if on_denied == "login":
                return redirect_to_login(request.get_full_path(), "login")
            if on_denied == "404":
                raise Http404("Not found")
            if on_denied == "json":
                return JsonResponse({"error": "You do not have access to this action."}, status=403)
            label = " or ".join(LABELS.get(key, key) for key in keys)
            can_request = any(key in BY_KEY and not BY_KEY[key].site_tool for key in keys)
            return render(request, page, {"area": label, "can_request": can_request}, status=403)
        wrapped._access_switch = keys
        return wrapped
    return decorator


def area_switch(area):
    """Mark a view that enforces its switch(es) inside its own body (for the URL guard test)."""
    keys = area if isinstance(area, (tuple, list)) else (area,)

    def decorator(view):
        view._access_switch = keys
        return view
    return decorator


def areas_for_templates(request):
    """{'areas': {'annotate': bool, ...}} for templates, e.g. {% if areas.annotate %}."""
    user = getattr(request, "user", None)
    return {"areas": {key: has_area(user, key) for key in ALL_KEYS}}


def requestable(user=None):
    """What an access request can give right now: the switches at "Only people I tick" that are not site-level tools."""
    levels = current_levels(user)
    return [s.key for s in SWITCHES if levels[s.key] == TICKED and not s.site_tool]


def page_groups(granted=()):
    """
    For forms and lists: every switch, grouped by section and tab in the list's order.
    [{"page": "Images: Annotate", "areas": [{"key", "label", "description", "checked", "level", "level_label",
    "levels", "everyone", "site_tool"}]}]; "everyone" says whether an account has it right now without being given it.
    """
    granted, levels = set(granted), current_levels()
    groups = []
    for switch in SWITCHES:
        if not groups or groups[-1]["page"] != switch.page:
            groups.append({"page": switch.page, "section": switch.section, "tab": switch.tab, "areas": []})
        level = levels[switch.key]
        groups[-1]["areas"].append({
            "key": switch.key, "label": switch.label, "description": switch.description,
            "checked": switch.key in granted, "level": level, "level_label": LEVEL_LABELS[level],
            "levels": [(one, LEVEL_LABELS[one]) for one in switch.levels], "everyone": level != TICKED,
            "site_tool": switch.site_tool,
        })
    return groups


def grouped_areas(wanted=()):
    """What a request can give right now (requestable), grouped by GROUP_ORDER, each tagged with whether it was asked for.

    Requested areas are listed first within their group (acc-groups, acc-asked, #618), so a reviewer sees what was
    asked for without hunting through every box.
    """
    wanted, open_now = set(wanted), set(requestable())
    by_group = {g: [] for g in GROUP_ORDER}
    for switch in SWITCHES:
        if switch.key in open_now:
            by_group[group_of(switch.key)].append({"key": switch.key, "label": switch.label,
                                                   "description": switch.description, "wanted": switch.key in wanted})
    for areas_in_group in by_group.values():
        areas_in_group.sort(key=lambda a: not a["wanted"])
    return [{"group": g, "areas": by_group[g]} for g in GROUP_ORDER if by_group[g]]
