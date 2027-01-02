# Notes for Claude

## Agentic workflow checklist
Standing rules from the owner for every Claude task in this project.

### Every task, every step
Follow all ten steps on every agentic task, however small. A small task may get one line per step,
but never skip a step silently.

0. Prompt check: if the prompt lacks something important (goal, done-when, files, limits, how to check),
   say so in at most 3 lines with a better wording, then carry on. Say nothing if the prompt is clear.
1. Explore first: read this file, the README, decision logs, the code you will touch and its git log.
2. Plan before coding: state the plan (files, steps, tests, risks); one line for a small fix.
   For a complex task (several files, new behaviour, unclear scope) wait for the owner's OK first.
3. Check your own work: run the tests and linters for what changed, read the logs, screenshot UI changes
   at desktop and phone widths, fix and re-run until clean. Report what ran and the result.
4. Keep project memory: add lasting facts (commands, gotchas, rules) to this file,
   one short line each, in the same change.
5. Get context: cite files as path:line; ask for missing files, screenshots, docs or reasons
   instead of guessing.
6. Use the tools: git, gh, the project's package manager and test runner, MCP connectors, APIs
   and a headless browser, rather than working from memory.
7. Automate repeats: if steps repeat (in this task or across tasks), propose a script,
   slash command or CI job.
8. Permissions: never widen them yourself; ask before anything risky, public or hard to undo.
9. Parallelise safely: independent parts go to subagents or separate git worktrees,
   never two agents in one checkout. Say so if nothing could run in parallel.
10. Improve instructions: when a mistake repeats, add a dated one-line rule under "Lessons learned"
    below. If the rule should hold in every project, tell the owner so they can add it to this
    checklist everywhere.

End every task with a checklist report: one line per step, done or not needed and why.

## Deployments and the server: the owner only
- Never deploy this site. Do not run or dispatch the "Deploy App" workflow (`.github/workflows/deploy.yml`), publish a
  release (that deploys too), or run anything against the production server.
- Do not start any workflow that touches the server (the backups, access reminders, game scores, ...) unless the
  owner asks for that exact workflow in so many words.
- Never merge pull requests. Open them; the owner reviews, merges and deploys.

## Secrets
- `.env.prod` lives only on the server (`/opt/barkandambrosiagallery/.env.prod`) and is gitignored: never commit it.
- Never print or paste passwords or keys. For checks, compare fingerprints (e.g. `md5sum`), never the values.
- Never run `git clean -fdx` on the server.

## Working style
- Small, reviewable PRs, one topic each, with tests. New tests go in new files where possible, so open PRs merge cleanly.
- Grey/white/black theme; colour only where it carries meaning. Ratings use one scale (grey, then red → orange →
  yellow → green; `game_scale.py`); blue means IBBI-AI and purple the players. Keep player-facing text short.
- The full site theme and UI/UX rules live in `docs/design_theme.md` (with CSS tokens and button/spinner components
  in `beetlesgallery/static/css/input.css`). Read `docs/design_theme.md` before changing any template or stylesheet:
  minimalist white/grey theme, color only for meaning, three button roles (`.btn-main`, `.btn-primary`, `.btn-secondary`;
  never black), dark-grey ticks, unified `.loading-spinner` saying "Loading", numbers grouped in threes, modal-based Data
  hubs, sliding `.tab-segmented-group` tabs, and **no back buttons** on auth, tabbed, modal, or public info pages.

