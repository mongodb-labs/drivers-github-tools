# Python Actions

Opinionated helper actions for Python CI and releases. See the
[top-level README](../README.md) for actions shared across all drivers.

## Setup

Puts Python, uv, and just on `PATH`, replacing the setup steps that Python driver
repos repeat in every CI job.

```yaml
- uses: mongodb-labs/drivers-github-tools/python/setup@v3
  with:
    python-version: "3.10"
```

Python comes from `actions/setup-python`, which is faster than having uv download
a managed interpreter. The action then exports `UV_PYTHON` as the requested
version, so the project's `pyproject.toml` and `.python-version` do not change
the choice, and `UV_PYTHON_PREFERENCE=only-system`, so uv never downloads an
interpreter of its own.

`UV_PYTHON` holds a version rather than an interpreter path. A path would also
outrank a virtual environment that the job activates later, so a job doing its
own `uv venv` would find `uv pip install` targeting the interpreter behind its
back.

The action runs no just recipes. A job that needs project dependencies runs its
own `just install` step after this one.

The action sets no resolution policy. A repo that wants to hold back newly
published packages configures `exclude-newer` in its own `pyproject.toml` or
`uv.toml`, or commits a `uv.lock`.

`enable-cache` defaults to `true` and is passed through to `astral-sh/setup-uv`.

`allow-prereleases` defaults to `true`, so a Python version with no stable release
resolves to the prerelease instead of failing. Set it to `"false"` for a job that
should fail instead of testing against a beta.

## Pre-Publish

Bump the version and create a new tag.  Verify the tag.
Push the commit and tag to the source branch unless `dry_run` is set.

```yaml
- name: Setup
  uses: mongodb-labs/drivers-github-tools/setup@v3
  with:
    ...

- uses: mongodb-labs/drivers-github-tools/python/pre-publish@v3
  with:
    version: ${{ inputs.version }}
    version_bump_script: ./.github/scripts/bump-version.sh
    dry_run: ${{ inputs.dry_run }}
```

## Post-publish

