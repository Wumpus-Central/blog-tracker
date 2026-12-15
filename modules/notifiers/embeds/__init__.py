MAX_TITLE_LEN = 256
MAX_DESCRIPTION_LEN = 4096
MAX_FIELD_VALUE_LEN = 1024


def truncate(text, limit):
    if text is None:
        return None
    text = str(text)
    if len(text) <= limit:
        return text
    if limit <= 3:
        return text[:limit]
    return text[: limit - 3] + "..."
