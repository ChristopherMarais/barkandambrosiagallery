"""
Error reports to Sentry (docs/sentry.md). Off unless the server sets SENTRY_DSN, so local runs, CI and tests send
nothing. Errors in the web app and in the Celery worker are reported, tagged with the release (APP_VERSION) and the
environment (production or staging).

A report says what broke, on which page and in which browser. It does not say who it was or what they typed: the privacy
notice promises that. send_default_pii=False is not enough for it. Sentry still sends the submitted form, the words
somebody searched for, the values the code was working with and the header with the visitor's IP address from Cloudflare.
So everything passes through only_the_error() before it goes out. test_error_report_contents.py looks at what is left.

Requests for a host the site doesn't serve (bots scanning the server's IP address) are refused by Django as they should
be, and not reported: they are expected, many, and would bury real errors (DISALLOWED_HOST_LOGGER).
"""
import re
from urllib.parse import parse_qsl, urlencode

DISALLOWED_HOST_LOGGER = "django.security.DisallowedHost"
PRIVATE = "beetlesgallery.lab"   # the lab's samples (docs/samples.md) are not public: of an error there, not even the text is sent
HEADERS = {"User-Agent", "Host", "Content-Type", "Content-Length"}   # the only ones that are sent
# After the first line of an error, PostgreSQL shows the row or the query that caused it, with the values in it
VALUES_IN_AN_ERROR = re.compile(r"\n(?:DETAIL|CONTEXT|QUERY|HINT|LINE \d+):.*", re.DOTALL)


def only_the_error(event, hint=None):
    """A report without who it was and what they typed."""
    event.pop("user", None)
    request = event.get("request", {})
    for name in ("data", "cookies"):
        request.pop(name, None)
    if "headers" in request:
        request["headers"] = {name: value for name, value in request["headers"].items() if name in HEADERS}
    if request.get("query_string"):   # "q=weevil&page=2" becomes "q=&page="
        request["query_string"] = urlencode([(name, "") for name, _ in parse_qsl(request["query_string"], keep_blank_values=True)])
    errors = event.get("exception", {}).get("values", [])
    places = [frame.get("module") or "" for error in errors for frame in (error.get("stacktrace") or {}).get("frames", [])]
    is_private = any(place.startswith(PRIVATE) for place in places)
    for error in errors:
        error["value"] = "not sent" if is_private else VALUES_IN_AN_ERROR.sub("", error.get("value") or "")
    if said := event.get("logentry"):   # "Could not send %s", and only the numbers of what was in the place of %s
        said.pop("formatted", None)
        said["params"] = [value if isinstance(value, (int, float)) else "..." for value in said.get("params") or []]
    event["extra"] = {name: value for name, value in event.get("extra", {}).items() if name == "celery-job"}   # which job it was
    for span in event.get("spans", []):   # only there when SENTRY_TRACES_SAMPLE_RATE is set
        span.pop("data", None)
        if span.get("op", "").startswith(("http", "cache", "db.redis")):   # these have an address or a key in their name
            span["description"] = span["op"]
    return event


def only_what_happened(step, hint):
    """What came before the error: the queries, which have %s for a value, and what our own code logged, also with %s."""
    if step.get("category") == "query":
        return step
    record = hint.get("log_record")
    if record and record.name.startswith("beetlesgallery"):
        return step | {"message": str(record.msg), "data": {}}
    return None


def init(dsn, environment="production", release=None, traces_sample_rate=0.0):
    """Start Sentry when ``dsn`` is set; returns whether it started."""
    if not dsn:
        return False
    import sentry_sdk
    from sentry_sdk.integrations.celery import CeleryIntegration
    from sentry_sdk.integrations.django import DjangoIntegration
    from sentry_sdk.integrations.logging import ignore_logger

    sentry_sdk.init(
        dsn=dsn,
        environment=environment or "production",
        release=release or None,
        integrations=[DjangoIntegration(), CeleryIntegration()],
        send_default_pii=False,          # no IP address, cookies or user name; see above for the rest
        max_request_body_size="never",
        include_local_variables=False,
        before_send=only_the_error,
        before_send_transaction=only_the_error,
        before_breadcrumb=only_what_happened,
        traces_sample_rate=traces_sample_rate,   # 0: errors only, no performance tracing
    )
    ignore_logger(DISALLOWED_HOST_LOGGER)   # a wrong Host header is refused, never an error to look at
    return True
