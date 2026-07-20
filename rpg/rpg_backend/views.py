from django.contrib.auth.decorators import login_required
from django.http import FileResponse, Http404, HttpResponse
from django.shortcuts import get_object_or_404
from .sounds import VALID_SOUNDS, get_sound_path
from .documents import (
	slugify, render_document,
	build_world_sections, build_ficha_sections, build_materia_sections, build_diario_sections,
)

@login_required
def sound_serve(request, sound_id):
	if sound_id not in VALID_SOUNDS:
		raise Http404
	path=get_sound_path(sound_id)
	if not path.exists():
		raise Http404
	return FileResponse(open(path, "rb"), content_type="audio/ogg")

@login_required
def export_document(request, content_type, obj_id, fmt):
	from .models import World, Ficha, Materia, Diario, Table
	if fmt not in ("txt", "md", "html"):
		raise Http404
	if content_type=="world":
		obj=get_object_or_404(World, id=obj_id, owner=request.user)
		title=obj.nome
		sections=build_world_sections(obj)
	elif content_type=="ficha":
		obj=get_object_or_404(Ficha.objects.select_related("world"), id=obj_id, owner=request.user)
		title=obj.nome
		sections=build_ficha_sections(obj)
	elif content_type=="materia":
		obj=get_object_or_404(Materia.objects.select_related("world"), id=obj_id, world__owner=request.user)
		title=obj.nome
		sections=build_materia_sections(obj)
	elif content_type=="diario":
		obj=get_object_or_404(Diario.objects.select_related("world"), id=obj_id)
		is_owner=obj.world.owner_id==request.user.id
		is_table_member=Table.objects.filter(active_world=obj.world, members=request.user).exists()
		if not (is_owner or is_table_member):
			raise Http404
		title=obj.nome
		sections=build_diario_sections(obj)
	else:
		raise Http404
	content, mime, ext=render_document(title, sections, fmt)
	response=HttpResponse(content, content_type=mime)
	response["Content-Disposition"]=f'attachment; filename="{slugify(title)}.{ext}"'
	return response
