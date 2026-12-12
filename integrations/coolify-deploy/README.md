# Automated staging and production deploy on release tag

Pushing a `v<upstream>-t3.<n>` tag builds images (`images.yml`), then
`deploy.yml` deploys and verifies staging automatically. Production deploys
only when the Deploy workflow is manually dispatched with a named tag, after
staging succeeds. A staging failure leaves production untouched.

Per environment, in order: assert the Coolify service identity by
name, dump the database and upload it to Azure Blob with SHA-256
download-back verification, save the current compose for rollback,
switch backend/frontend image tags, restart, then verify service
status, Alembic head, health endpoint, login page and logs.
Verification failure restores the previous compose and restarts; the
database backup is never restored automatically. Missing backup
credentials fail the pipeline before any image switch.

## Activation

The workflow definition lives at `.github/workflows/deploy.yml`.
It deploys nothing until the one-time setup below is complete:
the scoped Coolify tokens, the Azure OIDC identity, and the
repository secrets and variables must exist first.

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
scope secrets. Create `production-deploy` and configure required reviewers
before the first production dispatch. Production also requires a manual
workflow dispatch.
Actions secrets deviate from
the build-agent guide's private mode-600 token-file rule for manual
deploys; that deviation is intentional for automation and recorded in
issue #391.

Rollback compose is held on the runner (mode 600) for in-job rollback
and its SHA-256 is reported in the job summary. It is not uploaded as
an artifact because a compose file can contain literal environment
values. If a runner dies mid-deploy, recover from the Coolify service
history and the reported previous image tags.
