# 0010 — The builder may send one read-only search to Immich, to name constellations

Status: accepted
Date: 2026-12-27
Adds an exception to the read-only Immich limit in [`AGENTS.md`](../../AGENTS.md)

## Context

Constellations get their names from photo captions. Most people who run Immich
have none, and their map would show only "Constellation 12". So the builder needs another way to know what a
photo shows. Immich knows: it has an embedding of every photo and a model that puts a text in the same space. Its smart
search uses both, but it is a `POST`, and the builder was allowed to send only `GET` to the Immich server.

## Decision

1. **The builder may send `POST /api/search/smart`, and no other request that is not a `GET`.** The body holds one word
   of our own list and a number of results. It is a search: Immich computes the vector of the word and reads its index.
2. **An allow-list in the client.** `words.ALLOWED` holds that one method and path. The one function that sends checks
   it. A test looks for any other module of the builder that can write.
3. **Only when it is needed and wanted:** an API key with `asset.read` is configured for the builder, and there is a
   constellation that captions do not name. Each word goes once, three at a time, and the results are kept: an unchanged
   library sends nothing.
4. **No answer is no problem.** Without a key, without the permission, during a pause or when Immich is away,
   constellations get facts (person, place, period), and the log says so in one line. The next build asks again.
5. **The word list is ours** (`wordlist.py`, 455 words). The search always gives an answer, also when nothing in the
   library fits, so a word can end up on photos of somebody's family. Words that would hurt there are left out: no
   monkeys or pigs, nothing on bodies, belief, origin or illness, no hospital or funeral.

## Alternatives rejected, and why

- **`POST /predict` of Immich's machine learning container.** One request per word and all the arithmetic at our side,
  with real distances. But it is an undocumented endpoint, it needs a second address and the name of the model, and that
  name is in `system_metadata`, next to SMTP and OAuth secrets. We do not ask for access to that.
- **A model of our own in the builder.** 1 to 4 GB of memory and a large download, and only right when it is the same
  model as Immich's.
- **A language model that writes captions.** Needs a GPU, or a lot of time on the processor.
- **Facts only.** Always true and never a request, but "June 2019" does not say what a constellation is about. It stays
  as the last method.
- **A public word list.** Brings a licence question, and thousands of words nobody would use as a name.

## Consequences

- Somebody without captions gets names by adding one permission, `asset.read`, to the key. That permission also lets
  the key read all details of the account's photos, which the database role can do already.
- Each first build and each refit of a changed library costs Immich 455 searches. Immich must compute the text model for
  each word, on the processor for most people.
- The names are English, because the list is. Another language needs its own list.
- The search returns no scores, so "nothing fits" cannot be seen: a subject that is not in the list can get the name of
  something that looks like it.
- Whoever adds another request to the Immich server from the builder must change the allow-list, `AGENTS.md` and this
  decision, not only the code.
