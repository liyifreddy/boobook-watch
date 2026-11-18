# Releasing

Releases go to PyPI through GitHub Actions with a Trusted Publisher (OIDC). No API token is created or stored.

## One-time setup

1. On pypi.org: if the `boobook-watch` project does not exist yet, go to
   https://pypi.org/manage/account/publishing/ and add a **pending publisher**; otherwise add a GitHub
   publisher under the project's Manage → Publishing. Fields:
   - PyPI project name: `boobook-watch`
   - Owner: `liyifreddy`
   - Repository name: `boobook-watch`
   - Workflow filename: `publish.yml` (no directory)
   - Environment name: `pypi`
2. On GitHub: Settings → Environments → `pypi` must exist with a required reviewer. Keep the manual approval.
   The environment name on PyPI must match the workflow exactly.

## Each release

1. Update `__version__` in `boobook_watch/__init__.py` and `version` in `pyproject.toml` (they must agree),
   and give the `CHANGELOG.md` section its date.
2. Run the local checks below; push to `master` and wait for the `test` workflow to be green on every cell.
3. Create a GitHub release whose tag is `v<version>` (for example `v0.1.0`). The `publish` workflow runs the
   self-test, builds, runs `twine check`, and fails if the tag does not match the package version.
4. In the Actions run, click **Review deployments**, check the tag, commit and built files, approve `pypi`.
5. After the upload, install the exact version in a clean virtual environment and run
   `boobook --version` and `boobook doctor`.
6. If the upload fails, keep `gh run view <id> --log-failed` and check the publisher fields against the
   actual OIDC error.

## Local checks

```sh
python3 -m unittest discover -s tests
python3 -m pip install build twine
python3 -m build
python3 -m twine check dist/*
```

Sources:
- https://docs.pypi.org/trusted-publishers/creating-a-project-through-oidc/
- https://docs.pypi.org/trusted-publishers/adding-a-publisher/
- https://docs.pypi.org/trusted-publishers/using-a-publisher/
