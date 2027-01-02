"""
The site's sections and the pages (tabs) inside each one: the one list the side menus, the phone's title bar, the
tab strip at the top of a section's pages and the home page's buttons all read (site sections, 14 Dec 2026).

Adding a page to a section is one Tab(...) entry below. Each tab carries one access rule, as data (`access`), and
every check goes through one function, may_open(). A tab is shown only to people its page lets in: its rule repeats
the view's own decorator (area_required, login_required, superuser_required), so hiding a tab never stands in for
the view refusing. With one tab left for someone, no strip is drawn.

Which section and tab a page belongs to comes from its address: the longest matching prefix wins, so
/my-uploads/facts/ is Taxonomy even though /my-uploads/ is Account. A page can override a tab's address and say
which tab is current through its context (TAB_URLS_KEY, TAB_CURRENT_KEY): see section_tabs.
"""
from dataclasses import dataclass

from django.urls import reverse

from .areas import (
    ACCESS_REQUESTS, AI_IDENTIFY, BOXES, BROWSE_IMAGES, BULK_FACTS, BULK_VALIDATE, COVERAGE, GAME_ADMIN,
    GAME_HISTORY, GAME_PLAY, GAME_STATISTICS, GAME_UNLOCKS, LOAD_DATA, MY_DATA, NOTICE,
    PREDICTIONS, SAMPLES_BROWSE, SAMPLES_BULK, SAMPLES_DOWNLOADS, SAMPLES_LOAD, SAMPLES_NAMES, SAMPLES_PRIVATE, SPECIES, TAXONOMY_BROWSE, TAXONOMY_EDIT_AREAS, UPDATE, UPLOAD,
    has_area,
)

# A page's context may hold these two keys: {tab key: address} to point a tab somewhere else on this page (e.g. the
# same taxon with ?edit=1), and the key of the tab to mark current (instead of the one the address picks).
TAB_URLS_KEY = "section_tab_urls"
TAB_CURRENT_KEY = "section_tab_current"

# The access rules a tab or a menu entry can carry: one of these words, an area key from areas.py, or a tuple of
# area keys (any one of them will do).
EVERYONE, ACCOUNT, SUPERUSER = "everyone", "account", "superuser"


def may_open(user, rule):
    """
    The one access check for the menus, the tab strip and the home buttons. `rule` is a tab's or a section's
    `access` (or the tab or section itself): "everyone", "account" (signed in), "superuser", an area key (has_area,
    as @area_required), or a tuple of area keys of which any one is enough.
    """
    if isinstance(rule, Tab):
        if rule.url_name == "tool_annotate":
            from . import scoped_access
            return has_area(user, BOXES) or scoped_access.has_any_scoped_image_access(user, cached=True)
        if rule.url_name == "taxonomy_edit":
            from . import scoped_access
            return any(has_area(user, key) for key in TAXONOMY_EDIT_AREAS) or scoped_access.has_any_taxon_assignment(user, cached=True)
    rule = getattr(rule, "access", rule)
    if rule == EVERYONE:
        return True
    if rule in (ACCOUNT, SUPERUSER):
        signed_in = bool(getattr(user, "is_authenticated", False) and getattr(user, "is_active", False))
        return signed_in and (rule == ACCOUNT or bool(user.is_superuser))
    # An access switch: has_area answers for visitors too (a switch can be open to them)
    keys = rule if isinstance(rule, tuple) else (rule,)
    return any(has_area(user, key) for key in keys)


@dataclass(frozen=True)
class Tab:
    key: str
    label: str
    url_name: str
    prefixes: tuple
    access: object = EVERYONE   # who may open the page: the view decorator's rule, checked by may_open


@dataclass(frozen=True)
class Section:
    key: str
    label: str            # the game's comes from game_name at run time
    icon: str
    blurb: str            # the home page's one line; empty for sections without a home button
    tabs: tuple = ()
    in_menu: bool = True  # Images, Taxonomy, Samples, AI and the game; Account sits in the menus' footer instead
    access: object = EVERYONE   # who sees the section in the menus and on the home page (may_open)
    sidebar_submenu: bool = True  # False for Play and Account & settings: clicking goes straight to the section home

    @property
    def url_name(self):
        """The section's front page: its first tab."""
        return self.tabs[0].url_name


