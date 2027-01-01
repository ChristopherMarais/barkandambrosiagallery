# Site Theme & Design Rules

Authoritative UI/UX theme specification for Bark & Ambrosia Beetle Gallery.
Every new page, component, modal, form, and pull request must follow these rules so the site stays minimalist, intuitive, and visually consistent across desktop and mobile.

---

## 1. Visual Philosophy & Palette

- **Minimalist light theme only** (no dark mode): crisp white pages (`#ffffff`), subtle neutral surfaces (`gray-50`, `gray-100`), light grey borders (`gray-200`, `gray-300`), and dark grey ink (`gray-700`–`gray-900`).
- **Never use pure black UI buttons or black checkboxes/ticks.**
  - Checkboxes, radio buttons, and range sliders always use dark grey (`accent-color: var(--color-gray-600)`, enforced globally in `beetlesgallery/static/css/input.css`).
- **Use color only when it carries meaning:**
  - **Green** — done, validated, confirmed, consensus support.
  - **Red** — error, invalid input, danger, destructive action.
  - **Amber** — waiting, flagged for review, caution, active edit mode.
  - **Rating scale (worst → best):** grey → red → orange → yellow → green (`game_scale.py`, `.scale-*`).
  - **Blue** — IBBI-AI predictions/overlays; **Purple** — player consensus (never use blue or purple for ratings, except top badges).
  - **Classifier bounding boxes:** taxonomic-distance color hues modulated by prediction confidence vibrancy; unrecognized/unassigned ROIs use the beetle-detail black-and-white double-stroke style (square corners on classifier and multi-validate; rounded corners on the beetle detail page only).

---

## 2. Typography, Hierarchy & Copy

- **Keep copy short, plain, and uncluttered.** Avoid multi-paragraph intros, repetitive helper sentences, or verbose explanations unless strictly required.
- **No em-dashes in UI copy:** Do not use em-dashes (`—` / `&mdash;`) or spaced dashes in prose, descriptions, tooltips, labels, or modals; use natural commas, colons, parentheses, or separate sentences instead.
- One `<h1 class="page-title">` per page; optional single-sentence `.page-intro`.
- Use `.section-heading` + normal vertical spacing for page sections. Do not draw unnecessary borders around static sections or sponsor/funder logos.
- Use `.card` (`rounded-xl border border-gray-200 bg-white shadow-xs`) for actionable forms, interactive items, or repeating list tiles.
- **Number grouping:** format all integers ≥ 4 digits with thin-space thousands separators (`12 345`) via `|digit_groups` in templates and `digitGroups()` / `digitGroupsText()` in JS (`static/js/digit_groups.js`).
- **Taxonomy formatting:** always italicize `genus`, `species`, `subspecies`, and `original genus` wherever taxonomic names appear.

---

## 3. Navigation, Sliding Tabs & Back-Button Policy

- **Section navigation (`beetles_app/site_sections.py`):** every main section (`Images`, `Taxonomy`, `Samples`, `AI identification`, `Play`, `Account`) uses the shared sliding segmented tab strip (`beetles/includes/page_tabs.html`, `.tab-segmented-group`, `static/js/page_tabs.js`).
  - **Desktop:** fixed top tab bar in the same position across every section.
  - **Mobile:** compact inline segmented tabs inside the 56px top bar next to the menu toggle (hiding the redundant section title when 2+ tabs exist).
  - **Sliding selection:** `page_tabs.js` animates the white pill smoothly across clicks on every `.tab-segmented-group`.
