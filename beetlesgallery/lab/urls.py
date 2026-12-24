from django.urls import path

from . import compare_views, export_views, load_views, name_views, views

urlpatterns = [
    path("", views.samples, name="samples"),
    path("vial/<int:number>/", views.vial, name="samples_vial"),
    path("record/<int:number>/", views.record, name="samples_record"),
    path("names/", name_views.samples_names, name="samples_names"),
    path("names/<int:pk>/", name_views.samples_name, name="samples_name"),
    path("names/species/", name_views.samples_species, name="samples_species"),
    path("compare/", compare_views.samples_compare, name="samples_compare"),
    path("data/", load_views.samples_data, name="samples_data"),
    path("data/load/", load_views.samples_load_file, name="samples_load_file"),
    path("data/load/<int:pk>/", load_views.samples_load, name="samples_load"),
    path("data/load/<int:pk>/state/", load_views.samples_load_state, name="samples_load_state"),
    path("data/darwin-core/", export_views.samples_darwin_core, name="samples_darwin_core"),
]
