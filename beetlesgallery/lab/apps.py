from django.apps import AppConfig


class LabConfig(AppConfig):
    """The lab's samples (docs/samples.md). The label makes every table's name start with lab_: staging leaves those out."""
    default_auto_field = 'django.db.models.BigAutoField'
    name = 'beetlesgallery.lab'
    label = 'lab'
    verbose_name = "Samples"

    def ready(self):
        from beetlesgallery.beetles_app.species_list import species_list_updated

        from .names import our_list_updated
        species_list_updated.connect(our_list_updated, dispatch_uid="lab_samples_follow_our_species_list")