- **No back buttons by default (strict rule):**
  - Do **NOT** include `beetles/includes/back_link.html`, `&larr;`, `←`, or `"Back to ..."` links on:
    - Authentication pages (`Sign in`, `Sign up`, `Forgot your password`, `Check your email`, `Email confirmed`, `Choose a new password`, `Ask for more access`).
    - Top-level tabbed pages or Data hubs / modals.
    - Public informational pages (`Our team and partners`, `Privacy`).
    - Game top-level screens or finishing recaps.
  - Instead, let users navigate with the sidebar, section tabs, auth segmented switcher (`accounts/includes/auth_tabs.html`), or clear action buttons (`Sign in`, `Account`).
  - Back links are allowed **only** on deep drill-down child pages with no direct tab (e.g., an individual round review under Game → History, a moderator viewing another player's report, or the mobile-only full-screen species sheet closing back to the taxonomy tree).

---

## 4. Buttons, Forms & Interactive Controls

Always pick button classes from `beetlesgallery/static/css/input.css` by **role** (never ad-hoc grey/black utility classes):

| Class | Look | Role |
|---|---|---|
| `.btn-main` | Light grey fill, bold dark text | The single primary purpose of a page (at most 1 per page: e.g. `Search`, `Classify`, `Play`, `Sign up`). |
| `.btn-primary` | Dark grey (`gray-500`/`gray-600`), white text | Committing a form, dialog, or workflow action (`Sign in`, `Save`, `Upload`, `Publish`, `Apply filters`). |
| `.btn-secondary` | White with `gray-300` outline | Quieter secondary action (`Cancel`, `Close`, `Download`, `Preview`). |
| Plain text link | Underlined or muted grey text | Navigation only. |

- **Form inputs:** `rounded-lg border border-gray-300 bg-white px-4 py-2.5 text-gray-900`; selects use `.select-chevron`; file inputs use `beetles/includes/drop_zone.html`.
- **Focus rings:** rely on the global `:focus-visible` rule in `input.css` (2px `gray-600`, 2px offset). Never add `outline-none`, `outline-hidden`, or custom `focus:ring-*` overrides.
- **Touch targets:** add `.hit-area` (44×44px minimum coarse-pointer hit area) on every small link or icon button.
- **Page info / "How it works" buttons:** complex pages (Taxonomy browser, Edit taxonomy, Image browser, Annotate, Multi-validate, Coverage, AI identification, Play home) place a single uniform borderless icon-only `.btn-info-icon hit-area` button (`fi-rr-info`, `title` and `aria-label`, no visible text label or outer box at rest, subtle circular hover tint) beside `<h1 class="page-title">` that opens a standardized modal panel instead of navigating away or printing multi-sentence helper paragraphs on the page.
- **Filter panels:** selecting checkboxes or dropdown options inside a filter panel should stage the filter and apply when the user clicks **Apply** (never auto-reloading mid-selection).
- **Info buttons in Samples:** every page of it has one, made with `{% info "How … works" %}` (`{% load lab_info %}`).

---

## 5. Loading States & Feedback

- **One unified spinner everywhere:** `.loading-spinner` (the original Image Browser grey border-ring spinner in `input.css`), with modifiers `.loading-spinner-xs`, `.loading-spinner-sm`, `.loading-spinner-md`, and the dimmed-page `#nav-loading-indicator` overlay.
- **Copy:** standard loading states simply say **`Loading`** (only the game may show game-specific phrases alongside the same spinner).
- **Progress bars:** neutral progress bars use `.progress-bar` + `.progress-bar-fill` (`gray-700` on `gray-200`).
- **Browser tab loading indicator:** `page_tabs.js` smoothly spins the beetle favicon while loading (respecting `prefers-reduced-motion`).

---

## 6. Data Hubs & Modals

- Every section's **Data** tab (`Images → Data`, `Taxonomy → Data`, `Samples → Data`, `AI identification → Data`) uses the same white divided list-row menu (`divide-y divide-gray-200 rounded-lg border border-gray-200 bg-white overflow-hidden`) where **each row opens a pop-up modal** instead of navigating away to a separate subpage.
- **Standardized modal chrome:**
  - Outer wrapper: `hidden fixed inset-0 z-50 overflow-y-auto` with `role="dialog" aria-modal="true"`.
  - Backdrop: `fixed inset-0 bg-gray-900/50 backdrop-blur-xs`.
  - Panel: `rounded-xl bg-white shadow-xl` with `bg-gray-50 border-b border-gray-200` header (including top-right `fi-rr-cross` `.hit-area` close button) and `bg-gray-50 border-t border-gray-200` footer (`.btn-secondary` Close/Cancel + `.btn-primary` submit).
  - Always support `Escape` key dismissal.
- Collapsible CSV/schema guides inside upload modals use `<details>` titled **"What do the columns mean?"**.

---

## 7. Authentication & Account Flow

- All logged-out auth pages (`Sign in`, `Sign up`, `Forgot your password`, `Check your email`, `Email confirmed`, `Choose a new password`) share:
  - Centered single-column container: `mx-auto max-w-lg py-6`.
  - Single white card surface: `rounded-xl border border-gray-200 bg-white shadow-xs p-5 sm:p-6` (no grey outer card with nested white boxes).
  - Shared sliding `Sign in` / `Sign up` segmented switcher (`accounts/includes/auth_tabs.html`) on entry pages so visitors move freely between Sign in and Sign up with **zero back buttons**.
  - Uniform red alert banner for errors (`rounded-lg border border-red-200 bg-red-50 px-4 py-3 text-sm text-red-800`).
  - Password visibility toggles (`fi-rr-eye` / `fi-rr-eye-crossed`, `.hit-area`) on password inputs.
- CSRF failures redirect cleanly with a friendly message rather than showing a raw Django 403 page (`views.csrf_failure`).
- **One email per user:** email addresses are case-insensitively unique across Sign up, Create user, Edit user, and Django admin.

---

## 8. Cross-Page Consistency & Guardrails

- **Same concept = same presentation:** if the same entity appears in two places (AI suggestions, bounding boxes, status pills, card metadata, upload modals), render it with the exact same shared partial/component and styling.
- **Canonical icon set (Flaticon `uicons-regular-rounded`):** always use `<i class="fi fi-rr-*" aria-hidden="true"></i>` for UI icons — never hand-code inline Heroicon/Feather `<svg>` UI icons (inline SVGs are reserved for brand social logos, maps/diagrams, and photo overlay masks). The icons come from our own server: a small font with only the icons in use (Flaticon 2.2.0, and Lucide for the few it lacks: the table in the script), so after using a new one run `scripts/make_icons.py` (how: at the top of the script). Use one consistent icon per concept across the entire site:
  - Flag: `fi-rr-flag` · Lock / Unlock: `fi-rr-lock` / `fi-rr-unlock` · Info / Help: `fi-rr-info`
  - Copy / Copied check: `fi-rr-copy` / `fi-rr-check` · Close modal: `fi-rr-cross`
  - Edit: `fi-rr-edit` · Search: `fi-rr-search` · Upload / Download: `fi-rr-upload` / `fi-rr-download`
  - Dropdown / accordion chevron: `fi-rr-angle-small-down` (and `fi-rr-angle-small-right`) · Prev / Next pager: `fi-rr-angle-left` / `fi-rr-angle-right`
  - External link: `fi-rr-arrow-up-right-from-square` · Photo / no-preview placeholder: `fi-rr-picture`
- **Read-only vs. Edit separation:** the normal `Taxonomy browser` (`/taxonomy/`) is strictly read-only (never add inline edit buttons there); all fact & species editing happens under the dedicated **Edit** tab (`/taxonomy/edit/`) with clear visual edit-mode styling and locks.
- **Automated guards:** run `test_auth_and_theme_rules`, `test_audit_components_finish`, `test_theme_csrf_sessions`, and `test_tailwind4` after template or CSS changes.

