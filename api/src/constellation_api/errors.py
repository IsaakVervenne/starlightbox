"""The error codes of docs/specs/api.md §2: one JSON shape, with a message the user may read, in English or Dutch.

Nothing from a request goes into an error: no UUID, no path, no version.
"""

from __future__ import annotations

from constellation_core import APP_NAME
from starlette.responses import JSONResponse

# code -> status. Only the codes this version can answer.
ERRORS: dict[str, int] = {
    "bad_request": 400,
    "bad_index": 400,
    "too_many_indices": 400,
    "bad_query": 400,
    "bad_k": 400,
    "bad_size": 400,
    "bad_version": 400,
    "unauthenticated": 401,
    "bad_origin": 403,
    "not_found": 404,
    "snapshot_gone": 404,
    "unknown_asset": 404,
    "asset_gone": 404,
    "method_not_allowed": 405,
    "sources_changed": 409,
    "too_large": 413,
    "bad_content_type": 415,
    "internal": 500,
    "immich_unavailable": 502,
    "no_snapshot": 503,
    "account_unknown": 503,
    "database_unavailable": 503,
    "model_unavailable": 503,
    "model_timeout": 503,
    "search_paused": 503,
    "search_not_allowed": 503,
    "search_switched_off": 503,
    "busy": 503,
    "sources_unwritable": 503,
}

# language -> code -> message, word for word api.md §2. The first language is for a browser that asks for none of them.
# The web app shows its own text for the code, because its language is a setting there; these are for the pages of
# pages.py and for whoever calls the API without it.
MESSAGES: dict[str, dict[str, str]] = {
    "en": {
        "bad_request": "This request is not valid. Reload the page and try again.",
        "bad_index": "One or more photos do not exist in this version. Reload the page.",
        "too_many_indices": "Too many photos requested at once (at most 256).",
        "bad_query": "Type a search of 1 to 200 characters.",
        "bad_k": "The number of results must be between 1 and 500.",
        "bad_size": "Unknown size. Use thumbnail or preview.",
        "bad_version": "The version number of this thumbnail is missing or wrong. Reload the page.",
        "unauthenticated": "Your session has expired. Sign in again.",
        "bad_origin": f"This request did not come from {APP_NAME} itself and was refused.",
        "not_found": "This page does not exist.",
        "snapshot_gone": "This version of the star map no longer exists. Reload the page.",
        "unknown_asset": "This photo is not in the star map. Reload the page.",
        "asset_gone": "This photo no longer exists in Immich.",
        "method_not_allowed": "This action is not possible here.",
        "sources_changed": "The sources were changed elsewhere in the meantime. Open them again and redo your changes.",
        "too_large": "This request is too large.",
        "bad_content_type": "This request has the wrong format. Reload the page.",
        "internal": f"Something went wrong in {APP_NAME}. Try again; if it keeps happening, check the API log.",
        "immich_unavailable": "Immich cannot be reached. Try again in a minute.",
        "no_snapshot": "The star map is being built for the first time. Try again in a few minutes.",
        "account_unknown": (
            f"{APP_NAME} has no star map to show for this Immich account, or it does not know which account to show. "
            "The API log says what to do."
        ),
        "database_unavailable": "The Immich database cannot be reached. Try again in a minute.",
        "model_unavailable": "The Immich search model cannot be reached. Try again in a minute.",
        "model_timeout": "The search model is still loading. Try again in half a minute.",
        "search_paused": "Search is paused for now. Try again later.",
        "search_not_allowed": (
            f"Immich does not let {APP_NAME} search. Check its API key in Immich: it needs the permission asset.read."
        ),
        "search_switched_off": (
            "Smart search is switched off in Immich. An administrator can switch it on in Immich's machine learning "
            "settings."
        ),
        "busy": f"{APP_NAME} is busy. Try again in a moment.",
        "sources_unwritable": (
            "The sources could not be saved; the previous choice still applies. "
            "If it keeps happening, check the API log."
        ),
    },
    "nl": {
        "bad_request": "Dit verzoek klopt niet. Herlaad de pagina en probeer het opnieuw.",
        "bad_index": "Een of meer foto's bestaan niet in deze versie. Herlaad de pagina.",
        "too_many_indices": "Te veel foto's in één keer gevraagd (maximaal 256).",
        "bad_query": "Typ een zoekterm van 1 tot 200 tekens.",
        "bad_k": "Het aantal resultaten moet tussen 1 en 500 liggen.",
        "bad_size": "Onbekend formaat. Gebruik thumbnail of preview.",
        "bad_version": "Het versienummer van deze miniatuur ontbreekt of klopt niet. Herlaad de pagina.",
        "unauthenticated": "Je sessie is verlopen. Log opnieuw in.",
        "bad_origin": f"Dit verzoek komt niet van {APP_NAME} zelf en is geweigerd.",
        "not_found": "Deze pagina bestaat niet.",
        "snapshot_gone": "Deze versie van de sterrenkaart bestaat niet meer. Herlaad de pagina.",
        "unknown_asset": "Deze foto staat niet in de sterrenkaart. Herlaad de pagina.",
        "asset_gone": "Deze foto bestaat niet meer in Immich.",
        "method_not_allowed": "Deze actie kan hier niet.",
        "sources_changed": "De bronnen zijn intussen ergens anders gewijzigd. Open ze opnieuw en kies nog eens.",
        "too_large": "Dit verzoek is te groot.",
        "bad_content_type": "Dit verzoek heeft een verkeerd formaat. Herlaad de pagina.",
        "internal": f"Er ging iets mis in {APP_NAME}. Probeer het opnieuw; blijft het, kijk in de log van de API.",
        "immich_unavailable": "Immich is niet bereikbaar. Probeer het over een minuut opnieuw.",
        "no_snapshot": "De sterrenkaart wordt nog voor het eerst gebouwd. Probeer het over een paar minuten opnieuw.",
        "account_unknown": (
            f"{APP_NAME} heeft geen sterrenkaart om te tonen voor dit Immich-account, of weet niet welk account. "
            "In de log van de API staat wat je kunt doen."
        ),
        "database_unavailable": "De database van Immich is niet bereikbaar. Probeer het over een minuut opnieuw.",
        "model_unavailable": "Het zoekmodel van Immich is niet bereikbaar. Probeer het over een minuut opnieuw.",
        "model_timeout": "Het zoekmodel laadt nog. Probeer het over een halve minuut opnieuw.",
        "search_paused": "Zoeken is even gepauzeerd. Probeer het later opnieuw.",
        "search_not_allowed": (
            f"Immich laat {APP_NAME} niet zoeken. "
            "Kijk in Immich de API-sleutel na: die heeft het recht asset.read nodig."
        ),
        "search_switched_off": (
            "Slim zoeken staat uit in Immich. Een beheerder kan het aanzetten in de instellingen voor machine learning "
            "van Immich."
        ),
        "busy": f"{APP_NAME} is even druk. Probeer het zo meteen opnieuw.",
        "sources_unwritable": (
            "De bronnen konden niet bewaard worden; de vorige keuze blijft gelden. "
            "Blijft het, kijk in de log van de API."
        ),
    },
}
DEFAULT_LANGUAGE = next(iter(MESSAGES))


