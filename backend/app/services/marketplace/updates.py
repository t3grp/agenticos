"""Opt-in package updates: notify, per-resource diff, three-way apply.

The three versions are the package as installed, the package target, and
the installer's current copy. Edited resources default to the installer's
copy; the installer picks per resource. Table schema changes go through
the schema-version machinery: additive columns apply directly, removals
archive the column and retypes convert values, both only with explicit
confirmation, and installer rows are never deleted. Seed rows are never
re-applied. Removed resources are kept, never deleted by an update.
"""

import hashlib
import json
from typing import Any
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from app.agents.spec import AgentSpec, CapabilityBindingSpec
from app.agents.table_bindings import TableGrant, TableOperation
from app.core.audit import record_audit
from app.core.exceptions import AuthorizationError, BadRequestError, ConflictError
from app.core.permissions import AuthContext, Perm
from app.db.models.agent import Agent
from app.db.models.artifact import Artifact, ArtifactMediaType
from app.db.models.skill import Skill
from app.db.models.workflow import Workflow
from app.repositories import solution_installation as receipts
from app.schemas.marketplace import (
    AgentContent,
    AppContent,
    PackageManifest,
    SkillContent,
    TableContent,
    UninstallReceipt,
    UninstallRequest,
    UpdatePlan,
    UpdateReceipt,
    UpdateRequest,
    UpdateResourceDiff,
    WorkflowContent,
)
from app.schemas.skill import SkillUpdate
from app.schemas.virtual_table import ColumnInput, OptionInput, RecordCountQuery, SchemaUpdate
from app.schemas.workflow import WorkflowDraftUpdate
from app.services.agent_registry import AgentRegistryService
from app.services.artifact import ArtifactService, publish_with
from app.services.marketplace.listings import listing_state, resolve_manifest, version_key
from app.services.marketplace.package import (
    manifest_from_snapshot,
    manifest_sha256,
    manifest_snapshot,
)
from app.services.skills import SkillService
from app.services.virtual_tables import VirtualTableService
from app.services.workflow_registry import WorkflowRegistryService

# Apply in dependency order: tables first so page bindings resolve against
# the new schema, the app page last so it rebinds to everything above it.
_APPLY_ORDER = {"table": 0, "skill": 1, "workflow": 2, "agent": 3, "app": 4}


def diff_manifests(installed: PackageManifest, target: PackageManifest) -> list[UpdateResourceDiff]:
    diffs: list[UpdateResourceDiff] = []
    old = {resource.key: resource for resource in installed.resources}
    new = {resource.key: resource for resource in target.resources}
    for key in sorted(set(old) | set(new)):
        if key not in old:
            diffs.append(UpdateResourceDiff(key=key, kind=new[key].kind, change="added"))
            continue
        if key not in new:
            diffs.append(UpdateResourceDiff(key=key, kind=old[key].kind, change="removed"))
            continue
        before = old[key].model_dump(mode="json", exclude_none=True)
        after = new[key].model_dump(mode="json", exclude_none=True)
        if before == after:
            diffs.append(UpdateResourceDiff(key=key, kind=new[key].kind, change="unchanged"))
            continue
        details: list[str] = []
        destructive = False
        old_resource = old[key]
        new_resource = new[key]
        if isinstance(old_resource, TableContent) and isinstance(new_resource, TableContent):
            old_cols = {column.key: column for column in old_resource.columns}
            new_cols = {column.key: column for column in new_resource.columns}
            for column_key in sorted(set(new_cols) - set(old_cols)):
                details.append(f"column added: {new_cols[column_key].label}")
            for column_key in sorted(set(old_cols) - set(new_cols)):
                details.append(f"column removed: {old_cols[column_key].label}")
                destructive = True
            for column_key in sorted(set(old_cols) & set(new_cols)):
                if old_cols[column_key].type != new_cols[column_key].type:
                    details.append(
                        f"column retyped: {new_cols[column_key].label} "
                        f"{old_cols[column_key].type} -> {new_cols[column_key].type}"
                    )
                    destructive = True
                elif old_cols[column_key].label != new_cols[column_key].label:
                    details.append(
                        f"column renamed: {old_cols[column_key].label} -> "
                        f"{new_cols[column_key].label}"
                    )
        else:
            changed = sorted(
                field for field in set(before) | set(after) if before.get(field) != after.get(field)
            )
            details = [f"changed: {field}" for field in changed]
        diffs.append(
            UpdateResourceDiff(
                key=key,
                kind=new[key].kind,
                change="changed",
                destructive=destructive,
                details=details,
            )
        )
    return diffs


