# Who may use what: the access switches

Every page, tab and action that is not open to everybody is behind a **switch**. A superuser decides who has each
switch. Superusers themselves have everything, and only superusers manage access. The one exception is Samples: it can be for
one superuser alone at first (below).

## The rule

The code asks one question, `has_area(user, key)` (`beetles_app/areas.py`):

1. A superuser: yes, always. Only for the switches of Samples it can be no, while they are for another superuser alone.
2. The switch was **given** to this person, or **taken away** from them: that decides. For the lab's samples one switch
   needs another: taking "Browse samples" away takes "See private samples" away too, even if that one was given (`NEEDED`).
3. The person was given a switch that includes this one: yes. (Editing names and records includes boxes; bulk
   validation includes validating one at a time; seeing private samples includes browsing them, downloading, editing or
   loading samples includes both, loading includes downloading, and editing many samples includes editing and downloading.
   Deciding about the lab's names comes with none of these.)
4. Otherwise the switch's **default** for the whole site:
   - "Visitors too": yes for everybody, signed in or not;
   - "Every account": yes for a signed-in account;
   - "Only people I tick": no.

An account that is switched off counts as a visitor. A switch at "Every account" does not open the switches it
includes: only a switch given to a person does (rule 3).

## Where it is managed

- **Account, the person's window** ("Edit user details"): the switches by section and tab. A switch nobody has by
  default is a tick box (ticked: given). A switch every account has is a choice: as everyone, give, take away.
- **Account, Permissions** (`/tools/access/`): the whole list with each default, who was given or lost what, a "who has
  what" list with filters and a CSV, and the log of changes. Changing a default first says how many accounts get or
  lose something.
- **Access requests**: an approver can give the switches that are at "Only people I tick" right now and are not
  site-level tools.

Every change is written to the log (`AccessChange`), wherever it was made.

## Samples for one superuser at first

Until Samples is ready, not every superuser has to see it. Account, Permissions, section "Samples" says which of them do, with the
buttons "Only me" and "All superusers". When Samples first comes to a site that has superusers, it is hidden from all of them
until one presses a button (migration `lab/0004`). A new site starts with all superusers.

- It is one row of `AccessDefault`, `samples_superusers`: the id of the one superuser, or 0 for none. No row means all of them.
- It is no secret and no lock: every superuser can open this page and press "Only me". The log says who did.
- People who were given a switch of Samples have it in any case.
- On staging it is open for the shared account after every update (`staging_prepare`).

## The list

One list, `SWITCHES` in `beetles_app/areas.py`. Each switch has a key, a label, what it lets a person do, a section
and tab (the keys of `site_sections.py`), the code's default, the defaults it may take, and whether it is a
site-level tool.

| Kind of switch | Defaults it may take |
|---|---|
| Reading or downloading that needs an account | "Every account", "Only people I tick" |
| Changing curated data | "Only people I tick", "Every account". Never visitors |
| Site-level tools (site notice, species tables, model predictions) | "Only people I tick" |
| The lab's samples, also just to read them (`docs/samples.md`) | "Only people I tick", and never through an access request |
| A page that works without an account (none is a switch yet) | all three |

The code's defaults are the rules the site had before there were switches. A default a superuser changed is stored
(`AccessDefault`) and read through the cache; the cache is cleared when one changes. If neither the cache nor the
table can be read, the code's defaults are used and it is logged.

## Adding a switch for a new page, tab or action

1. Add one `Switch(...)` line to `SWITCHES` in `areas.py`: a new key, a short label and description, its section and
   tab, and "Only people I tick" as its default unless the owner said otherwise. Nothing is granted to anybody by
   adding it. No migration is needed.
2. Check it in the view: `@area_required(key)` for a page, or `has_area(request.user, key)` for an action. Hiding
   a link is not protection: the view must refuse too. In templates it is `{% if areas.<key> %}`.
3. If it is a tab, give the tab the same key in `site_sections.py`.
4. Record the golden table again (below) and check that only the new address changed.

## The golden table

`beetles_app/test_access_golden.py` asks every address of the site and of the API as a visitor, a basic account, an
account with one area at a time, a staff account and a superuser, and compares what happens with
`test_access_golden.csv`. A change to how access is decided must not change one cell. The test also fails for an
address that is not in the table, so a new page cannot go in without a decision.

To record the table again, on purpose:

```
RECORD_ACCESS_TABLE=rewrite python manage.py test beetlesgallery.beetles_app.test_access_golden
```

In Docker: `docker compose -p <your project> run --rm -e RECORD_ACCESS_TABLE=rewrite web pixi run python manage.py
test --noinput beetlesgallery.beetles_app.test_access_golden`. That run rewrites the file and ends with one failing
test, so it is never mistaken for a check. Then read `git diff` of the csv: only the rows you meant to change may
differ. An address that needs an id gets a made-up one in `PARAMS` at the top of the test.
