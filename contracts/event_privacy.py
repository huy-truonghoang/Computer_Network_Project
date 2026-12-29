"""Validate activity metadata before queueing or inserting a row."""
import re
from functools import lru_cache


@lru_cache(maxsize=1)
def _extractor():
    from tldextract import TLDExtract
    return TLDExtract(suffix_list_urls=(), cache_dir=None)


def subject_for(kind: str, value: str) -> str:
    if (not value or value != value.strip() or len(value) > 255
            or re.search(r'[/\\?#@<>"|\x00-\x1f\x7f]', value)):
        raise ValueError("Expected activity metadata only")
    if kind in ("domain_query", "blocked_domain"):
        name = value.rstrip(".").lower().encode("idna").decode("ascii")
        if not re.fullmatch(r"[a-z0-9-]+(?:\.[a-z0-9-]+)+", name) or len(name)>253:
            raise ValueError("Invalid domain")
        registered = _extractor()(name).top_domain_under_public_suffix
        if not registered and (name.count(".") != 1 or name.replace(".", "").isdigit()):
            raise ValueError("Unknown domain suffix")
        return registered or name
    if kind in ("app_start", "app_stop", "blocked_app"):
        if ":" in value or value in (".", ".."):
            raise ValueError("Expected process basename")
    elif not re.fullmatch(r"[\w.-]+(?::\d+)?", value):
        raise ValueError("Expected reason code")
    return value