def requirement_changes(installed: PackageManifest, target: PackageManifest) -> list[str]:
    changes: list[str] = []
    for field in ("connections", "secrets", "models"):
        before = {item.key for item in getattr(installed.requirements, field)}
        after = {item.key for item in getattr(target.requirements, field)}
        changes += [f"new {field[:-1]} requirement: {key}" for key in sorted(after - before)]
        changes += [f"{field[:-1]} requirement removed: {key}" for key in sorted(before - after)]
    widened = sorted(set(target.requirements.permissions) - set(installed.requirements.permissions))
    changes += [f"new permission: {permission}" for permission in widened]
    return changes


def update_fingerprint(installed: PackageManifest, target: PackageManifest) -> str:
    return hashlib.sha256(
        json.dumps(
            {
                "package": target.package.id,
                "from": installed.package.version,
                "to": target.package.version,
                "sha": manifest_sha256(target),
            },
            sort_keys=True,
        ).encode()
    ).hexdigest()


async def _edited(db: AsyncSession, ctx: AuthContext, resource: Any, resource_id: UUID) -> bool:
    """Whether the installer's copy differs from the installed definition.

    Compared on the fields an update would overwrite. Name suffixes from
    install-time collisions are not edits.
    """
    if isinstance(resource, SkillContent):
        row = await db.get(Skill, resource_id)
        return (
            row is None
            or row.content != resource.content
            or row.description != resource.description
        )
    if isinstance(resource, AgentContent):
        row = await db.get(Agent, resource_id)
        if row is None:
            return True
        spec = AgentSpec.model_validate(row.draft_spec)
        return spec.instructions != resource.instructions
    if isinstance(resource, WorkflowContent):
        row = await db.get(Workflow, resource_id)
        if row is None:
            return True
        current = [node.get("definition_id") for node in (row.draft_graph or {}).get("nodes", [])]
        installed_nodes = [node.get("definition_id") for node in resource.graph.get("nodes", [])]
        return current != installed_nodes
    if isinstance(resource, TableContent):
        try:
            table = await VirtualTableService(db).describe_table(ctx, resource_id)
        except Exception:
            return True
        current = {(column.label, column.type) for column in table.columns if not column.archived}
        installed_cols = {(column.label, column.type) for column in resource.columns}
        return current != installed_cols
    if isinstance(resource, AppContent):
        row = await db.get(Artifact, resource_id)
        return row is None or row.title != resource.title
    return False