## Project facts
<!-- Lasting commands and gotchas (checklist step 4), one short line each. -->
- Run only the touched tests, in a throwaway stack with its own name (never the owner's project `barkandambrosiagallery`):
  `docker compose -p bagtest -f docker-compose.yml run --rm web pixi run python manage.py test --noinput <modules>`,
  then `docker compose -p bagtest -f docker-compose.yml down -v`.
- `manage.py test --parallel` can crash with "cannot pickle 'traceback' object" when a subTest fails; re-run without it to see the failure.
- What a player's request needs from the whole collection is never counted in it: it uses the last result, and the worker counts again
  (`game_count_later.count_later`).
- After changing a template, script or stylesheet, also run every test that reads the site's files as a whole
  (`grep -rlE 'rglob\(|\.glob\(' beetlesgallery --include='test_*.py'`): they hold rules that a page's own tests do not know.
- Tests that open a page use `PageBehaviourCase` (`beetles_app/testing.py`): CI does not run `collectstatic`.
- Tests share one locmem cache: clear it in a test that reads cached Image Browser counts or filters, or it may see another test's.
- The stored pages of the Taxonomy section (`taxonomy_cache.py`): an answer or a pin throws them away only when a page shows it
  (`people_said_something`); the search and the home page's numbers go only when the facts themselves change. One job at a time makes the
  pages again, in parts, once nothing changed for a minute (`warm_in_background`): never queue such a job at every change.
- Django writes invalid SQL for `OpClass` on an expression in a `GinIndex`: write such indexes as `RunSQL` (migration 0058).
- Annotate opens the next image before the server has answered. A change belongs to `shownImageId()`, read before the first wait, and is
  sent with `sendInTurn` (`test_annotate_saves.py`; such tests run a page's own functions in Node). A person goes to another image with
  `goToImage`, which asks about what is not saved; `selectImage` only loads one, after that image's own changes are done.
- Files are stored with LF in git and checked out with CRLF on Windows (`core.autocrlf`); keep a file's line endings when editing it
  (`sed -i` in Git Bash turns CRLF into LF).
- One trip between Cloudflare and the server takes 0.13 s: `--keep-alive 20` keeps connections open and `CompressPagesMiddleware` sends
  pages compressed (`docs/production_setup.md`). Count the trips of a new page or game before the milliseconds of its code.
- The species list has rows that are no species or no genus: "Ips sp. undetermined", and "Ipini sp. undetermined" with the tribe in
  the column of the genus. Before counting species or genera, use `review_order.name_of` (or `game_taxa.is_placeholder_genus`).
- "Most useful first" (`beetles_app/review_order.py`, `docs/review_order.md`) is worked out every night, at the end of
  `recompute_game_scores`. The pages and Naming (`game_useful.py`) only read the stored order. Which species are pests is never
  written in the code.
- Through the Cloudflare Tunnel (`docs/cloudflare_tunnel.md`) every request has the tunnel's own address: a limit or a note per visitor
  uses `auth_sessions.client_ip(request)`, never `REMOTE_ADDR`, or all visitors share it.
- The site has sections (Images, Taxonomy, AI, the game, Account), each with its pages as tabs. One list drives the
  menus, the phone's title bar, the tab strip and the home buttons: `beetles_app/site_sections.py`. Adding a page to
  a section is one `Tab(...)` entry there, whose `allowed` must repeat the view's own access rule. Two tests have a list of all tabs:
  `test_sidebar_hover_submenus.py` and `test_per_tab_permissions.py`.
- gunicorn replaces each web process after about every 2,000 requests, and no visitor may notice: `wsgi.py` loads every page's code first,
  and gunicorn stays at 27.0.1 or newer (older ones lose a visit each time; `test_first_visitor.py`).
- Every new page, tab or action needs an access switch: one `Switch(...)` line in `beetles_app/areas.py`, checked in
  the view with `@area_required(key)` or `has_area(user, key)` (never only by hiding a link). Superusers set who has
  it on Account -> Access. `test_access_golden.py` fails for an address that is not in its table; `docs/access.md`
  says how to record it again and what the rule is.
- The lab's sample database (#898) is not public: every table of it starts with `lab_`, and staging never copies those rows from the
  live site (`scripts/staging_refresh.sh`). It keeps a copy that the owner loaded there only while its password is not public
  (`staging.is_public`, `staging_prepare`; `test_lab_staging_guard.py`). No other table may start with `lab_`.
- The password of staging stands nowhere in this repository: it is a GitHub secret (`docs/staging.md`).
- In Samples (`lab`) a view that sends samples as a file calls `downloads.write_down` first, and a table with an account has `TheirName`
  beside it: the name stays when the account is deleted.
- Where a vial is kept it says itself (`Vial.storageLocation`, a text with the whole way), or its number does (`lab_storagenumbers`): ask
  `storage.places().where(number, text)`. A place that somebody types comes on the list with `storage.keep`, never by itself from a loaded copy.
- The database refuses to change or delete what was written down about samples (`lab_update`, `lab_download`, `lab_historicalname`, a saved
  `lab_load`; `lab` migration 0006). A test that has to do it uses `locking.unlocked()`.
- An answer in Fact Check can throw away what is stored under the version of the facts (`bump_facts_version`). A page that counts over the
  whole database shows its last numbers and lets the worker count again, as the home page and Coverage do (`beetles_app/last_numbers.py`).
- GitHub's merge button knows only one common starting point. When pull requests that contain each other are merged one by one, it shows
  conflicts that git does not see: merge `main` into the branch and push, or put them into one branch made from `main`.
- The species of an image (`Beetles.taxon`) is a Taxon's pk, but that of a lab sample (`Identification.taxon`) is its species ID
  (`valid_species_id`): compare them by `current__taxon__id`.
- Icons and charts come from our own server, never a CDN; the icon font only from the sources in `scripts/make_icons.py` (licences). After using an icon that is new to the site, run `scripts/make_icons.py`
  (it needs a throwaway container: see its top); `test_own_icons.py` fails until then.

## Lessons learned
<!-- One line per repeated mistake, newest first: date, the mistake, the rule. -->
- 2026-12-16: Auth pages and modal/data subpages kept reintroducing inconsistent back links and off-theme grey cards — follow `docs/design_theme.md` strictly (zero back buttons on auth, tabbed, modal, and info pages; use sliding `.tab-segmented-group` tabs and consistent white cards; enforce with `test_auth_and_theme_rules.py`).
