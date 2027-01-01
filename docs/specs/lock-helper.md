# The pause file (v1)

A *pause file* is optional. While it says `held`, Starlightbox starts no build, stops a running cell fill and answers
no search by meaning; similar photos and the map go on. Use one when another program on the same machine sometimes needs
the memory or the GPU, for example a batch job that uses the GPU.

| `STARLIGHTBOX_PAUSE_FILE` | What happens |
|---|---|
| not set | check the older variable and the default folder below. With neither present, there is no pause |
| an absolute path | strict: only a well-formed, fresh `free` counts as `free` (§4). Missing, stale or unreadable means paused |
| empty, or a relative path | a configuration error: the builder ends with exit code 2 and the API does not start |

- Set the same path for the builder and the API. Any program may write the file, in the format of §2, at least every
  few seconds.
- `STARLIGHTBOX_LOCK_STATE` is the older name and keeps working. Two names with two different paths are a
  configuration error.
- So is a variable whose name looks like a misspelt one of these two (`STARLIGHTBOX_PAUSE_FLIE`,
  `STARLIGHTBOX_PAUSE_PATH`). *Why:* somebody who sets a pause file counts on it, and "no pause" would come without a
  word.
- With neither set, the reader checks for `/run/constellation`. Even a broken symlink or an inaccessible entry counts
  as configured, with `lock-state` in it. *Why:*
  that path was the default once, and an older installation can mount the folder without naming the file in a variable.
  It would otherwise build while the other program works, without a word. The images do not have that folder. Always
  name the file: without the name, a mount that is lost means "no pause file", and with it, "paused".

The code that reads it is `core/src/constellation_core/lockstate.py`. This file is the contract: a change to it is a PR
that changes this file first.

## 1. Why a file, and not a lock

Programs that share a GPU often agree on a lock file. Starlightbox does not touch such a lock itself, for two reasons.

- **Even a test takes it.** A program that tries the lock without waiting gives up when it is held. A test lock held for
  an instant can therefore make it skip its turn.
- **A container does not see it.** Linux lists in `/proc/locks` only the locks whose holder is visible in the reader's
  PID namespace. A container with its own PID namespace sees none of the host's locks and would treat the lock as always
  free.

So the program that needs the machine, or a small helper next to it on the host, writes `held` or `free` to a file that
the containers can read.

## 2. The state file

| Property | Value |
|---|---|
| Content | compact JSON `{"state":"held","at":1800000000}`: `state` is `held` or `free`, `at` is the write time in whole Unix seconds (an integer). Nothing else |
| Period | write it every second or so, whether or not the state changed |
| Write | atomic: a temporary file in the same folder, then `rename` over the old file. A reader sees the old content or the new content, never a partial file |
| Mode | `0644`, so the ordinary users in the containers can read it |

`at` changes on every write even when `state` does not. That is how a reader tells a live writer from a stopped one.

## 3. Advice for a writer that watches a lock

- Read the state from the host's `/proc/locks`, and find the lock file with `stat`. Never `open`, `flock` or
  `fcntl`-lock it (§1). A line there with the file's `MAJOR:MINOR:INODE`, without `->`, means that some process holds
  it.
- A lock file that does not exist is `free`: nobody can hold it. When the state cannot be known, write `held`.
- On btrfs, `stat` can return a different device number than the one `/proc/locks` prints. A lock file on a tmpfs such
  as `/run` does not have that problem.

## 4. The reader rule

`read_lock_state(path, now=None)` returns `free` only for a well-formed, fresh `free` state. Everything else counts
as `held`:

- the file is missing or cannot be read;
- the file is larger than 4 KiB, is not valid JSON, or is not a JSON object;
- `state` is anything other than `free` (`held`, an unknown word, missing);
- `at` is not an integer (a float, a string, `true`, `null`, missing);
- `at` is more than 5 s older or more than 5 s newer than `now`.

With one write per second a healthy file is at most about 2 s old: one period, plus the truncation of `at` to whole
seconds. The 5 s margin leaves room for a slow write. A clock step of more than 5 s makes the state `held` until the
next write.

The rule makes a stopped writer safe. Its last file goes stale after 5 s, so the builder skips and the API pauses
search; neither runs against a state it cannot see. For up to 5 s after the writer stops, a reader still trusts its
last `free`.

## 5. The mount

Give the containers the **folder** of the file, read-only, for example `/run/constellation:/run/constellation:ro`, never
the file. *Why:* the atomic `rename` replaces the file's inode, and a single-file bind mount keeps pointing at the old
inode. The container would then read the same stale content forever.

The folder itself must outlive restarts of the writer. A bind mount also pins the folder's inode, so a folder that is
deleted and created again stays invisible to running containers. Create it once, for example with `tmpfiles.d`, or keep
systemd from removing it (`RuntimeDirectoryPreserve=yes`).

## 6. Who reads it

| Reader | Rule |
|---|---|
| Builder | Checks before a build, then checks memory (§7). A pause skips the run with exit code 0. A pause during a build stops new word searches for names and interrupts [cell filling](cell-cache.md#5-filling-the-cache). The map can still be published. |
| API | Waits up to 5 s before a search and checks again without waiting before each model or smart search request. A failed check gives `503 search_paused` with `Retry-After: 30` ([api.md §10.2](api.md#102-get-apisearch) and [§10.4](api.md#104-get-apisearch-through-immichs-own-api)). |

## 7. The minimum of free memory

The builder starts only when `MemAvailable` is at least `STARLIGHTBOX_MIN_MEM_MIB`, in MiB, else a default by the
number of photos in the current snapshot (exact copies included):

| Photos | Default |
|---|---|
| up to 10,000 | 2 GiB |
| up to 20,000 | 3 GiB |
| up to 75,000 | 4 GiB |
| each further 25,000 | 1 GiB more |

The first build does not know the number yet and asks for the lowest minimum. When a build has read its photos and they
need a higher minimum than the one checked (the first build, or source rules that let in many more photos), it checks
again. A `low_memory` note from that second check keeps the `since` of the note before it.

`MemAvailable` is the host's. A memory limit of the container (cgroup v1 or v2) under the minimum is `low_memory` too:
the kernel would kill such a build halfway. Raise the limit, or set `STARLIGHTBOX_MIN_MEM_MIB` lower.

## 8. Why no build can start: `<data>/state/blocked.json`

The builder writes this file when it skips a run. The page that waits for the first map says so with it
([api.md §16](api.md#16-get-apiprogress)). It holds no private data.

```json
{"format": 1, "reason": "paused", "since": "2026-12-26T10:00:00Z"}
```

| Field | Value |
|---|---|
| `format` | `1`. A reader ignores the file when it is anything else |
| `reason` | `paused`: a pause file is configured and does not say `free`. `low_memory`: `MemAvailable` is under the minimum, or unreadable (§7) |
| `since` | UTC, whole seconds: the first skipped run with this reason |

- Written once per reason, atomically, mode `0644`. A later skip for the same reason leaves the file alone; another
  reason replaces it.
- Deleted when a build starts, and again when one ends well. No file means nothing is known to be in the way.
- "Another build is running" is not in here: then a build does run. Nor is a failed build, or a cell fill that stops
  halfway: its snapshot is published.
- A file that cannot be written or deleted gives a warning in the log and never changes the exit code.
- A scheduler on the host that does its own checks and then starts no builder container leaves no note here.
