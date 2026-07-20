from .i18n import load_translations

def get_deities_texts_for_language(language):
	return load_translations("deities", language)
