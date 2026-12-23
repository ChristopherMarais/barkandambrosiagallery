from django.apps import AppConfig


class LabConfig(AppConfig):
    """The lab's samples (docs/samples.md). The label makes every table's name start with lab_: staging leaves those out."""
    default_auto_field = 'django.db.models.BigAutoField'
    name = 'beetlesgallery.lab'
    label = 'lab'
    verbose_name = "Samples"
