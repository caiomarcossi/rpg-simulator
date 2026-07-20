import re

def slugify(text):
	text=re.sub(r"[^\w\s-]", "", text or "").strip().lower()
	return re.sub(r"[\s_-]+", "-", text) or "documento"

def escape_html(text):
	return (text or "").replace("&","&amp;").replace("<","&lt;").replace(">","&gt;").replace('"',"&quot;")

def build_world_sections(world):
	sections=[("Descrição",[world.desc or "-"]),("História",[world.historia or "-"])]
	if world.usa_linhagem_divina:
		sections.append(("Linhagem divina",[f"Máximo de deuses: {world.max_deuses_linhagem}"]))
	sections.append(("Moeda",[world.moeda_label()]))
	return sections

SEXO_LABELS={"masculino":"Masculino","feminino":"Feminino"}
CATEGORIA_LABELS={"comida":"Comida","pocao":"Poção","item_especial":"Item Especial","outros":"Outros"}

def build_ficha_sections(ficha):
	sections=[
		("Informações gerais",[
			f"Sexo: {SEXO_LABELS.get(ficha.sexo,ficha.sexo)}",
			f"É semideus: {'Sim' if ficha.eh_semideus else 'Não'}",
			f"Nível: {ficha.level()} (XP: {ficha.xp})",
			f"{ficha.world.moeda_label()}: {ficha.dracmas}",
		]),
		("Descrição",[ficha.descricao or "-"]),
		("História",[ficha.historia or "-"]),
	]
	deuses=[l.deidade.nome for l in ficha.linhagem.select_related("deidade").all()]
	if deuses:
		sections.append(("Linhagem divina",deuses))
	medo_vicio=[]
	if ficha.medo: medo_vicio.append(f"Medo: {ficha.medo}")
	if ficha.vicio: medo_vicio.append(f"Vício: {ficha.vicio}")
	if medo_vicio:
		sections.append(("Medo e vício",medo_vicio))
	efeitos=[e.texto for e in ficha.efeitos.all()]
	if efeitos:
		sections.append(("Efeitos",efeitos))
	inv=[f"{it.nome} ({CATEGORIA_LABELS.get(it.categoria,it.categoria)})" for it in ficha.inventario.all()]
	if inv:
		sections.append(("Inventário",inv))
	pet=getattr(ficha,"pet",None)
	if pet:
		pet_lines=[f"{pet.nome} ({pet.tipo or '-'}, {pet.genero or '-'})"]
		pet_lines+=[e.texto for e in pet.efeitos.all()]
		sections.append(("Pet",pet_lines))
	materias={}
	for fm in ficha.modulos_atribuidos.select_related("modulo__materia").all():
		materias.setdefault(fm.modulo.materia.nome,[]).append(fm.modulo.numero)
	if materias:
		sections.append(("Matérias",[f"{nome}: módulos {', '.join(str(n) for n in sorted(nums))}" for nome,nums in materias.items()]))
	return sections

def build_materia_sections(materia):
	sections=[("Descrição",[materia.desc]),("Deuses",[d.nome for d in materia.deuses.all()] or ["-"])]
	for modulo in materia.modulos.prefetch_related("habilidades").all():
		lines=[modulo.desc or "-"]
		for h in modulo.habilidades.all():
			tipo="Magia" if h.tipo=="magia" else "Habilidade"
			vantagem=f" (vantagem: {h.vantagem})" if h.vantagem else ""
			lines.append(f"[{tipo}] {h.nome}: {h.descricao or '-'}{vantagem}")
		sections.append((f"Módulo {modulo.numero}",lines))
	return sections

def build_diario_sections(diario):
	entradas=diario.entradas.all()
	if not entradas:
		return [("Entradas",["Nenhuma entrada registrada."])]
	return [(e.created_at.strftime("%d/%m/%Y %H:%M"),[e.texto]) for e in entradas]

def render_txt(title, sections):
	lines=[title.upper(),"="*len(title),""]
	for heading,body in sections:
		lines.append(heading)
		lines.append("-"*len(heading))
		lines+=list(body)
		lines.append("")
	return "\n".join(lines), "text/plain; charset=utf-8", "txt"

def render_md(title, sections):
	lines=[f"# {title}",""]
	for heading,body in sections:
		lines.append(f"## {heading}")
		for line in body:
			lines.append(f"- {line}")
		lines.append("")
	return "\n".join(lines), "text/markdown; charset=utf-8", "md"

def render_html(title, sections):
	parts=[
		"<!DOCTYPE html><html><head><meta charset=\"utf-8\">",
		f"<title>{escape_html(title)}</title>",
		"<style>body{font-family:sans-serif;max-width:700px;margin:2em auto;padding:0 1em}h1{border-bottom:2px solid #333}h2{color:#444}</style>",
		"</head><body>",
		f"<h1>{escape_html(title)}</h1>",
	]
	for heading,body in sections:
		parts.append(f"<h2>{escape_html(heading)}</h2><ul>")
		for line in body:
			parts.append(f"<li>{escape_html(line)}</li>")
		parts.append("</ul>")
	parts.append("</body></html>")
	return "\n".join(parts), "text/html; charset=utf-8", "html"

RENDERERS={"txt":render_txt,"md":render_md,"html":render_html}

def render_document(title, sections, fmt):
	renderer=RENDERERS.get(fmt)
	if renderer is None:
		return None
	return renderer(title, sections)
