# drivers-github-tools

> [!IMPORTANT]
> This Repository is NOT a supported MongoDB product

This repository contains GitHub Actions that are common to drivers.

See the [How To: Set up Secure Release Process using GitHub Action](https://wiki.corp.mongodb.com/spaces/DRIVERS/pages/427464463/How+To+Set+up+Secure+Release+Process+using+GitHub+Actions) internal wiki for guidance.

## Working on Actions

Many of the actions in this repo depend on one another. Internal action-to-action
references use GitHub Actions' `$/` self-repository syntax (e.g. `uses: $/setup`),
which resolves to the repository and ref of the file containing the reference:
this repo, at the exact commit running, for anything that executes here. No
version pin or checkout is needed. Use `$/` for any new internal reference
instead of a pinned `mongodb-labs/drivers-github-tools/...@v3` reference.

The one exception is `node/release_template.yml`: it's a template that
`node/generate_release.mjs` renders into Node.js driver repos as their own
release workflow, so `$/` there would resolve to the driver repo instead of
this one. It must keep pinned `owner/repo/path@vX` references.

## Consuming Actions

It is recommended that you use Dependabot and use an explicit reference when
using these actions.  This will allow Dependabot to update to a more recent sha
and allow you to accept updates to the actions as needed.

Because `$/` resolves relative to the pinned ref (see "Working on Actions"
above), pinning an old sha of a top-level action also freezes the sub-actions
it calls internally at that same point, rather than always picking up their
latest tagged version. For example, pinning `full-report` to an old sha means
it also calls that old sha's `sbom`, `authorized-pub`, `code-scanning-export`,
and `compliance-report`. Bump your pin to pick up sub-action updates too.

> [!NOTE]
> Through `v3`, this repo maintains floating major-version tags (e.g. `v3`) that move to the
> latest commit on `main`. Starting with `v4`, releases only get immutable `vX.Y.Z` tags; there
> is no floating `v4` tag. Pin to an exact `vX.Y.Z` tag (or its resolved commit SHA) once you
> move to `v4`.

Example `dependabot.yml`:

```yaml
version: 2
updates:
  - package-ecosystem: "github-actions"
    directory: "/"
    schedule:
      interval: "weekly"
    groups:
      actions:
        patterns:
          - "*"
```

Example usage with references:

```yaml
- name: secure-checkout
  uses: mongodb-labs/drivers-github-tools/secure-checkout@40b8ff3c0decd1388587fcc3d0a36d4818a054a6  # v2
  with:
    app_id: ${{ vars.APP_ID }}
    private_key: ${{ secrets.APP_PRIVATE_KEY }}
```

## Basic Actions

### Secure Checkout

This action will perform a checkout with the GitHub App credentials.

```yaml
- name: secure-checkout
  uses: mongodb-labs/drivers-github-tools/secure-checkout@v3
  with:
    app_id: ${{ vars.APP_ID }}
    private_key: ${{ secrets.APP_PRIVATE_KEY }}
```

By default it will use the current `${{github.ref}}` if the `ref` parameter is
not given.  It will write the secure global variable `GH_TOKEN` that can be
used with the `gh` cli.

### Setup

There is a common setup action that is meant to be run before all
other actions.  It handles fetching secrets from AWS Secrets Manager,
signing into ECR, setting up Garasign credentials, and
setting up environment variables used in other actions.
The action requires `id-token: write` permissions.

```yaml
- name: setup
  uses: mongodb-labs/drivers-github-tools/setup@v3
  with:
    aws_role_arn: ${{ secrets.AWS_ROLE_ARN }}
    aws_region_name: ${{ vars.AWS_REGION_NAME }}
    aws_secret_id: ${{ secrets.AWS_SECRET_ID }}
```

> [!Note]
> You *must* use the `actions/checkout` action prior to calling the `setup` action,
> Since the `setup` action sets up git config that would be overridden by the
> `actions/checkout action`
>
> The following keys MUST be defined in the ``AWS_SECRET_ID`` vault:
> `garasign-username`, `garasign-password`, `gpg-key-id`.
> If uploading to an S3 bucket, also define `release-assets-bucket`.

## Signing tools

These actions are used to sign artifacts using the team's GPG key.

### git-sign

Use this action to create signed git artifacts:

```yaml
- name: Setup
  uses: mongodb-labs/drivers-github-tools/setup@v3
  with:
    ...

- name: Create signed commit
  uses: mongodb-labs/drivers-github-tools/git-sign@v3
  with:
    command: "git commit -m 'Commit' -s --gpg-sign=${{ env.GPG_KEY_ID }}"

- name: Create signed tag
  uses: mongodb-labs/drivers-github-tools/git-sign@v3
  with:
    command: "git tag -m 'Tag' -s --local-user=${{ env.GPG_KEY_ID }} -a <tag>"
```

### bump-version

This is a convenience action to bump the version, create a signed commit, and
push the commit unless `push_commit` is disabled.  You can override the commit message
format if desired.  The version bump script should accept a new version as
an argument and update the version accordingly.

```yaml
- name: Bump version
  uses: mongodb-labs/drivers-github-tools/bump-version@v3
  with:
    version: ${{ inputs.version }}
    version_bump_script: "bash ./my-bump-version-script.sh"
```

### tag-version

This is a convenience action to create a signed tag, optionally verify the tag,
and push the tag unless `push_tag` is disabled.  You can override the tag format and the
tag message format if desired.

```yaml
- name: Tag version
  uses: mongodb-labs/drivers-github-tools/tag-version@v3
  with:
    version: ${{ inputs.version }}
```

### gpg-sign

This action is used to create detached signatures for files:

```yaml
- name: Setup
  uses: mongodb-labs/drivers-github-tools/setup@v3
  with:
    ...

- name: Create detached signature
  uses: mongodb-labs/drivers-github-tools/gpg-sign@v3
  with:
    filenames: somefile.ext
```

The action will create a signature file `somefile.ext.sig` in the working
directory.

You can also supply a glob pattern to sign a group of files:

```yaml
- name: Setup
  uses: mongodb-labs/drivers-github-tools/setup@v3
  with:
    ...

- name: Create detached signature
  uses: mongodb-labs/drivers-github-tools/garasign/gpg-sign@v1
  with:
    filenames: dist/*
```

## Reporting tools

The following tools are meant to aid in generating Software Security Development Lifecycle
reports associated with a product release.

### Authorized Publication

This action will create a record of authorized publication on distribution channels.
It will create the file `$S3_ASSETS/authorized_publication.txt`

```yaml
- name: Setup
  uses: mongodb-labs/drivers-github-tools/setup@v3
  with:
    ...

- name: Create Authorized Publication Report
  uses: mongodb-labs/drivers-github-tools/authorized-pub@v3
  with:
    product_name: Mongo Python Driver
    release_version: ${{ github.ref_name }}
    filenames: dist/*
    token: ${{ github.token }}
```

### Software Bill of Materials (SBOM)

This action will download an Augmented SBOM file in `$RELEASE_ASSETS/sbom.json`.

```yaml
- name: Setup
  uses: mongodb-labs/drivers-github-tools/setup@v3
  with:
    ...

- name: Create SBOM
  uses: mongodb-labs/drivers-github-tools/sbom@v3
  with:
    sbom_in_path: sbom.json
```

### Code Scanning Alerts

This action will export all dismissed and open alerts to a SARIF file. By
default, this file is named `code-scanning-alerts.json` and placed in the
working directory.

```yaml
- name: Setup
  uses: mongodb-labs/drivers-github-tools/setup@v3
  with:
    ...

- name: Export Code Scanning Alerts
  uses: mongodb-labs/drivers-github-tools/code-scanning-export@v3
```

### Compliance Report

This action will generate the SSDLC compliance report in the `S3_ASSETS` folder,
called `ssdlc_compliance_report.md`.

```yaml
- name: Setup
  uses: mongodb-labs/drivers-github-tools/setup@v3
  with:
    ...

- name: Generate compliance report
  uses: mongodb-labs/drivers-github-tools/compliance-report@v3
```

There are several ways to specify the security report:
- By specifying an absolute URL starting with https
- By specifying a relative path, which is then linked to the corresponding git blob for the tagged version
- By adding the `security-report-url` to the AWS Secrets Vault

## Security Actions

### CodeQL Analysis

This action runs CodeQL analysis for a single language. It includes checkout,
Python setup (only when `language: python`), CodeQL initialization, an optional
manual build step, and the analysis itself — centralising the pinned CodeQL
action version so Dependabot only needs to update one file across all repos
using the action.

```yaml
jobs:
  analyze:
    runs-on: ubuntu-latest
    timeout-minutes: 360
    permissions:
      security-events: write
      contents: read
      actions: read
    strategy:
      fail-fast: false
      matrix:
        include:
          - language: cpp
            build-mode: manual
            manual-build-command: make
          - language: python
            build-mode: none
          - language: actions
            build-mode: none
    steps:
      - uses: mongodb-labs/drivers-github-tools/codeql@v3
        with:
          language: ${{ matrix.language }}
          build-mode: ${{ matrix.build-mode }}
          manual-build-command: ${{ matrix.manual-build-command }}
          config: |
            paths-ignore:
              - 'doc/**'
              - 'test/**'
```

Pass `ref` when the workflow is invoked via `workflow_call` with a specific git
ref:

```yaml
      - uses: mongodb-labs/drivers-github-tools/codeql@v3
        with:
          language: ${{ matrix.language }}
          build-mode: ${{ matrix.build-mode }}
          manual-build-command: ${{ matrix.manual-build-command }}
          ref: ${{ inputs.ref }}
```

## Other Common Actions

### Full Report

This action is a convenience function to handle all of the SSDLC reports and put them
in the `S3_ASSETS` folder. This composite action runs the `authorized-pub`, `sbom`, `code-scanning-export`, and `compliance-report` actions.

```yaml
- name: Setup
  uses: mongodb-labs/drivers-github-tools/setup@v3
  with:
    ...

- name: Generate SSDLC Reports
  uses: mongodb-labs/drivers-github-tools/full-report@v3
  with:
    product_name: winkerberos
    release_version: ${{ inputs.version }}
    sbom_in_path: sbom.json
    dist_filenames: dist/*
```

### Upload S3 assets

A number of scripts create files in the `tmp/s3_assets` folder, which then can
be uploaded to the product's S3 bucket:

```yaml
- name: Setup
  uses: mongodb-labs/drivers-github-tools/setup@v3
  with:
    ...

- name: Upload S3 assets
  uses: mongodb-labs/drivers-github-tools/upload-s3-assets@v3
  with:
    version: <release version>
    product_name: <product_name>
```

Optionally, you can specify which files to upload using the `filenames` input.
By default, all files in the S3 directory are uploaded. When the `dry_run` input
is set to anything other than `false`, no files are uploaded, but instead the
filename along with the resulting location in the bucket is printed.

### Create Release Branch

Use this action to create a release branch and populate it with metadata.
It will update ``EVERGREEN_PROJECT`` env variable
in the release workflow file, bump the version to a
prerelease version, and push the changes.

```yaml
- name: Setup
  uses: mongodb-labs/drivers-github-tools/setup@v3
  with:
    ...

- name: Create Release Branch
  uses: mongodb-labs/drivers-github-tools/create-branch@v3
  with:
    # user inputs
    branch: ...
    version: ...
    base_ref: <optional>
    push_changes: <whether to push changes>
    # other inputs
    version_bump_script: <path/to/version/bump/script>
    evergreen_project: <name of evergreen release project>
```

### Validate Submodules

Use this action to validate that submodule commits are present on the upstream
branch and do not regress from the target branch. It is intended to run on
pull requests and merge groups.

Each submodule entry in `.gitmodules` must declare a `branch` field pointing
to the upstream branch to validate against:

```ini
[submodule "specifications"]
	path = tests/specifications
	url = https://github.com/mongodb/specifications
	branch = master
```

```yaml
on:
  merge_group:
  pull_request:

jobs:
  validate-submodules:
    runs-on: ubuntu-latest
    steps:
      - name: Validate submodule commits
        uses: mongodb-labs/drivers-github-tools/validate-submodules@v3
        with:
          token: ${{ github.token }}
```

### Re-trigger Downstream CI

Use this action when a repository force-pushes a branch that a *different*
repository checks out by ref. The downstream CI pins the branch at a ref, so a
rebase changes what it builds against without re-triggering anything.

`ci_rerun` maps each downstream `owner/name` to what consumes the branch.
There are two cases.

**A merged branch.** No pull request exists, so the downstream `test-python*`
workflows are dispatched on that branch:

```json
{"mongodb/django-mongodb-backend": "main"}
```

**An open pull request.** Its checks gate the merge, so the workflow runs on
its head commit re-run. Set `evergreen` when the downstream also tests in
Evergreen: Evergreen pins the branch just as Actions does, so a rebase
re-triggers neither, and the two need separate calls.

```json
{"mongodb/django-mongodb-backend": {"pr": 622, "evergreen": true}}
```

A list may name several, mixing the two: `["main", {"pr": 622}]`. The shape
matches the mapping the existing sync tooling uses, so one copies across
verbatim.

The action mints the downstream-scoped App token itself, so the caller passes
only `app_id` and `private_key`. The App must be installed on every downstream
repository named in the mapping. Set `owner` when the downstream repository
has a different owner than the calling repository.

The App needs `actions: write`, `contents: read`, `pull-requests: read`, and
`issues: write` on each downstream repository.

Re-triggering is best-effort: a stale PR number, a closed pull request, or an
API error is reported as a warning and skipped, so one bad entry cannot mask
the branches that re-triggered correctly. The step fails only when every entry
was skipped, which means a broken mapping or token rather than one stale entry.

```yaml
- name: Re-trigger backend CI
  uses: mongodb-labs/drivers-github-tools/retrigger-ci@v3
  with:
    ci_rerun: '{"mongodb/django-mongodb-backend": "main"}'
    owner: mongodb
    repositories: django-mongodb-backend
    app_id: ${{ vars.APP_ID }}
    private_key: ${{ secrets.APP_PRIVATE_KEY }}
```

Set `dry_run: true` to log the calls without making them.

## Maintenance Actions

### Pre-commit Autoupdate

Use this action to run `prek update` on a schedule and open a pull request with
the resulting hook revision changes. It maintains a single open pull request: a
subsequent run updates the existing one rather than opening a second.

The caller checks out the repository and puts [`prek`](https://prek.j178.dev/)
on `PATH`. `prek` is a drop-in replacement for `pre-commit` and is required:
the cooldown below comes from `prek update --cooldown-days`.

```yaml
name: Update pre-commit hooks

on:
  schedule:
    - cron: "0 7 * * 1"
  workflow_dispatch:

# Runs must serialize: two at once would force push the same branch and race on
# the pull request. Keep the group static rather than keying it on the ref.
concurrency:
  group: pre-commit-autoupdate
  cancel-in-progress: false

jobs:
  autoupdate:
    runs-on: ubuntu-latest
    steps:
      - uses: actions/checkout@v7
        with:
          persist-credentials: false
      - uses: actions/setup-python@v7
      - run: pipx install prek
      - uses: mongodb-labs/drivers-github-tools/pre-commit-autoupdate@v3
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

`cooldown_days` is passed to `prek update --cooldown-days`. A hook is only
moved to a release at least that old, so a broken or compromised one has time
to be yanked before it lands. A hook whose newest tag is younger keeps its
current rev and is picked up by a later run. Set `cooldown_days: 0` to adopt
new releases immediately.

```yaml
      - uses: mongodb-labs/drivers-github-tools/pre-commit-autoupdate@v3
        with:
          app_id: ${{ vars.APP_ID }}
          private_key: ${{ secrets.APP_PRIVATE_KEY }}
          cooldown_days: 14
          config: .pre-commit-config.yaml
```

### Open or Update Pull Request

An internal building block for the automation actions above. It opens a pull
request from a bot owned branch, or refreshes the one already open on that
branch, so repeated runs maintain a single pull request rather than piling up a
new one each week.

Driver repos do not call this directly; `pre-commit-autoupdate` and
`python/uv-lock-update` both use it via `uses: $/open-or-update-pr`. It expects
the caller to have already committed and pushed the branch.

`token` must be a GitHub App token outside a dry run. Pull requests opened with
`github.token` do not trigger workflow runs, so one would arrive with no CI and
look ready to merge.

## Python Actions

Python helper actions have their own READMEs:

- [`python/`](python/README.md) covers setup, pre-publish, post-publish,
  assign greenerbuild, and uv lock updates for the Python drivers.
- [`python-labs/`](python-labs/README.md) covers pre-publish and post-publish for
  MongoDB Labs projects, without the SSDLC assets and S3 upload.
