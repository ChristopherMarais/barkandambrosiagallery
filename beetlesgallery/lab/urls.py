from django.urls import path

from . import load_views, names_views, views

urlpatterns = [
    path("", views.samples, name="samples"),
    path("vial/<int:number>/", views.vial, name="samples_vial"),
    path("record/<int:number>/", views.record, name="samples_record"),
    path("names/", names_views.names, name="samples_names"),
    path("data/", load_views.samples_data, name="samples_data"),
    path("data/load/", load_views.samples_load_file, name="samples_load_file"),
    path("data/load/<int:pk>/", load_views.samples_load, name="samples_load"),
    path("data/load/<int:pk>/state/", load_views.samples_load_state, name="samples_load_state"),
]
