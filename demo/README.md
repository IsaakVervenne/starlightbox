# The demo

A map of about 2,500 pictures in the public domain, as a website of plain files: no server, no login, no Immich. It is
for people who want to look before they install. The pictures in the README of the project are made from it too, so none
of them shows somebody's own photos.

## What is in it

[`pictures.tsv`](pictures.tsv) lists every picture with its title, author, licence, page and address. All of them are
CC0. They come from [Wikimedia Commons](https://commons.wikimedia.org) and from the
[open access collection](https://www.metmuseum.org/about-the-met/policies-and-documents/open-access) of The Met. The
photos from Commons keep their own date, place and camera. The objects of The Met have none of these, so they got a
made-up visit to the museum.

[`rejected.txt`](rejected.txt) lists what somebody took out after looking at it: people who could be recognised, and
what does not belong in a demo. [`find.py`](find.py) makes a new list and leaves those out.

To take one more out: move its file name from `pictures.tsv` to `rejected.txt` and run `make.py site` again. The library
does not have to be made again.

## Make it again

You need Docker, `uv`, Node 22, 8 GB of free memory and 2 GB of disk. Run everything from the root of the repository.
The folder can be anywhere outside it.

```bash
docker build -f deploy/Dockerfile --target one -t starlightbox-demo .
(cd web && npm ci)
uv sync --all-packages

uv run python demo/make.py pictures ~/.cache/starlightbox-demo    # about 550 MB; run it again if it stops
uv run python demo/make.py library ~/.cache/starlightbox-demo     # Immich and our container
uv run python demo/make.py site ~/.cache/starlightbox-demo        # the website, in the folder "site"
```

`library` starts a real Immich v4.0.1 with its own project name and free ports on 127.0.0.1, uploads the pictures, waits
for the map, and writes down what the app's own API answers. Then it removes the containers and volumes. The ids and the
layout differ from run to run; the pictures do not.

To look at it: `python3 -m http.server --directory ~/.cache/starlightbox-demo/site`.

## What works without a server

| Part | How |
|---|---|
| Map, four arrangements, filters, settings | As in the app: they run in the browser |
| Photos | One small and one larger file per picture |
| Similar photos | Written down for every picture |
| Search in titles | As in the app |
| Search by meaning | Only for the lines of [`searches.txt`](searches.txt), from a list at the bottom. The page says so |
| Open in Immich, sources, sign out | Not there |

The app is built with `vite build --mode demo`. That puts another module in the place of two of them
(`web/vite.config.js`, `staticDemo`); no other file knows about the demo.

Any static host will do, also in a subfolder. The page asks for nothing from another site, and a rule in it
(Content-Security-Policy) makes the browser refuse that.
