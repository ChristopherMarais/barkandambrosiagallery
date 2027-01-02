"""/samples/storage/ and what is under it (urls.py)."""
from django.urls import path

from . import storage_views

urlpatterns = [
    path("", storage_views.samples_storage, name="samples_storage"),
    path("<int:pk>/", storage_views.samples_storage_place, name="samples_storage_place"),
    path("<int:pk>/edit/", storage_views.samples_storage_edit, name="samples_storage_edit"),
    path("<int:pk>/remove/", storage_views.samples_storage_remove, name="samples_storage_remove"),
    path("add/", storage_views.samples_storage_add, name="samples_storage_add"),
    path("add/many/", storage_views.samples_storage_add_many, name="samples_storage_add_many"),
    path("written/", storage_views.samples_storage_written, name="samples_storage_written"),
]
