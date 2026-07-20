from django.urls import path
from . import views

urlpatterns = [
	path("sounds/<str:sound_id>/", views.sound_serve, name="sound_serve"),
	path("export/<str:content_type>/<int:obj_id>/<str:fmt>/", views.export_document, name="export_document"),
]
