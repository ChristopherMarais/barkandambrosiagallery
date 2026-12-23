from django.urls import path

from . import export_views, load_views, views

urlpatterns = [
    path("", views.samples, name="samples"),
    path("data/", load_views.samples_data, name="samples_data"),
    path("data/load/", load_views.samples_load_file, name="samples_load_file"),
    path("data/load/<int:pk>/", load_views.samples_load, name="samples_load"),
    path("data/load/<int:pk>/state/", load_views.samples_load_state, name="samples_load_state"),
    path("data/darwin-core/", export_views.samples_darwin_core, name="samples_darwin_core"),
]
