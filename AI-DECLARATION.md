---
version: "0.1.2"
level: auto
processes:
  design: pair
  implementation: auto
  testing: auto
  documentation: auto
  review: auto
  deployment: auto
---

This format is based on [AI-DECLARATION.md](https://ai-declaration.md/en/0.1.2).

## Notes

- AI agents, mostly Claude, wrote most of the code, the tests and the documentation.
- The maintainer decided what the app does and how it should look and behave, tried it, and chose between proposals. The
  technical design was worked out together with the agents.
- Every change was reviewed before it was merged, by another AI session than the one that wrote it. **No person has read all
  of the code.**
- The tests run on made-up data. The installation was tested with real, empty Immich servers, filled with made-up pictures or
  photos in the public domain.
- What limits the damage of a mistake: the app reads Immich's database with a user that cannot write, and its API key needs
  no right to change anything. [SECURITY.md](SECURITY.md) says how to take both away.

For places that use other words for these levels: design *Pair*, the other five *Generated*.
