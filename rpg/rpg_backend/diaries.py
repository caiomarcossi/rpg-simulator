from .i18n import load_translations

def get_diaries_texts_for_language(language):
	return load_translations("diaries", language)
