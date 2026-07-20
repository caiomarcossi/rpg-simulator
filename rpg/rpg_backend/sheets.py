from .i18n import load_translations

def get_sheets_texts_for_language(language):
	return load_translations("sheets", language)
