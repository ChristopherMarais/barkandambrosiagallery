from django.urls import path

from . import views

urlpatterns = [
    path("", views.samples, name="samples"),
    path("vial/<int:number>/", views.vial, name="samples_vial"),
    path("record/<int:number>/", views.record, name="samples_record"),
]