class MarketplaceUpdates:
    """Update plan/apply on top of the install receipt. See module docstring."""

    def __init__(self, service: Any) -> None:
        self.service = service
        self.db: AsyncSession = service.db

    async def _installed(
        self, ctx: AuthContext, package_id: str
    ) -> tuple[Any, PackageManifest, PackageManifest, bool]:
        from app.services.marketplace.install import receipt_key

        if ctx.subject_id is None:
            raise AuthorizationError(message="Sign in to update packages")
        row = await receipts.get(
            self.db,
            organization_id=ctx.organization_id,
            user_id=ctx.subject_id,
            key=receipt_key(package_id),
        )
        if row is None:
            raise BadRequestError(message="Package is not installed")
        version = row.resources.get("__meta__", {}).get("version")
        if not version:
            raise BadRequestError(message="Installed version is unknown; reinstall to update")
        target = await resolve_manifest(self.db, package_id)
        if target is None:
            raise BadRequestError(message="Package version not found")
        installed = manifest_from_snapshot(row.resources.get("__meta__", {}).get("manifest"))
        if installed is not None and installed.package.version != version:
            installed = None
        if installed is None:
            installed = await resolve_manifest(self.db, package_id, version)
        baseline_missing = installed is None
        if baseline_missing:
            # Installed from a superseded repository seed version: no listing
            # row and no receipt snapshot, so there is no baseline manifest.
            # Refresh every installed resource from the target instead of
            # refusing the update; table columns the target no longer names
            # are kept, never archived, on this path.
            installed = target.model_copy(deep=True)
            installed.package.version = version
        if await listing_state(self.db, package_id, target.package.version) != "listed":
            raise BadRequestError(message="Updates are not available for this package")
        if version_key(target.package.version) <= version_key(version):
            raise BadRequestError(message="No update available")
        return row, installed, target, baseline_missing

    async def plan(self, ctx: AuthContext, package_id: str) -> UpdatePlan:
        row, installed, target, baseline_missing = await self._installed(ctx, package_id)
        if baseline_missing:
            diffs = [
                UpdateResourceDiff(
                    key=resource.key,
                    kind=resource.kind,
                    change="changed" if resource.key in row.resources else "added",
                    details=[
                        "installed version manifest unavailable; "
                        "this resource will be refreshed from the new version"
                    ],
                )
                for resource in target.resources
            ]
        else:
            diffs = diff_manifests(installed, target)
        for diff in diffs:
            # Without a baseline, "edited" cannot be told from "older version";
            # the plan already says each resource will be refreshed.
            if (
                not baseline_missing
                and diff.change in ("changed", "removed")
                and diff.key in row.resources
            ):
                diff.edited = await _edited(
                    self.db,
                    ctx,
                    installed.resource(diff.key),
                    UUID(row.resources[diff.key]["id"]),
                )
        return UpdatePlan(
            package_id=package_id,
            installed_version=installed.package.version,
            target_version=target.package.version,
            manifest_sha256=manifest_sha256(target),
            resources=diffs,
            requirement_changes=requirement_changes(installed, target),
            fingerprint=update_fingerprint(installed, target),
        )

    async def apply(
        self, ctx: AuthContext, package_id: str, request: UpdateRequest
    ) -> UpdateReceipt:
        row, installed, target, _baseline_missing = await self._installed(ctx, package_id)
        if request.fingerprint != update_fingerprint(installed, target):
            raise ConflictError(message="The package changed since review")
        from app.services.marketplace.install import required_permissions

        missing = [value for value in required_permissions(target) if not ctx.has(Perm(value))]
        if missing:
            raise AuthorizationError(
                message="You cannot update this package", details={"required": missing}
            )
        plan = await self.plan(ctx, package_id)
        chosen = set(request.apply)
        destructive = [
            diff.key
            for diff in plan.resources
            if diff.destructive and (diff.key in chosen or not diff.edited)
        ]
        if destructive and not request.confirm_destructive:
            raise BadRequestError(
                message="Destructive schema changes need confirmation",
                details={"resources": destructive},
            )
        ids: dict[str, UUID] = {
            key: UUID(value["id"]) for key, value in row.resources.items() if key != "__meta__"
        }
        columns: dict[str, dict[str, UUID]] = {}
        for resource in target.resources:
            if isinstance(resource, TableContent) and resource.key in ids:
                await self._refresh_columns(ctx, resource, ids, columns)
        applied: list[str] = []
        kept: list[str] = []
        notes: list[str] = ["Seed rows not re-applied"]
        stored = dict(row.resources)
        for diff in sorted(plan.resources, key=lambda item: _APPLY_ORDER.get(item.kind, 5)):
            if diff.change == "unchanged":
                # A schema change stales the page's stored binding reach even
                # when the page itself is unchanged: republish it so its
                # queries resolve against the new columns.
                resource = target.resource(diff.key)
                if (
                    isinstance(resource, AppContent)
                    and diff.key in ids
                    and any(binding.table_key in applied for binding in resource.bindings.values())
                ):
                    await self._overwrite(
                        ctx, installed, target, resource, ids, columns, request, notes
                    )
                    applied.append(diff.key)
                    notes.append(f"{diff.key} rebound to the updated table schema")
                continue
            if diff.change == "removed":
                kept.append(diff.key)
                notes.append(f"{diff.key} removed from package; your copy is kept")
                continue
            take = diff.change == "added" or diff.key in chosen or not diff.edited
            if not take:
                kept.append(diff.key)
                continue
            resource = target.resource(diff.key)
            if diff.change == "added":
                new_id = await self._create(ctx, target, resource, ids, columns, request)
                ids[diff.key] = new_id
                stored[diff.key] = {"kind": resource.kind, "id": str(new_id)}
            else:
                await self._overwrite(
                    ctx, installed, target, resource, ids, columns, request, notes
                )
            applied.append(diff.key)
            if isinstance(resource, TableContent):
                # Later resources (workflow placeholders, the app page) must
                # see columns this update just added or retyped.
                await self._refresh_columns(ctx, resource, ids, columns)
        stored["__meta__"] = {
            "kind": "meta",
            "id": stored.get("__meta__", {}).get("id", str(ids.get(target.app_key or "", ""))),
            "version": target.package.version,
            "manifest": manifest_snapshot(target),
        }
        await receipts.update(self.db, row, manifest_hash=manifest_sha256(target), resources=stored)
        await record_audit(
            self.db,
            actor_user_id=ctx.subject_id,
            organization_id=ctx.organization_id,
            action="marketplace.updated",
            target_type="marketplace_package",
            target_id=package_id,
            details={
                "from_version": installed.package.version,
                "to_version": target.package.version,
                "applied": applied,
                "kept": kept,
            },
        )
        return UpdateReceipt(
            package_id=package_id,
            from_version=installed.package.version,
            to_version=target.package.version,
            applied=applied,
            kept=kept,
            notes=notes,
        )

    async def _refresh_columns(
        self,
        ctx: AuthContext,
        resource: TableContent,
        ids: dict[str, UUID],
        columns: dict[str, dict[str, UUID]],
    ) -> None:
        table = await VirtualTableService(self.db).describe_table(ctx, ids[resource.key])
        by_label = {column.label: column.id for column in table.columns}
        columns[resource.key] = {
            column.key: by_label[column.label]
            for column in resource.columns
            if column.label in by_label
        }

    async def _create(
        self,
        ctx: AuthContext,
        target: PackageManifest,
        resource: Any,
        ids: dict[str, UUID],
        columns: dict[str, dict[str, UUID]],
        request: UpdateRequest,
    ) -> UUID:
        service = self.service
        notes: list[str] = []
        if isinstance(resource, TableContent):
            table = await service._create_table(ctx, resource, ids)
            columns[resource.key] = {
                column.key: created.id
                for column, created in zip(resource.columns, table.columns, strict=False)
            }
            return table.id
        if isinstance(resource, SkillContent):
            skill = await SkillService(self.db).create(
                ctx,
                name=resource.name,
                description=resource.description,
                content=resource.content,
                category=resource.category,
            )
            return skill.id
        if isinstance(resource, WorkflowContent):
            workflow = await service._create_workflow(
                ctx, resource, ids, columns, request.model_profile_ids, notes
            )
            return workflow.id
        if isinstance(resource, AgentContent):
            agent = await service._create_agent(ctx, resource, ids, request.model_profile_ids)
            return agent.id
        raise BadRequestError(message=f"Cannot add {resource.kind} in an update")

    async def _overwrite(
        self,
        ctx: AuthContext,
        installed: PackageManifest,
        target: PackageManifest,
        resource: Any,
        ids: dict[str, UUID],
        columns: dict[str, dict[str, UUID]],
        request: UpdateRequest,
        notes: list[str],
    ) -> None:
        resource_id = ids[resource.key]
        if isinstance(resource, TableContent):
            await self._update_table(ctx, installed, resource, resource_id, ids)
        elif isinstance(resource, SkillContent):
            await SkillService(self.db).update(
                ctx,
                resource_id,
                SkillUpdate(
                    description=resource.description,
                    content=resource.content,  # type: ignore[arg-type]
                    category=resource.category,
                ),
            )
        elif isinstance(resource, AgentContent):
            agent = await db_get_agent(self.db, resource_id)
            spec = AgentSpec.model_validate(agent.draft_spec)
            capabilities = [CapabilityBindingSpec(id=item) for item in resource.capabilities]
            if resource.workflow_keys:
                capabilities.append(
                    CapabilityBindingSpec(
                        id="workflows",
                        config={"workflow_ids": [str(ids[key]) for key in resource.workflow_keys]},
                    )
                )
            updated = spec.model_copy(
                update={
                    "description": resource.description,
                    "instructions": resource.instructions,
                    "capabilities": capabilities,
                    "skill_ids": [ids[key] for key in resource.skill_keys],
                    "table_bindings": [
                        TableGrant(
                            table_id=ids[key],
                            operations=(
                                TableOperation.READ,
                                TableOperation.CREATE,
                                TableOperation.UPDATE,
                            ),
                        )
                        for key in resource.table_keys
                    ],
                }
            )
            await AgentRegistryService(self.db).save_draft(ctx, resource_id, updated)
            notes.append(f"{resource.key} updated as draft; publish to make it live")
        elif isinstance(resource, WorkflowContent):
            workflow = await self.db.get(Workflow, resource_id)
            if workflow is None:
                raise BadRequestError(message="Installed workflow not found")
            graph = self.service._graph(resource, ids, columns, request.model_profile_ids, notes)
            await WorkflowRegistryService(self.db).update_draft(
                ctx,
                resource_id,
                WorkflowDraftUpdate(graph=graph, expected_revision=workflow.draft_revision),
            )
            notes.append(f"{resource.key} updated as draft; triggers unchanged")
        elif isinstance(resource, AppContent):
            from app.services.marketplace.install import app_page_sources

            # Pass the target bindings/actions whole: omitting them keeps the
            # previous version's queries, whose column reach the schema
            # change just staled, so the page would serve nothing.
            sources = app_page_sources(target, resource, ids)
            artifact = await self.db.get(Artifact, resource_id)
            await publish_with(
                self.db,
                organization_id=ctx.organization_id,
                agent_id=ids[resource.agent_key],
                owner_user_id=ctx.subject_id,
                run_id=None,
                name=artifact.name if artifact else resource.name,
                title=resource.title,
                media_type=ArtifactMediaType(resource.media_type),
                data=resource.body.encode(),
                bindings=sources.bindings,
                run_person=ctx.subject_id,
                table_grants=sources.table_grants,
                actions=sources.actions,
                workflow_ids=sources.workflow_ids,
                agent_ids=sources.agent_ids,
            )

    async def _update_table(
        self,
        ctx: AuthContext,
        installed: PackageManifest,
        resource: TableContent,
        table_id: UUID,
        ids: dict[str, UUID],
    ) -> None:
        from app.services.marketplace.install import package_column_input

        service = VirtualTableService(self.db)
        table = await service.describe_table(ctx, table_id)
        by_label = {column.label: column for column in table.columns}
        inputs: list[ColumnInput] = []
        for column in resource.columns:
            existing = by_label.get(column.label)
            inputs.append(
                package_column_input(
                    column,
                    link_table_id=ids.get(column.link_table_key or ""),
                    column_id=existing.id if existing else None,
                )
            )
        # Installer-added columns are kept; package-removed columns are
        # omitted and archived by the schema machinery. Rows never delete.
        installed_resource = installed.resource(resource.key)
        installed_labels = (
            {column.label for column in installed_resource.columns}
            if isinstance(installed_resource, TableContent)
            else set()
        )
        for column in table.columns:
            if column.label not in installed_labels and not column.archived:
                inputs.append(
                    ColumnInput(
                        id=column.id,
                        label=column.label,
                        type=column.type,
                        nullable=column.nullable,
                        default=column.default,
                        options=[OptionInput(label=option.label) for option in column.options],
                        link_table_id=column.link_table_id,
                        formula=column.formula,
                    )
                )
        await service.update_schema(
            ctx,
            table_id,
            SchemaUpdate(expected_version=table.schema_version, columns=inputs),
        )


