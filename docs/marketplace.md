# Marketplace

The Marketplace lists curated T3 packages. Installing one creates copies in
your organization: tables, workflows, skills, an agent and a page. You own
the copies; later publisher changes do not alter them.

Before installing, the consent panel lists everything created and every model,
connection or secret the package needs. Packages declare those needs; they
never carry credentials. Sample rows are off unless you turn them on.
Unattended workflow triggers stay off until you enable them.

## Document Extraction

Document Extraction creates Documents, Extracted records and Extraction field
definitions tables, an extraction workflow, a corrections workflow, an agent
and a page. Choose a vision-capable model at install. Upload a PDF or image
on the page, review the extracted fields, correct them, and save or approve.
Corrections write back to Extracted records. Field definitions list the
fields expected per document type and can be edited after install.

## Publishing

Deployment admins publish curated packages from the Marketplace page:
choose an app, name the package and version, preview the disclosure scan,
attest the package contains no client data, then publish. Versions are
immutable; a fix is a new version. The catalog shows the latest listed
version of each package.

## Updates

When a newer listed version exists, the package shows an update badge.
Review shows the per-resource diff and any new requirements. Resources
you edited keep your copy unless you choose the new one. Additive table
columns apply directly; removed or retyped columns need explicit
confirmation and never delete your rows. Sample rows are never
re-applied, and resources removed from the package are kept.

## Unpublish, revoke and uninstall

Unpublishing removes a version from browse; installed copies keep
working and can still uninstall, but no new installs or updates.
Revoking is the safety path: installs are flagged with the reason and
updates are blocked. Neither deletes installer data.

Uninstall removes the unedited copies a package created. Anything you
edited is kept and listed. Tables are archived, so your rows stay in
the archived table; a table with rows needs confirmation first.
