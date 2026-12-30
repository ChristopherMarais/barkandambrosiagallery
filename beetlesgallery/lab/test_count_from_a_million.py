"""
In some tables the lab's own numbers are ids too, so what is made here counts from a million on. That stays so when the tables are emptied:
staging does that with each update, and the made-up samples come back after it (docs/staging.md).
"""
from io import StringIO

from django.contrib.auth import get_user_model
from django.core.management import call_command
from django.test import override_settings
from django.urls import reverse

from beetlesgallery.beetles_app.testing import PageBehaviourCase

from .models import Event, Identification, Name, Sample, Vial
from .testing import Form, make_species

A_MILLION = 1_000_000


@override_settings(STAGING=True, STAGING_ACCOUNT="stagedtesting", STAGING_PASSWORD="made-up")
class AfterAnUpdateOfStagingTests(PageBehaviourCase):
    def setUp(self):
        super().setUp()
        for epithet in ("maior", "minor", "minimus"):
            make_species(f"Fictus {epithet}")
        for command in ("made_up_samples", "staging_prepare", "made_up_samples"):   # what two updates do, one after the other
            call_command(command, stdout=StringIO())
        self.client.force_login(get_user_model().objects.get(username="stagedtesting"))   # nobody else can sign in there

    def test_a_new_vial_with_a_name_that_no_sample_has_yet(self):
        written = "Fictus minor Example, 1912"   # as the list of species fills it in
        self.assertFalse(Name.objects.filter(name=written).exists())
        page = self.client.get(reverse("samples_add_vial"))
        answer = self.client.post(reverse("samples_add_vial"), Form(page, "sample-form").values | {
            "scientificName": written, "individualCount": "1", "country": "Norway", "eventDate": "14 Jun 2017", "recordedBy": "Doe, Jane"})
        self.assertEqual(answer.status_code, 302, answer.context and answer.context["form"].errors)
        said = Identification.objects.select_related("sample__vial__event", "name").get(scientificName=written)
        for thing in (said, said.name, said.sample.vial.event):
            self.assertGreaterEqual(thing.pk, A_MILLION, thing)

    def test_the_numbers_of_vials_and_records_go_on_from_the_highest(self):
        """These two are written on labels, so they do not jump."""
        vial, record = (model.objects.order_by("-pk").values_list(field, flat=True)[0] for model, field in ((Vial, "number"), (Sample, "pk")))
        self.assertLess(max(vial or 0, record), A_MILLION)

    def test_all_that_the_lab_numbers_itself(self):
        """The lab's own numbers are far below a million, so they never meet."""
        for model in (Event, Identification, Name):
            self.assertLess(model.objects.order_by("-pk").values_list("pk", flat=True)[0], A_MILLION, model)
