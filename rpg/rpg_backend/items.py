from .i18n import load_translations

def get_items_texts_for_language(language):
	return load_translations("items", language)
