# The staging site

`main` running on the server next to production, at **https://staging.barkandambrosiagallery.org**, so changes can
be tried there before a release. Production keeps deploying only when you publish a release.

| | Production | Staging |
|---|---|---|
| Code | the last release | `main`, deployed on every push to it |
| Folder | `/opt/barkandambrosiagallery` | `/opt/barkandambrosia_staging/app` |
| Database | `/opt/barkandambrosia_data/postgres` | its own, `/opt/barkandambrosia_staging/postgres` |
| Images | `/opt/barkandambrosia_data/media` | production's, read through a copy-on-write layer: what staging adds, changes or deletes goes to `/opt/barkandambrosia_staging/media-upper` |
| Containers | `docker compose -f docker-compose.yml -f docker-compose.prod.yml` | `docker compose -f docker-compose.staging.yml -p barkandambrosia-staging` |
| Port | 80 | 8080 |
| Email | sent | never sent (written to the log) |
| AI classifier (Modal) | app `ibbi-api` | its own app, `ibbi-api-staging` |
| Who can sign in | everyone with an account | only the shared account **stagedtesting**, with the password the owner chose |

Every staging page has a red **STAGING** bar, asks search engines not to index it, and sends visitors who are not
signed in to the sign-in page. Its sign-in cookie has a different name from production's, so the two never mix.

Nothing that is done on staging reaches the live site: its database, its background worker, its AI service and every image
that is added, changed or deleted there are its own.

## The password

Everybody can read this repository, so the password never stands in it. You choose it:

1. *GitHub → Settings → Secrets and variables → Actions → New repository secret*. Name: `STAGING_PASSWORD`. Secret: 16 or
   more letters and digits (`.`, `_` and `-` are fine too). A password manager can make one.
2. It counts from the next push to `main` on. Or start it yourself: *Actions → Deploy Staging → Run workflow*.

Then everybody is signed out, and only people you gave the password to get in. To change it, update the secret and do step 2
again. No log ever shows it: `staging_password.sh` writes it into `.env.staging` on the server, and says only that it did.

Without the secret the password is the one in `.env.staging`. A short one still works, but then anybody may guess it, and
staging does not take the lab's samples (below).

## Data

Staging's data is only replaced when you ask for it ("Refresh data" below). A refresh copies production's database
with the same read-only `pg_dump` the nightly backup runs. Then `manage.py staging_prepare` scrubs it:
- it replaces every email address with `staging-<id>@staging.invalid`, also one inside another text, such as a username;
- it makes up the names of people: `Person 12` for an account or for somebody who asked for one, and it replaces what they
  wrote in their request. Usernames without an address in them stay;
- it locks every account except stagedtesting, which is a superuser, and drops all sessions and API tokens;
- it empties the tables whose name starts with `lab_`, unless staging may hold the lab's samples (below). A new table for
  that database must start with `lab_` too.

Everything else in the copy stays as it was.

Images are never copied. Staging sees production's images as they are. Uploads, edits and deletions on staging
stay on staging.

### The lab's samples

They are not public, so it depends on the password what the Samples section has here:

| Password of staging | Samples |
|---|---|
| Your own, 16 letters and digits or more | Empty, until you load a copy of the lab's database: *Samples → Data → Load samples*, the same way as on the live site. It stays through every update of staging, with everything that was edited in it |
| Shorter | Made-up ones, new after every update. Some have the number of a specimen with images, and the species of that image. The rest is invented: places such as "Example Creek", people such as "Ann Example". A copy of the lab's database is refused |

- With your own password the made-up samples go at the next update, to make room for the copy.
- When the password becomes a short one again, the next update empties the lab's tables.
- A refresh never brings the samples of the live site, and takes away those on staging. Load the copy again after it.
- `manage.py staging_prepare` and `manage.py made_up_samples` see to this, after every refresh and deploy.

## Setting it up (once, on the server)

```
bash /opt/barkandambrosiagallery/scripts/staging_setup.sh            # or: ... staging_setup.sh other.domain.org
cd /opt/barkandambrosia_staging/app
bash scripts/staging_deploy.sh      # builds and starts staging
bash scripts/staging_refresh.sh     # fills it with a scrubbed copy of production's data
```

