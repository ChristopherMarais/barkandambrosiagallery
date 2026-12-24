"""
What an error report to Sentry holds (sentry_setup.py): the error, the page, the browser and system, and nothing that says who it
was or what they typed. The privacy notice promises that (templates/privacy.html). Everything here is made up, and nothing is sent.
"""
import json
import logging
from unittest import mock

import sentry_sdk
from celery import shared_task
from django.contrib.auth import get_user_model
from django.core.handlers.wsgi import WSGIHandler
from django.core.signals import request_finished, request_started
from django.db import IntegrityError, close_old_connections
from django.test import RequestFactory, TestCase, override_settings
from django.urls import path

from beetlesgallery import sentry_setup
from beetlesgallery.beetles_app.test_pages import NO_WHITENOISE, PLAIN_STATIC
from beetlesgallery.urls import urlpatterns as pages

TYPED, SEARCHED, CAME_FROM, ADDRESS = "typed-remark", "searched-word", "word-of-the-page-before", "203.0.113.7"
NAME, EMAIL = "made-up-name", "made.up@example.org"
BROWSER = "Mozilla/5.0 (Made Up OS 10) MadeUpBrowser/1.0"
ERROR = f'duplicate key value violates unique constraint "made_up"\nDETAIL:  Failing row contains (12, {TYPED}, {EMAIL}).\n'

logger = logging.getLogger("beetlesgallery.made_up")


def broken(request):
    remark = request.POST["remark"]
    get_user_model().objects.filter(first_name=remark, last_name=request.user.username).exists()
    logger.warning("Somebody wrote %s", remark)
    logging.getLogger("another.package").warning(f"They wrote {remark}")
    raise IntegrityError(ERROR)


@shared_task
def broken_job(word):
    raise IntegrityError(ERROR)


urlpatterns = [path("broken/", broken), *pages]


class KeepsReports:
    """For tests that look at error reports."""

    def start_reports(self, **options):
        """Start Sentry the way the server does, but keep what it would send in self.sent."""
        self.sent = sent = []

        class Keep(sentry_sdk.transport.Transport):
            def capture_envelope(self, envelope):
                sent.extend(item.payload.json for item in envelope.items if item.payload.json)

        real, scope = sentry_sdk.init, sentry_sdk.get_global_scope()
        self.addCleanup(scope.set_client, scope.client)   # back to what it was, so no other test sends anything
        self.addCleanup(logging.disable, logging.root.manager.disable)
        logging.disable(logging.NOTSET)
        with mock.patch.object(sentry_sdk, "init", lambda **given: real(transport=Keep, **given)):
            sentry_setup.init("https://public@sentry.example.invalid/1", "production", "v1", **options)


@override_settings(ROOT_URLCONF=__name__, STORAGES=PLAIN_STATIC, MIDDLEWARE=[m for m in NO_WHITENOISE if "csrf" not in m])
class WhatIsSentTests(KeepsReports, TestCase):
    def open_the_broken_page(self):
        """All the way through the server's own entrance, because that is where Sentry looks at the request."""
        for signal in (request_started, request_finished):   # Django's own test client does this too: they close the database
            signal.disconnect(close_old_connections)
            self.addCleanup(signal.connect, close_old_connections)
        self.client.force_login(get_user_model().objects.create_user(NAME, EMAIL, "pw"))
        self.session = self.client.session.session_key
        request = RequestFactory().post(f"/broken/?q={SEARCHED}&page=2", {"remark": TYPED}, headers={
            "user-agent": BROWSER, "referer": f"https://testserver/?q={CAME_FROM}", "cookie": f"sessionid={self.session}",
            "cf-connecting-ip": ADDRESS, "x-forwarded-for": ADDRESS, "x-real-ip": ADDRESS})
        said = []
        with self.assertLogs("beetlesgallery.made_up"), self.assertLogs("another.package"):
            b"".join(WSGIHandler()(request.environ, lambda status, headers, *rest: said.append(status)))
        self.assertEqual(said, ["500 Internal Server Error"])

    def assertNobodyIn(self, report):
        whole = json.dumps(report)
        for private in (TYPED, SEARCHED, CAME_FROM, ADDRESS, NAME, EMAIL, getattr(self, "session", TYPED)):
            self.assertNotIn(private, whole)

    def test_a_page_that_breaks(self):
        self.start_reports()
        self.open_the_broken_page()
        report, = self.sent
        self.assertNobodyIn(report)
        self.assertNotIn("user", report)

        error, = report["exception"]["values"]
        self.assertEqual((error["type"], error["value"]), ("IntegrityError", 'duplicate key value violates unique constraint "made_up"'))
        self.assertEqual(error["stacktrace"]["frames"][-1]["function"], "broken")
        request = report["request"]
        self.assertEqual((request["url"], request["method"], request["query_string"]), ("http://testserver/broken/", "POST", "q=&page="))
        self.assertEqual(request["headers"]["User-Agent"], BROWSER)
        self.assertEqual((report["release"], report["environment"]), ("v1", "production"))
        steps = [step["message"] for step in report["breadcrumbs"]["values"]]
        self.assertEqual(steps[-1], "Somebody wrote %s")           # what our own code logs, without the value
        self.assertIn('"auth_user"."first_name" = %s', steps[-2])   # and the queries

    def test_a_job_in_the_background_that_breaks(self):
        self.start_reports()
        broken_job.apply(args=[TYPED])
        report, = self.sent
        self.assertNobodyIn(report)
        self.assertEqual(report["extra"]["celery-job"]["task_name"], broken_job.name)
        self.assertEqual(report["exception"]["values"][-1]["type"], "IntegrityError")

    def test_an_error_that_is_only_logged(self):
        self.start_reports()
        with self.assertLogs(logger):
            logger.error("Could not mail %s about request %s", EMAIL, 12)
        report, = self.sent
        self.assertNobodyIn(report)
        self.assertEqual(report["logentry"], {"message": "Could not mail %s about request %s", "params": ["...", 12]})

    def test_whatever_sentry_starts_to_send(self):
        """These are switched off already. A new version may think differently about it."""
        self.start_reports()
        self.assertEqual(sentry_sdk.get_client().options["max_request_body_size"], "never")   # it does not even read the form
        report = {"user": {"email": EMAIL}, "request": {"url": "https://testserver/", "data": {"remark": TYPED}, "cookies": {"a": "b"}}}
        self.assertEqual(sentry_setup.only_the_error(report), {"request": {"url": "https://testserver/"}, "extra": {}})

    def test_how_long_a_page_took(self):
        """Only with SENTRY_TRACES_SAMPLE_RATE, which the server can set."""
        self.start_reports(traces_sample_rate=1.0)
        self.open_the_broken_page()
        timing, = [report for report in self.sent if report.get("type") == "transaction"]
        self.assertNobodyIn(timing)
        self.assertTrue(timing["spans"])
        spans = [{"op": "http.client", "description": f"GET https://example.org/{TYPED}", "data": {"http.query": SEARCHED}},
                 {"op": "db.redis", "description": f"GET '{TYPED}'"}, {"op": "db", "description": "SELECT 1"}]
        self.assertEqual(sentry_setup.only_the_error({"spans": spans})["spans"], [
            {"op": "http.client", "description": "http.client"}, {"op": "db.redis", "description": "db.redis"}, {"op": "db", "description": "SELECT 1"}])