def language_of(accept_language: str | None) -> str:
    """The language to answer in: the first of ``Accept-Language``, by its weights, that there are messages for."""
    asked: list[tuple[float, str]] = []
    for part in (accept_language or "").split(","):
        tag, _, parameter = part.strip().partition(";")
        weight = 1.0
        if parameter:
            name, _, value = parameter.strip().partition("=")
            try:
                weight = float(value) if name.strip() == "q" else 0.0
            except ValueError:
                weight = 0.0
        # Only the part before the hyphen counts, as in the web app: nl-NL and en-GB drop their region tag.
        code = tag.strip().lower().partition("-")[0]
        if code in MESSAGES and weight > 0:
            asked.append((weight, code))
    # max() keeps the first of equal weights, which is the order the browser gives.
    return max(asked, key=lambda pair: pair[0])[1] if asked else DEFAULT_LANGUAGE


# api.md: the wait that always goes with a code, in seconds.
RETRY_AFTER = {
    "immich_unavailable": 30,
    "no_snapshot": 60,
    "account_unknown": 60,
    "database_unavailable": 30,
    "model_unavailable": 60,
    "model_timeout": 30,
    "search_paused": 30,
    "busy": 5,
}


class ApiError(Exception):
    """Raised anywhere in a request; the app answers with the JSON of ``code``."""

    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


def error_headers(code: str) -> dict[str, str]:
    headers = {"Cache-Control": "no-store"}
    if code in RETRY_AFTER:
        headers["Retry-After"] = str(RETRY_AFTER[code])
    return headers


def error_response(code: str, language: str = DEFAULT_LANGUAGE) -> JSONResponse:
    message = MESSAGES[language][code]
    return JSONResponse({"error": {"code": code, "message": message}}, ERRORS[code], error_headers(code))