To be run after separately publishing the [Python package](https://github.com/pypa/gh-action-pypi-publish#trusted-publishing).
Handles follow-up tasks related to publishing Python packages, including
signing `dist` files and uploading report assets to S3.
It will also push the following (dev) version to the source branch.
It will create a draft GitHub release with auto-generated release notes and
attach the signature files.
The draft is published once the assets are attached; set `publish_release` to
`"false"` to leave it as a draft.
If `dry_run` is set, nothing will be pushed.

The jobs should look something like:

```yaml
publish:
  name: Upload release to PyPI
  runs-on: ubuntu-latest
  environment: release
  permissions:
    id-token: write
  steps:
    - name: Download all the dists
      uses: actions/download-artifact@v4
      with:
        name: all-dist-${{ github.run_id }}
        path: dist/
    - name: Publish package distributions to PyPI
      if: inputs.dry_run == 'false'
      uses: pypa/gh-action-pypi-publish@release/v1

post-publish:
  needs: [publish]
  name: Handle post-publish actions
  runs-on: ubuntu-latest
  environment: release
  permissions:
    id-token: write
    contents: write
    attestations: write
    security-events: write
  steps:
  - name: Setup
    uses: mongodb-labs/drivers-github-tools/setup@v3
    with:
      ...

  - uses: mongodb-labs/drivers-github-tools/python/post-publish@v3
    with:
      version: ${{ inputs.version }}
      following_version: ${{ inputs.following_version }}
      version_bump_script: ./.github/scripts/bump-version.sh
      product_name: winkerberos
      token: ${{ github.token }}
      dry_run: ${{ inputs.dry_run }}
```

Projects that pin uv with `[tool.uv] required-version` must run the setup action
(or otherwise put a compliant `uv` on `PATH`) before this action. Hatch bundles
its own uv and uses it to create its environments, and a bundled uv that violates
the pin makes the version bump fail.

## uv Lock Update

This action runs `uv lock --upgrade` and opens a pull request with the resulting
lock file changes. It maintains a single open pull request: a subsequent run
updates the existing one rather than opening a second.

The caller checks out the repository and puts `uv` on `PATH`.

```yaml
name: Update uv.lock

on:
  schedule:
    - cron: "0 7 * * 1"
  workflow_dispatch:

# Runs must serialize: two at once would force push the same branch and race on
# the pull request. Keep the group static rather than keying it on the ref.
concurrency:
  group: uv-lock-update
  cancel-in-progress: false

jobs:
  update-lock:
    runs-on: ubuntu-latest
    steps:
      - uses: actions/checkout@v7
        with:
          persist-credentials: false
      - uses: astral-sh/setup-uv@v8
      - uses: mongodb-labs/drivers-github-tools/python/uv-lock-update@v3
        with:
          app_id: ${{ vars.APP_ID }}
          private_key: ${{ secrets.APP_PRIVATE_KEY }}
```

`app_id` and `private_key` are required unless `dry_run` is true.

`base` defaults to the ref the workflow ran on, which is what a checkout with no
`ref` takes. If you check out a different ref, set `base` to match it, or the
pull request will contain every unrelated commit between the two branches.

Every label named in `labels` must already exist in the repository, because
GitHub rejects a pull request that asks for an unknown one.

Set `dry_run: true` to log the branch and pull request the action would have
created, without pushing or opening anything.

The action sets no resolution cutoff. A repo that wants to hold back newly
published packages configures `exclude-newer` in its own `pyproject.toml` or
`uv.toml`, exactly as for `python/setup`.

## Assign Greenerbuild

Assign a pull request or issue to the greenerbuild person. It is meant for pull
requests that need triage — those from outside contributors, and the automated
ones (Dependabot, a spec resync, `pre-commit-autoupdate`) — so each lands on the
greenerbuild person rather than nobody. Pull requests opened by the team itself are
left alone.

The rotation runs in Slack, in Tellspin. Tellspin has no API, and the Slack app
a direct API call would need is gated behind an IT ticket, so this reads the
rotation the self-serve way instead: Tellspin publishes it as a subscribable
iCal feed, and the action reads that.

**Setup**

1. In Slack, open the rotation, choose *View Calendar*, then *Enable iCal feed*,
   and copy the URL. It is protected only by secrecy — anyone with the URL can
   see the schedule — so keep it in a secret (`PYTHON_ICS_URL`).
2. Each rotation keeps its Slack-id to GitHub-login map in its team's
   directory, so it is shared by every repository that uses that rotation
   rather than repeated in each one. The Python greenerbuild map lives in
   [`python/assign-greenerbuild/github-map.json`](assign-greenerbuild/github-map.json)
   on `main`, beside this action, and the action fetches it at run time from
   the `github_map_url` the caller passes. A change to who is on rotation is
   then one commit here, rather than a release every caller would have to pick
   up. Each shift names its person by display name and Slack id; the id is the
   stable key:

   ```json
   {"U07KCKZQ08K": "aclark4life", "U03JU1P8Y5B": "sleepyStick"}
   ```

   The fetch reads the raw file from the public repository, so this relies on
   `drivers-github-tools` staying public. A repository can override the shared
   map by passing `github_map`.

The feed URL is an ordinary Actions secret. A scheduled run, unlike a Dependabot
pull request run, reads the Actions store.

**Why a schedule**

The pull requests this is for — forks and bots — are the ones an event-driven
run handles badly. A `pull_request` run for a fork gets a read-only token and
no secrets, and so does one for Dependabot. `pull_request_target` would give
them both, but runs with the base repository's secrets and write token on code
from the pull request's author, and zizmor flags it (`dangerous-triggers`).

A scheduled run needs neither. It runs the default branch's workflow with the
repository's secrets and a token the `permissions:` block can grant write
access to, never checks out a pull request, and only reads pull request
metadata through the API. So it works for forks and bots alike. The cost is
delay: a pull request waits for the next run. Run `sweep` mode on a schedule:

```yaml
name: Assign greenerbuild

on:
  schedule:
    # Cron is UTC: 12:17 is 7:17am US Eastern in winter, 8:17am in summer. An
    # off-the-hour minute avoids the busiest start times.
    - cron: "17 12 * * 1-5"
  workflow_dispatch:

permissions:
  contents: read
  pull-requests: write
  issues: write

jobs:
  assign:
    runs-on: ubuntu-latest
    steps:
      - uses: mongodb-labs/drivers-github-tools/python/assign-greenerbuild@v3
        with:
          mode: sweep
          ics_url: ${{ secrets.PYTHON_ICS_URL }}
          github_map_url: https://raw.githubusercontent.com/mongodb-labs/drivers-github-tools/main/python/assign-greenerbuild/github-map.json
```

A sweep assigns the person on greenerbuild when it runs to every open pull
request that is not a draft, has no assignee, was opened within `max_age_days`
(default 7, so the first run does not claim a backlog), and was not opened by the
team. A weekend run goes to the next person up, as below. Add a weekend to the
cron's day-of-week field (`*` rather than `1-5`) if a Friday-afternoon pull
request should not wait until Monday. Try it first with `dry_run: true` and
`workflow_dispatch`. A pull request that fails to assign does not stop the rest,
but fails the run at the end. Scheduled workflows stop after 60 days without
repository activity, and GitHub may start a run late.

Without `mode: sweep` the action assigns the single pull request or issue named
by the triggering event, for a caller that already has a trigger with the
secrets and token it needs, such as `pull_request` for same-repository pull
requests. It skips the team's own by `author_association`; sweep mode applies
the same list to the pulls API.

The action decides for itself whether a pull request is worth assigning: by
default it skips the team's own, using GitHub's `author_association`
(`MEMBER`, `OWNER`, and `COLLABORATOR` are the team). Outside contributors and
bots carry `CONTRIBUTOR`, `FIRST_TIME_CONTRIBUTOR`, `FIRST_TIMER`, or `NONE`,
and are assigned. The caller needs no `if:` — the rule lives here, in one
place. Override it per repo with `skip_associations`, a JSON list passed as a
quoted string, or pass `'[]'` to assign regardless of author:

```yaml
with:
  skip_associations: '[]'
```

Quote the value. Action inputs are strings, and an unquoted `[]` is a YAML list,
which GitHub Actions does not pass through as an input.

Set `dry_run: true` to log who would be assigned without assigning anyone.

A weekday no shift covers — a gap in the feed — means nobody is on greenerbuild, which
is reported and succeeds. The rotation runs Monday to Friday, so a weekend has
no shift of its own: a pull request that arrives over the weekend goes to the
next person up, whoever has the next shift to start, even if it starts after
Monday — a Monday holiday, say. Shifts are bare dates read in
US Eastern time. When a shift names somebody who is not in the map, the run
fails, so a misconfigured rotation shows up as a red run rather than a pull
request that silently goes unassigned. Anyone on greenerbuild who is in the map is
still assigned first. For the same reason, a shift date in any form other than
a bare `YYYYMMDD` date fails the run, in case Tellspin ever changes its export.
