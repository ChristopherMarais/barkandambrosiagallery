from django.urls import path

from . import compare_views, edit_views, export_views, load_views, name_views, views

urlpatterns = [
    path("", views.samples, name="samples"),
    path("vial/<int:number>/", views.vial, name="samples_vial"),
    path("download/", export_views.samples_table, name="samples_table"),
    path("of/", views.samples_of, name="samples_of"),
    path("record/<int:number>/", views.record, name="samples_record"),
    path("add/", edit_views.samples_add_vial, name="samples_add_vial"),
    path("record/<int:number>/add/", edit_views.samples_add_beetle, name="samples_add_beetle"),
    path("record/<int:number>/vial/", edit_views.samples_edit_vial, name="samples_edit_vial"),
    path("record/<int:number>/edit/", edit_views.samples_edit_beetle, name="samples_edit_beetle"),
    path("record/<int:number>/identify/", edit_views.samples_identify, name="samples_identify"),
    path("record/<int:number>/move/", edit_views.samples_move, name="samples_move"),
    path("record/<int:number>/remove/", edit_views.samples_remove, name="samples_remove"),
    path("record/<int:number>/put-back/", edit_views.samples_put_back, name="samples_put_back"),
    path("written/", edit_views.samples_written, name="samples_written"),
    path("places/", edit_views.samples_places, name="samples_places"),
    path("ready/", edit_views.samples_ready, name="samples_ready"),
    path("names/", name_views.samples_names, name="samples_names"),
    path("names/<int:pk>/", name_views.samples_name, name="samples_name"),
    path("names/species/", name_views.samples_species, name="samples_species"),
    path("compare/", compare_views.samples_compare, name="samples_compare"),
    path("data/", load_views.samples_data, name="samples_data"),
    path("data/load/", load_views.samples_load_file, name="samples_load_file"),
    path("data/load/<int:pk>/", load_views.samples_load, name="samples_load"),
    path("data/load/<int:pk>/state/", load_views.samples_load_state, name="samples_load_state"),
    path("data/darwin-core/", export_views.samples_darwin_core, name="samples_darwin_core"),
    path("data/old-site/", export_views.samples_old_site, name="samples_old_site"),
    path("data/switch-day/", edit_views.samples_switch_day, name="samples_switch_day"),
]
