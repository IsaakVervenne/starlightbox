# Making a release

For the person who looks after this repository. A release is a tag. GitHub builds the image for ordinary computers
(amd64) and for ARM (arm64, such as a Raspberry Pi), tests both next to a real Immich, checks the saved OCI files, and
waits for your approval before publishing to the registry. Only the owner of the personal repository can start or rerun
the workflow.

## Before the first push

Check the author e-mail, committer e-mail and time zone of every commit before pushing to a public repository. Use your
GitHub noreply address (`ID+USERNAME@users.noreply.github.com`) and UTC (`TZ=UTC`) so commits do not expose a personal
address or local time zone:

```bash
git log --format='%h %an <%ae> %ad | %cn <%ce> %cd' --date=iso
```

## Once: the settings of the repository

Do these before the first tag. The workflow's `check` job reads the `release` environment with `actions: read` and stops
if the environment is missing, the owner is absent from the required reviewers, or GitHub reports that admins can
bypass approval. Before signing in to GHCR, the workflow checks the owner's approval in the run's review history.

1. **Settings → Environments → New environment**, named `release`:
   - *Required reviewers*: you. Leave *Prevent self-review* off, or you cannot approve your own release.
   - *Allow administrators to bypass* off.
   - *Deployment branches and tags*: selected, with one rule for tags: `v*`.
   - You can also verify the environment from your own terminal (and prove it if a workflow token cannot read it on your
     plan):

     ```bash
     gh api repos/OWNER/starlightbox/environments/release \
       --jq '{name, can_admins_bypass, reviewers: [.protection_rules[] | select(.type == "required_reviewers") | .reviewers[].reviewer.login]}'
     ```

     Check that `reviewers` contains your login. If `can_admins_bypass` is missing or null, check the switch in
     Settings. If the workflow cannot read the environment, publication stops.
2. **Settings → Rules → Rulesets**:
   - restrict creation of tags `v*` to the repository administrator. Keep that role for yourself.
   - use a separate rule for tags `v*` that forbids updates and deletions with no bypass.
   - the branch `main`: changes only through a pull request, with the checks `python`, `web` and `workflows`. Do not
     require the checks of the workflow *Immich*: they only run when a change touches the server, the builder or
     `deploy/`, and a required check that never starts blocks the pull request.
3. **Settings → Actions → General**:
   - *Workflow permissions*: read only. The jobs that write ask for it themselves;
   - *Allow GitHub Actions to create and approve pull requests*: off;
   - *Approval for running fork pull request workflows*: at least for everybody who is new here;
   - *Require actions to be pinned to a full-length commit SHA*: on.
4. **Settings → Advanced Security**: private vulnerability reporting, Dependabot alerts and security updates, secret
   scanning with push protection.

## First release

A new container package on GHCR starts **private**. Follow this order so nobody sees a public release while the image is
still private:

1. Apply the repository settings above. If your GitHub plan supports environment protection rules on private
   repositories, keep the repository private until step 6.
2. Check commit e-mails and time zones, push `main`, and run **Actions → Release → Run workflow** (`workflow_dispatch`).
   It checks the `release` environment, builds both architectures, tests them next to Immich, checks the OCI layout and
   attestations, and publishes nothing.
3. Tag `v0.1.0` on `main`, push the tag, and approve `release` when both builds pass.
4. The workflow pushes the image and creates a **draft**. GHCR refuses to look up a package that does not exist yet. The
   workflow accepts exactly that answer, and only while the repository has no release and no draft.
5. Open the package `starlightbox` under your profile, go to *Package settings*, verify that it is connected to this
   repository, and change its visibility to **Public**. Prove that anyone can read it without signing in:

   ```bash
   DOCKER_CONFIG=$(mktemp -d) docker buildx imagetools inspect ghcr.io/OWNER/starlightbox:0.1.0
   ```

6. Compare the digest with the draft notes and check that both installation files are attached. If the repository is
   still private, make it public now. Then open the draft release `v0.1.0` and click **Publish release**.

Later releases verify the image digest anonymously before publishing the GitHub release. If verification fails,
the image may already be available. Follow the recovery steps below.

## Each release

1. In a pull request:
   - the new version in `core/src/constellation_core/__init__.py`. That is the only place; the page, the log, the packages
     and the image take it from there;
   - in `CHANGELOG.md` a heading `## 0.2.0 (2027-03-01)` with the date and what changed for the people who use the app.
     That text becomes the notes of the release.
   - from 0.1 to 0.2, or to 1.0: also `tag` in `docs/names.toml`. People install that tag, and it never moves on to a new
     series by itself. The tests then name every other file to change.
2. Merge it, and look at the last nightly run of the workflow *Immich*.
3. Optional: **Actions → Release → Run workflow** on `main`. It checks the `release` environment, builds and tests both
   images, checks their OCI layouts, and publishes nothing.
4. Make the tag on `main`:

   ```bash
   git switch main && git pull
   python3 tools/release.py check v0.2.0
   git tag v0.2.0 && git push origin v0.2.0
   ```

5. The workflow *Release* refuses a tag that is not the version in the code, a heading without a date, a commit that is not
   on `main`, an unguarded `release` environment, and a version that was released before. Then it builds and tests, which
   takes some time.
6. When both tests pass, GitHub asks you to approve `release`. Look at the log, and approve within 7 days: the tested images
   are kept no longer.

What people get: the image `0.2.0`, `0.2` and `latest`, each for both kinds of computer, and a release with the notes and the
two files of the installation (`docker-compose.override.yml` and `starlightbox.env.example`) as they were at the tag. A fix
of an older version (0.1.4 after 0.2.0) takes `0.1` but not `latest`.

## When something goes wrong

- Before approval, the tag and build artifacts are visible. If a test fails, the registry stays unchanged.
- If publication stops halfway, check the release page for a draft left by an interrupted file upload. Remove only
  that unfinished draft, keeping the tag. Rerun just `publish` while the artifacts are available. It checks the registry
  again and refuses to replace an existing version with a different digest. The tags can appear one at a time.
- **After it**: make a new version with the fix. Do not replace or delete an image: somebody may run it already.

## What stands behind an image

- It is built from the tagged commit on a machine of GitHub, by a workflow that is in this repository. All actions and base
  images are named by their digest.
- What was tested is what is published: the image is stored as files after the test, and those files are sent. Their
  digests are compared.
- Each platform has a list of contents (SBOM) and build provenance. GitHub signs a separate attestation for the
  combined image index. To check both, run

  ```bash
  gh attestation verify oci://ghcr.io/OWNER/starlightbox:0.2.0 --repo OWNER/starlightbox
  docker buildx imagetools inspect ghcr.io/OWNER/starlightbox:0.2.0 --format '{{ json .SBOM }}'
  ```

- `LICENSE`, `NOTICE` and `THIRD_PARTY.md` are in it, in `/app/licences`, and Debian package licences are in
  `/usr/share/doc/<package>/copyright`.

## The nightly test

Each night the workflow *Immich* installs the app next to Immich's oldest supported release (v3.3.4) and its newest
release. When that fails, it opens one issue, and it closes that issue on the first night that passes. GitHub stops
nightly runs in a repository without any activity for 60 days; it sends a mail, and one click starts them again.
