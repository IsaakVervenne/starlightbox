# Contributing

Bug reports and small fixes are welcome. For something larger, please open an issue first, so nobody works for nothing.

The API and the web build read `APP_NAME` from `core/src/constellation_core/__init__.py`. The Python packages keep
their `constellation` names. The docs test checks the repository, image and demo addresses against `docs/names.toml`.

## Never put these in an issue, a pull request or a test

- photos, thumbnails, captions, people's names, places, file paths or photo ids from a real library;
- passwords, API keys, cookies, or your `starlightbox.env`;
- addresses of your own server or network. Use `192.0.2.1`, which belongs to nobody.

Tests run on made-up data in `fixtures/`. They never talk to Immich or to the internet.

## Running the checks

You need [uv](https://docs.astral.sh/uv/) and Node 22.

```bash
uv sync --all-packages
uv run ruff check . && uv run ruff format --check .
uv run pytest -q -n 4

cd web
npm ci
npm run check && npm test && npm run build
```

`npm run dev` in `web/` shows the app with 2,000 made-up photos and needs no server. To build the container:
`docker build -f deploy/Dockerfile --target one -t starlightbox .`

The scripts `deploy/test-*.py` start a real, empty Immich in Docker. They take minutes and several GB of memory, and are not
a part of the normal checks.

## Rules for a change

- **Read only.** Nothing may write to Immich: no SQL that changes something, and no API request that does.
  `core/src/constellation_core/immich.py` holds all the SQL. `setup-db` is the one exception, and only the person who owns
  the Immich runs it.
- **One account.** Every query keeps to the chosen Immich account. A photo of somebody else, or one that is hidden, locked or
  in the trash, never shows.
- **No requests to other sites** from the web page: no fonts, scripts or maps from elsewhere.
- **No private data in a log** or an error message.
- A test that fails without your change says more than one that only passes with it.
- Every text on the page is in `web/src/lib/i18n/en.js` and `nl.js`. Write the English one; say so when you cannot do the
  Dutch.
- When a command, a setting or a message changes, change it in `docs/` too. `tests/test_docs.py` finds the ones that do not exist.
  Text between “these quotes” in the docs is a text of the app, word for word.
- When a dependency changes, run `uv run python tools/third_party.py write` and commit `THIRD_PARTY.md`.
- When something changes for the people who use the app, add a line to `CHANGELOG.md`.

## Your own version

You may run a changed version. If other people use it over a network, the licence asks you to offer them its source code
([section 13](LICENSE)). Put the address in `repository.url` of `web/package.json`: the settings window then links to it.

## Licence

By sending a change you agree that it is published under [AGPL-3.0-only](LICENSE), like the rest. AI tools are fine when you
have read and tested the result yourself. Say so in the pull request.
