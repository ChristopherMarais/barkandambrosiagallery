"""
"Most useful first": the order in which images wait for review (review_order.py; docs/review_order.md).

ReviewOrder is worked out again every night and holds nothing that cannot be worked out again: emptying it loses
nothing. ReviewPest is what people decided, so nothing but the Coverage page changes it.
"""
from django.conf import settings
from django.db import models


class ReviewOrder(models.Model):
    """The place of one image that waits for review, and why: taken from the beetle on it that is needed most."""
    image_asset = models.OneToOneField("ImageAsset", on_delete=models.CASCADE, primary_key=True, related_name="review_order")
    roi = models.ForeignKey("Beetles", on_delete=models.CASCADE, related_name="+")
    place = models.PositiveIntegerField(db_index=True, help_text="1 is the most useful image to review.")
    species = models.CharField(max_length=255, blank=True, help_text="Genus and species. Empty when only the genus is known.")
    genus = models.CharField(max_length=100, blank=True)
    named = models.CharField(max_length=255, blank=True, help_text="valid_species_id of the name people gave. Empty when nobody named it.")
    by_ai = models.BooleanField(default=False, help_text="Nobody named the species: IBBI-AI did.")
    new_genus = models.BooleanField(default=False, help_text="The genus had no validated beetle.")
    pest = models.FloatField(default=0, help_text="1: a pest. 0.5: only intercepted at a border. 0: neither.")
    validated = models.PositiveIntegerField(default=0, help_text="Validated specimens the species had.")
    ready = models.BooleanField(default=False, help_text="Multi-validate can take it. The others are for Annotate.")
    worked_out_at = models.DateTimeField()

    class Meta:
        db_table = "review_order"

    def __str__(self):
        return f"{self.place}. {self.species or self.genus}"


class ReviewPest(models.Model):
    """
    A species that counts as a pest here because a person said so, next to the ones on a pest list (review_order.pests).
    Tied to the species list by its id, not by a foreign key: a new species list must never delete it.
    """
    species_id = models.CharField(max_length=255, unique=True, help_text="valid_species_id of the species list")
    name = models.CharField(max_length=255, help_text="The species' name when it was added")
    added_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name="+")
    added_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        db_table = "review_pest"
        ordering = ["name"]

    def __str__(self):
        return self.name