SECTIONS = (
    Section("images", "Images", "fi-rr-picture", "Explore the images and specimen data.", (
        Tab("browse", "Image browser", "beetles_image_browser", ("/beetles/",), BROWSE_IMAGES),   # specimen pages too
        Tab("annotate", "Annotate", "tool_annotate", ("/tools/annotate/",), BOXES),
        Tab("bulk_validate", "Multi-validate", "bulk_validate", ("/tools/bulk-validate/",), BULK_VALIDATE),
        Tab("coverage", "Coverage", "images_coverage", ("/beetles/coverage/",), COVERAGE),
        Tab("data", "Data", "images_data", ("/beetles/data/", "/upload/", "/updates/"), (UPLOAD, UPDATE)),
    )),
    # In the menu for everyone, as before: signed out, the Taxonomy page asks to sign in
    Section("taxonomy", "Taxonomy", "fi-rr-chart-tree", "Read about every beetle, from subfamily to species.", (
        # The taxonomy browser is where a taxon is read: the tree, and its images and facts beside it. A taxon's own
        # page points this tab at the browser opened at that taxon (knowledge_views.tabs_of).
        Tab("browse", "Taxonomy browser", "taxonomy_browser", ("/taxonomy/",), TAXONOMY_BROWSE),
        # The editors' side: the dedicated Taxonomy Edit workspace (and legacy /taxonomy/edits/ queue).
        Tab("edit", "Edit", "taxonomy_edit", ("/taxonomy/edit/", "/taxonomy/edits/"), TAXONOMY_EDIT_AREAS),
        Tab("data", "Data", "taxonomy_data", ("/taxonomy/data/", "/my-uploads/facts/", "/taxonomy/load/"),
            (BULK_FACTS, SPECIES, LOAD_DATA)),
    )),
    # The lab's samples (docs/samples.md): selected people only, so nobody else sees the section in a menu either
    Section("samples", "Samples", "fi-rr-test-tube", "Look up the lab's vials and their beetles.", (
        Tab("browse", "Browse", "samples", ("/samples/",), SAMPLES_BROWSE),
        Tab("storage", "Storage", "samples_storage", ("/samples/storage/",), SAMPLES_PRIVATE),
        Tab("names", "Names", "samples_names", ("/samples/names/",), SAMPLES_NAMES),
        Tab("compare", "Compare", "samples_compare", ("/samples/compare/",), SAMPLES_BROWSE),
        Tab("data", "Data", "samples_data", ("/samples/data/",), (SAMPLES_BULK, SAMPLES_LOAD, SAMPLES_DOWNLOADS)),
    ), access=(SAMPLES_BROWSE, SAMPLES_NAMES, SAMPLES_DOWNLOADS)),
    Section("ai", "AI identification", "fi-rr-sparkles", "Identify a beetle from a photo with IBBI-AI.", (
        Tab("identify", "Identify", "tool_classify", ("/tools/classify/",), AI_IDENTIFY),
        Tab("key", "Key", "ai_key", ("/tools/key/",), SUPERUSER),
        Tab("predictions", "Data", "upload_predictions", ("/tools/predictions/",), PREDICTIONS),
    )),
    # Play (Beetle Detective): sidebar says "Play"; tabs at the top switch between Play, Statistics (including
    # Leaderboard and collapsible Expertise), Unlocks, History, and (for game admins) Settings.
    Section("game", "Play", "fi-rr-gamepad", "Test your eye and help label beetle images.", (
        Tab("play", "Play", "game_home", ("/game/",), GAME_PLAY),
        Tab("statistics", "Statistics", "game_leaderboard",
            ("/game/leaderboard/", "/game/report/", "/game/me/", "/game/expertise/"), GAME_STATISTICS),
        Tab("unlocks", "Unlocks", "game_unlocks", ("/game/unlocks/",), GAME_UNLOCKS),
        Tab("history", "History", "game_history", ("/game/history/", "/game/rounds/"), GAME_HISTORY),
        Tab("settings", "Settings", "game_settings", ("/game/settings/", "/game/scoring/"), GAME_ADMIN),
    ), sidebar_submenu=False),
    # Signed out, the menus show Sign in here instead (the login and sign-up pages live under /accounts/ too)
    Section("account", "Account & settings", "fi-rr-user", "", (
        Tab("account", "Profile", "my_account", ("/accounts/",), ACCOUNT),
        Tab("data", "My data", "data_management", ("/my-uploads/",), MY_DATA),
        Tab("access_requests", "Requests", "access_requests", ("/tools/access-requests/",), ACCESS_REQUESTS),
        # Who may use what (areas.py). Superusers only, and not a switch: nobody can give themselves more
        Tab("access", "Permissions", "access_switches", ("/tools/access/",), SUPERUSER),
        Tab("site_notice", "Notice", "site_notice", ("/tools/site-notice/",), NOTICE),
    ), in_menu=False, access=ACCOUNT, sidebar_submenu=False),
)

