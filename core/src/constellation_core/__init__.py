"""constellation-core: the parts the builder and the API share. Light dependencies only, so the API stays small."""

APP_NAME = "Starlightbox"

#: The version of the whole app, and the only place it is written. The packages, the page (web/scripts/links.mjs), the
#: log and the image read it here. A release needs a heading for it in CHANGELOG.md too.
__version__ = "0.1.0"