`staging_setup.sh` clones the repository into `/opt/barkandambrosia_staging/app` and writes `.env.staging` there.
- It copies production's settings, for example the classifier keys.
- It leaves out email, cookie and host settings.
- It adds a new secret key, a new database password, a password to sign in with and `STAGING=1`.
- It only reads `.env.prod`.

To change the name of the account later, edit `STAGING_ACCOUNT` in `.env.staging`, then run `staging_deploy.sh`.

### The address

Cloudflare sends `staging.barkandambrosiagallery.org` to the server's port 80 by default, which is production's
port. Production would refuse it, because the address is not in its `ALLOWED_HOSTS`. Two settings fix that:

1. **DNS:** add a proxied (orange cloud) `A` record `staging` pointing to the server's IP, like the main one.
2. **Rules → Origin Rules → Create rule:** set *Hostname equals staging.barkandambrosiagallery.org*, then
   *Destination Port → Rewrite to 8080*.

Check it with `curl -sI https://staging.barkandambrosiagallery.org/`. It should answer with a redirect to `/accounts/login/`.

With a Cloudflare Tunnel it needs neither of them: [cloudflare_tunnel.md](cloudflare_tunnel.md).

### Only Cloudflare reaches staging

Port 8080 is open to the internet, so anyone (in practice, bots scanning addresses) can call
`http://<server IP>:8080/` and reach staging without going through Cloudflare. Django refuses them (wrong host), but
it is better that they never get there. `scripts/staging_firewall.sh` drops everything on port 8080 that doesn't come
from Cloudflare's published address ranges (IPv4 and IPv6), and `scripts/staging-firewall.service` applies it again at
every boot. Docker publishes ports underneath ufw, so a ufw rule would not do this; the script uses the `DOCKER-USER`
chain Docker keeps for such rules. It only affects port 8080: production (port 80) and SSH are untouched.

Once, on the server (after the staging checkout has this script, i.e. after the next staging deploy):

```
sudo apt-get install -y ipset
cd /opt/barkandambrosia_staging/app
sudo bash scripts/staging_firewall.sh
sudo cp scripts/staging-firewall.service /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable --now staging-firewall
```

Check it:
- `sudo bash scripts/staging_firewall.sh --status` lists the two rules and the number of Cloudflare ranges;
- from your own computer, `curl -m 10 http://<server IP>:8080/` now times out;
- https://staging.barkandambrosiagallery.org still opens (it comes through Cloudflare).

Cloudflare's ranges rarely change; `sudo systemctl restart staging-firewall` fetches them again (so does a reboot).
To undo: `sudo systemctl disable --now staging-firewall` (it runs `--off`), then
`sudo rm /etc/systemd/system/staging-firewall.service`.

### Staging's AI service

Staging has its own copy of the AI classifier on Modal (`ibbi-api-staging`), so a change to the classifier can be
tried on staging while the live site keeps using the released one. *Deploy Staging* deploys it whenever a push to
`main` changes `beetlesgallery/tools/`, or when you run the workflow by hand with **"Also deploy staging's own AI service"** ticked
(do that once after setting staging up). It costs nothing while nobody uses it.

### Deploys from GitHub

`.github/workflows/deploy-staging.yml` deploys staging on every push to `main`. It does nothing until you turn it on:
- go to *GitHub → Settings → Secrets and variables → Actions → Variables*;
- add `STAGING_ENABLED` = `true`.

It uses the same SSH secrets as the production deploy, but only ever works in `/opt/barkandambrosia_staging/app`.

## Refresh data

Use either of these:
- *Actions → Deploy Staging → Run workflow → tick "Refresh data"*;
- on the server: `cd /opt/barkandambrosia_staging/app && bash scripts/staging_refresh.sh`.

Staging is down for the few minutes this takes. Production keeps running.

## Turning it off

```
cd /opt/barkandambrosia_staging/app
docker compose -f docker-compose.staging.yml -p barkandambrosia-staging down
```

(With a tunnel, `sudo bash scripts/tunnel.sh staging stop` comes first.)

Then remove `STAGING_ENABLED`. Staging's data stays in `/opt/barkandambrosia_staging` until you delete that folder.
Production's folders are not affected.
