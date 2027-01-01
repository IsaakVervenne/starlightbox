# 0007 — Ids keep Jaccard ≥ 0.5; names and overrides also carry at Jaccard ≥ 0.3

Status: accepted
Date: 2026-12-20

## Context

A refit relabels every cluster. Matching gives a new cluster the id of the old constellation it overlaps at Jaccard ≥
0.5, one to one; every other cluster gets a fresh id. The override file ([overrides.md](../specs/overrides.md)) and the
builder's names are keyed by that id. A constellation that gets a fresh id therefore loses its name and its override (a
better name, `dim` or `hide`).

With `init=`, a refit can still lose a noticeable share of ids at Jaccard ≥ 0.5: often because a constellation lost or
gained a fringe of stars, not because it became something else. Lowering the threshold to Jaccard ≥ 0.3 for carrying
names and overrides recovers a meaningful fraction of those lost pairs.

Checking extra pairs in the 0.3–0.5 band against a pre-fixed similarity rule (shared top c-TF-IDF terms and a centroid
clearly closer than the nearest other constellation) shows that most of them represent the same constellation and stay
close on the 2D map, while a small minority do not. Because of that false-positive risk, ids themselves stay at 0.5.

## Decision

1. **Ids keep Jaccard ≥ 0.5.** Nothing about id assignment changes: the same pairs keep their ids, fresh ids are
   issued in the same order, and an id that lost its match is never issued again.
2. **After the 0.5 matching**, the old ids that were not kept and the new clusters with a fresh id pair up one to one
   at **Jaccard ≥ 0.3**: `10 * overlap >= 3 * union`, in integers, so 0.3 is exact. Same rules as for 0.5: Jaccard over
   the stars both fits share, noise in the union, highest Jaccard first, ties to the lower old id, then to the new
   cluster first in fresh-id order.
3. **Such a fresh id inherits** the old id's builder name (it is not renamed) and its override entry. Its own key
   (`k:<fresh id>`) stays the constellation's key, and an entry under it wins over an inherited one.
4. **The builder remembers the inheritance.** Each id's predecessors (older ids, nearest first) are saved with the fit's
   assignment. A later build finds the old entry without an edit to the file, also after several refits. One whole
   entry applies, never fields from two.
5. **Counts only in the logs**: how many fresh ids inherited per refit, how many entries applied through an older id
   per build, how many entries no constellation uses.

## Alternatives rejected, and why

- **Lower the id threshold to 0.3.** It would keep more ids, but an id is a promise that the constellation is the same,
  and the web app and later features (links, history) rely on that.
- **Inherit without a one-to-one rule.** When a constellation splits into two fresh parts, both would take its
  override; when two lost constellations overlap one fresh cluster, it would have two candidate entries. One to one,
  highest Jaccard first, is the same rule as for ids and gives one answer.
- **Re-key the override file automatically.** The builder never writes the file (overrides.md §1): somebody edits it by
  hand, and a write by the builder could lose those edits. Saving the predecessors with the fit leaves the file alone.
- **Carry only overrides, not names.** Most fresh clusters in the 0.3–0.5 band otherwise get a slightly different
  generated name. A constellation that stays the same to a person should not change its name only because a fringe moved.
- **A threshold below 0.3.** Pairs in the 0.2–0.3 band are too few and too uncertain to rely on.

## Consequences

- Fewer names and overrides are lost per refit than with 0.5 alone.
- A minority of carried pairs may not be the same constellation, in which case an old name or mute can appear on a new
  constellation. An entry under the new key fixes it, because that always wins. The build log counts the carries.
- `assignment.npz` gains a `predecessors` entry. An assignment saved before has none and loads with none.
- An entry under an old key can stay in use for a long time through a chain of carries. The orphan count tells which
  entries no constellation uses any more; a shadowed old key counts there.
- Not measured: a look at the photos, real overrides, and how often chains occur.