BY_KEY = {section.key: section for section in SECTIONS}

# Pages below Home: "/" itself would match every address, so it is an exact match and these are prefixes
HOME_PREFIXES = ("/team/", "/privacy/")
# Pages in no section: no menu entry is marked on them, but the phone's title bar still names them
UNLISTED_TITLES = (("/interactions/", "Pathogens"),)


def find(path):
    """(section, tab) for an address by the longest matching prefix, or (None, None) when no section owns it."""
    best, best_len = (None, None), 0
    for section in SECTIONS:
        for tab in section.tabs:
            for prefix in tab.prefixes:
                if path.startswith(prefix) and len(prefix) > best_len:
                    best, best_len = (section, tab), len(prefix)
    return best


def is_home(path):
    return path == "/" or path.startswith(HOME_PREFIXES)


def label(section, game_name=None):
    """A section's name for the sidebar, mobile top bar, and home buttons."""
    return section.label


def visible_tabs(section, user):
    """The tabs of a section this person may open, in the list's order."""
    return [tab for tab in section.tabs if may_open(user, tab)]


def section_tab(section, user):
    """The landing tab for a section: this person's first permitted tab, falling back to the section's first tab."""
    tabs = visible_tabs(section, user)
    return tabs[0] if tabs else section.tabs[0]


def section_url(section, user):
    """The address for a section link: routes to this person's first permitted tab when tabs[0] is restricted."""
    return reverse(section_tab(section, user).url_name)


def menu_sections(user):
    """
    The sections for the side menus and the home buttons, in order, that this person may see.
    Signed-in people with 0 permitted tabs in a section do not see that section; signed-out visitors still see
    EVERYONE sections so clicking one prompts sign-in.
    """
    signed_in = bool(getattr(user, "is_authenticated", False))
    return [
        section for section in SECTIONS
        if section.in_menu and may_open(user, section) and (not signed_in or visible_tabs(section, user))
    ]


def _default_current_tab(path, here):
    """Return the active tab key for ``path``, or None on another player's /game/players/ pages."""
    if path.startswith("/game/players/"):
        return None
    return here.key if here else None


def section_menu_tabs(section, user, path="", context=None, *, tabs=None):
    """
    The direct sub-tab links for `section` in the sidebar hover flyout and mobile drawer: a list of
    {"key", "label", "url", "current", "testid", "badge"} when the section enables a sidebar submenu
    and at least two tabs are permitted for `user`, or [] otherwise (matching section_tabs).
    """
    if section is None or not section.sidebar_submenu:
        return []
    tabs = visible_tabs(section, user) if tabs is None else tabs
    if len(tabs) < 2:
        return []
    cur_section, cur_tab = find(path) if path else (None, None)
    ctx = context or {}
    if cur_section is section:
        current_key = ctx[TAB_CURRENT_KEY] if TAB_CURRENT_KEY in ctx else _default_current_tab(path, cur_tab)
    else:
        current_key = None
    pending_requests = ctx.get("pending_access_requests") if section.key == "account" else None
    return [{
        "key": tab.key,
        "label": tab.label,
        "url": reverse(tab.url_name),
        "current": tab.key == current_key,
        "testid": f"sidenav-tab-{section.key}-{tab.key}",
        "badge": pending_requests if tab.key == "access_requests" and pending_requests else None,
    } for tab in tabs]


def section_tabs(path, user, context=None):
    """
    The tab strip for the page at `path`: a list of {"key", "label", "url", "current", "testid", "badge"} for the tabs
    this person may use, or [] when the page is in no section or only one tab is left (no strip then). `context` (a
    page's template context) may point a tab elsewhere (TAB_URLS_KEY) and pick the current tab (TAB_CURRENT_KEY).
    """
    section, here = find(path)
    if section is None:
        return []
    tabs = visible_tabs(section, user)
    if len(tabs) < 2:
        return []
    context = context or {}
    urls = context.get(TAB_URLS_KEY) or {}
    current = context[TAB_CURRENT_KEY] if TAB_CURRENT_KEY in context else _default_current_tab(path, here)
    pending_requests = context.get("pending_access_requests") if section.key == "account" else None
    return [{
        "key": tab.key,
        "label": tab.label,
        "url": urls.get(tab.key) or reverse(tab.url_name),
        "current": tab.key == current,
        "testid": f"tab-{section.key}-{tab.key}",
        "badge": pending_requests if tab.key == "access_requests" and pending_requests else None,
    } for tab in tabs]
