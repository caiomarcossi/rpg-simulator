from .i18n import load_translations

def get_worlds_texts_for_language(language):
	return load_translations("worlds", language)
