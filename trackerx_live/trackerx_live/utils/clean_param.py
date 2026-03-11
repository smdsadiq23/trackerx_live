_NULL_STRINGS = {"null", "none", "undefined", ""}


def _clean(value):
    """
    Coerce frontend "null", "undefined", "" and Python None → None.
    Lists are cleaned element-by-element; empty lists become None.
    """
    if value is None:
        return None
    if isinstance(value, list):
        cleaned = [_clean(v) for v in value]
        cleaned = [v for v in cleaned if v is not None]
        return cleaned if cleaned else None
    if isinstance(value, str) and value.strip().lower() in _NULL_STRINGS:
        return None
    return value


def _clean_kwargs(kwargs: dict, *keys) -> dict:
    """Return a copy of kwargs with the given keys cleaned via _clean()."""
    result = dict(kwargs)
    for k in keys:
        result[k] = _clean(result.get(k))
    return result