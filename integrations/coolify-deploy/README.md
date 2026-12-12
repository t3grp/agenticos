# Automated staging and production deploy on release tag

Pushing a `v<upstream>-t3.<n>` tag builds images (`images.yml`), then
`deploy.yml` deploys staging, verifies it, and only then deploys
production. There is no approval gate. Manual dispatch of the Deploy
workflow with a named tag runs the same path. A staging failure stops
the pipeline with production untouched.

Per environment, in order: assert the Coolify service identity by
name, dump the database and upload it to Azure Blob with SHA-256
download-back verification, save the current compose for rollback,
switch backend/frontend image tags, restart, then verify service
status, Alembic head, health endpoint, login page and logs.
Verification failure restores the previous compose and restarts; the
database backup is never restored automatically. Missing backup
credentials fail the pipeline before any image switch.

## Activation blocker

The workflow definition ships as `deploy.yml` beside this README
because the GitHub App used by the build agent has no `workflows`
permission and cannot write under `.github/workflows/`. To activate,
move it to `.github/workflows/deploy.yml` (or grant the App the
workflows permission and re-push), then complete the setup below.
Until it is moved, nothing deploys automatically.

## One-time setup

Repository secrets (scoped per service, never a root Coolify token;
abilities `read`, `read:sensitive`, `write`, `deploy`):

- `COOLIFY_STAGING_TOKEN`
- `COOLIFY_PRODUCTION_TOKEN`
- `AZURE_CLIENT_ID`, `AZURE_TENANT_ID`, `AZURE_SUBSCRIPTION_ID`
  (OIDC federated credential trusting this repository; the identity
  needs Storage Blob Data Contributor on the backup container only)

Repository variables:

- `COOLIFY_STAGING_SERVICE_UUID`
- `COOLIFY_PRODUCTION_SERVICE_NAME` (exact Coolify service name; the
  production UUID is pinned in the workflow and asserted against it)
- `AZURE_STORAGE_ACCOUNT`, `AZURE_STORAGE_CONTAINER`

The `staging-deploy` and `production-deploy` GitHub environments
exist only to scope secrets; do not add required reviewers, or the
no-gate rollout becomes a manual one. Actions secrets deviate from
the build-agent guide's private mode-600 token-file rule for manual
deploys; that deviation is intentional for automation and recorded in
issue #391.

Rollback compose is held on the runner (mode 600) for in-job rollback
and its SHA-256 is reported in the job summary. It is not uploaded as
an artifact because a compose file can contain literal environment
values. If a runner dies mid-deploy, recover from the Coolify service
history and the reported previous image tags.
