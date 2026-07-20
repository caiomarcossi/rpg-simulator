from .i18n import load_translations

def get_materias_texts_for_language(language):
	return load_translations("materias", language)