async def db_get_agent(db: AsyncSession, agent_id: UUID) -> Agent:
    agent = await db.get(Agent, agent_id)
    if agent is None:
        raise BadRequestError(message="Installed agent not found")
    return agent


async def uninstall(
    service: Any, ctx: AuthContext, package_id: str, request: UninstallRequest
) -> UninstallReceipt:
    """Remove the clones in the install record, in reverse dependency order.

    Edited resources are kept and listed. Tables are archived, never
    dropped: installer rows stay in the archived table. A table with rows
    is kept unless the installer confirms. The receipt is deleted only
    when nothing was kept; otherwise it shrinks to the kept resources so
    uninstall can be retried.
    """
    from app.services.marketplace.install import receipt_key

    db: AsyncSession = service.db
    if ctx.subject_id is None:
        raise AuthorizationError(message="Sign in to uninstall packages")
    row = await receipts.get(
        db,
        organization_id=ctx.organization_id,
        user_id=ctx.subject_id,
        key=receipt_key(package_id),
    )
    if row is None:
        raise BadRequestError(message="Package is not installed")
    version = row.resources.get("__meta__", {}).get("version", "")
    installed = manifest_from_snapshot(row.resources.get("__meta__", {}).get("manifest"))
    if installed is None:
        installed = await resolve_manifest(db, package_id, version or None)
    if installed is None:
        raise BadRequestError(message="Installed package version not found")
    removed: list[str] = []
    kept: list[str] = []
    notes: list[str] = []
    rows_kept = 0
    order = {"app": 0, "agent": 1, "workflow": 2, "skill": 3, "table": 4}
    resources = sorted(installed.resources, key=lambda resource: order.get(resource.kind, 5))
    for resource in resources:
        entry = row.resources.get(resource.key)
        if entry is None:
            continue
        resource_id = UUID(entry["id"])
        if await _edited(db, ctx, resource, resource_id):
            kept.append(resource.key)
            notes.append(f"{resource.key} kept: edited since install")
            continue
        try:
            if isinstance(resource, AppContent):
                await ArtifactService(db).delete(ctx, resource_id)
            elif isinstance(resource, AgentContent):
                await AgentRegistryService(db).delete(ctx, resource_id)
            elif isinstance(resource, WorkflowContent):
                await WorkflowRegistryService(db).delete(ctx, resource_id)
            elif isinstance(resource, SkillContent):
                await SkillService(db).delete(ctx, resource_id, remove_from_agents=True)
            elif isinstance(resource, TableContent):
                counted = await VirtualTableService(db).count_records(
                    ctx, resource_id, RecordCountQuery()
                )
                total = counted.count
                if total and not request.confirm_delete_rows:
                    kept.append(resource.key)
                    rows_kept += total
                    notes.append(f"{resource.key} kept: {total} rows need confirmation")
                    continue
                await VirtualTableService(db).archive_table(ctx, resource_id)
                rows_kept += total
                if total:
                    notes.append(f"{resource.key} archived with {total} rows retained")
        except Exception as error:
            kept.append(resource.key)
            notes.append(f"{resource.key} kept: {error}")
            continue
        removed.append(resource.key)
    if kept:
        remaining = {
            key: value for key, value in row.resources.items() if key == "__meta__" or key in kept
        }
        await receipts.update(db, row, manifest_hash=row.manifest_hash, resources=remaining)
    else:
        await receipts.delete(db, row)
    await record_audit(
        db,
        actor_user_id=ctx.subject_id,
        organization_id=ctx.organization_id,
        action="marketplace.uninstalled",
        target_type="marketplace_package",
        target_id=package_id,
        details={"version": version, "removed": removed, "kept": kept},
    )
    return UninstallReceipt(
        package_id=package_id,
        version=version,
        removed=removed,
        kept=kept,
        rows_kept=rows_kept,
        notes=notes,
    )
