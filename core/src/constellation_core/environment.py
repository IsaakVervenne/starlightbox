"""Resolve the settings of older installations before validation, defaults or starting child processes."""

import logging
from collections.abc import Mapping

# Only report settings the app understands. An unrelated variable can have anything in its name.
_ALIASES = {
    f"CONSTELLATION_{key}": f"STARLIGHTBOX_{key}"
    for key in (
        "BUILD_EVERY",
        "DATA",
        "DB_PASSWORD",
        "DB_PASSWORD_FILE",
        "HOST",
        "HTTPS_URL",
        "IMMICH_API_KEY",
        "IMMICH_URL",
        "LOCK_STATE",
        "MAP",
        "MIN_MEM_MIB",
        "ML_URL",
        "OVERRIDES",
        "OWNER_ID",
        "PASSWORD",
        "PASSWORD_FILE",
        "PASSWORD_HASH",
        "PAUSE_FILE",
        "PORT",
        "SESSION_SECRET",
        "SETUP_COMMAND",
        "SOURCES",
        "THREADS",
        "THUMBS",
        "THUMB_CACHE",
        "THUMB_CACHE_BYTES",
        "TRUSTED_PROXIES",
        "USER",
        "WEB",
    )
}


def settings_env(environ: Mapping[str, str], *, warn: bool = True) -> dict[str, str]:
    """A nonempty new setting wins. Drop old names so children cannot inherit a shadowed password."""
    env = dict(environ)
    used = []
    for old, new in _ALIASES.items():
        if old in env:
            value = env.pop(old)
            if not env.get(new):
                env[new] = value
                used.append(old)
    if warn and used:
        logging.getLogger(__name__).warning("Using older settings (now STARLIGHTBOX_*): %s", ", ".join(used))
    return env
