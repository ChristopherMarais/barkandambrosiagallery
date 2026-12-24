# Sentry error reports

When the site or the Celery worker hits an error, a report goes to [Sentry](https://sentry.io) with the stack trace,
the page, the browser and the release. It is off everywhere until a server sets `SENTRY_DSN`; local runs, CI and
tests never send anything.

## Turning it on (server owner)

1. In Sentry, create a project with platform **Django** and copy its **DSN**.
2. Add to the server's env file and redeploy (or restart the containers):

   | File | Lines |
   |---|---|
   | `/opt/barkandambrosiagallery/.env.prod` | `SENTRY_DSN=<the DSN>` and `SENTRY_ENVIRONMENT=production` |
   | staging's `.env.staging` | `SENTRY_DSN=<the DSN>` and `SENTRY_ENVIRONMENT=staging` |

   One project can take both; the environment keeps them apart in Sentry's filters.
3. Optional: `SENTRY_TRACES_SAMPLE_RATE=0.05` also records how long 5% of requests take (performance). It uses up the
   plan's allowance faster, so it is off (0) by default.

The release on each report is `APP_VERSION`, which the deploy already writes (`.env.version`, e.g. `v2.4.0`).

## What is sent, and what is not

- Sent: the error and where in the code it was, the address of the page, the browser and OS, the release and environment,
  the queries before it (with `%s` for each value) and what our own code logged (the same).
- Not sent: IP addresses, cookies, user names, forms, what somebody searched for (`?q=weevil` becomes `?q=`), the page they
  came from, and the values the code was working with.
- `send_default_pii=False` does only a part of that. Sentry then still sends the form, the search, the values in the code and
  the header with the visitor's IP address from Cloudflare. `only_the_error()` in `sentry_setup.py` takes them out, and
  `beetles_app/test_error_report_contents.py` looks at what is left. Do the same for anything new that is reported.
- The first line of the error itself is sent, and an error can quote a value (`invalid literal for int(): 'abc'`). The lines
  in which PostgreSQL shows the row or the query are taken off.
- The privacy notice (`/privacy/`) shows an "Error reports" section only while `SENTRY_DSN` is set.
- Not reported: requests for a host the site doesn't serve (Django's `DisallowedHost`, e.g. bots calling the server
  by its IP address). Django still refuses them; they are expected and would only bury real errors.

## Checking it works

After deploying with the DSN set, open a Django shell on the server and send a test message:

```
docker compose -f docker-compose.prod.yml exec web pixi run python manage.py shell -c "import sentry_sdk; sentry_sdk.capture_message('Sentry test from production')"
```

It shows up under Issues in Sentry within a minute.

Code: `beetlesgallery/sentry_setup.py` (started from `settings.py`), tests in `beetles_app/test_sentry.py` and
`beetles_app/test_error_report_contents.py`.
