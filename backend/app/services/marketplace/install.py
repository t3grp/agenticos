"""Install a curated package as clones owned by the installer.

One request transaction: tables, skills, agents (drafts), workflows (drafts,
unattended triggers never switched on), then the app page with bindings and
actions rewired to the clones. A manual-entry workflow an app action starts
is published so the action can run; that is stated on the consent plan.
Nothing is shared with the publisher and no credential is copied: model,
connection and secret requirements are declarations the installer supplies.
"""

import hashlib
import json
import re
from collections.abc import Collection
from dataclasses import dataclass
from typing import Any, get_args
from uuid import UUID, uuid4

from pydantic import JsonValue
from sqlalchemy.ext.asyncio import AsyncSession

from app.agents.spec import AgentSpec, CapabilityBindingSpec
from app.agents.table_bindings import TableGrant, TableOperation
from app.core.audit import record_audit
from app.core.exceptions import (
    AlreadyExistsError,
    AuthorizationError,
    BadRequestError,
    ConflictError,
)
from app.core.permissions import AuthContext, Perm
from app.db.models.artifact import ArtifactMediaType
from app.db.models.resource_grant import Visibility
from app.repositories import solution_installation as receipts
from app.schemas.artifact import ActionRequest, BindingRequest, BindingSort
from app.schemas.marketplace import (
    AgentContent,
    AppContent,
    AppProvenance,
    CatalogEntry,
    InstalledResource,
    InstallPlan,
    InstallReceipt,
    InstallRequest,
    PackageManifest,
    SkillContent,
    TableColumnContent,
    TableContent,
    WorkflowContent,
)
from app.schemas.virtual_table import (
    CellValue,
    ColumnDef,
    ColumnInput,
    ColumnTypeName,
    OptionInput,
    RecordBatchCreate,
    RecordCreate,
    TableCreate,
)
from app.schemas.workflow import WorkflowCreate, WorkflowDraftUpdate, WorkflowPublish
from app.services.agent_registry import AgentRegistryService
from app.services.artifact import publish_with
from app.services.marketplace.listings import catalog_entries, listing_state, resolve_manifest
from app.services.marketplace.package import (
    manifest_sha256,
    manifest_snapshot,
    scrub_findings,
    secret_findings,
)
from app.services.skills import SkillService
from app.services.virtual_tables import VirtualTableService
from app.services.virtual_tables.presentation import AmbiguousOptionError, match_option
from app.services.workflow_registry import WorkflowRegistryService

_PLACEHOLDER = re.compile(r"\{\{(table|column|model|agent|workflow|skill):([^}]+)\}\}")
_UNATTENDED = frozenset(
    {
        "trigger.schedule",
        "trigger.webhook",
        "trigger.table_record",
        "trigger.channel_message",
        "trigger.gmail",
        "trigger.outlook",
        "trigger.github",
        "trigger.form",
    }
)
_KIND_PERMISSIONS: dict[str, tuple[Perm, ...]] = {
    "table": (Perm.TABLES_CREATE, Perm.TABLES_EDIT),
    "workflow": (Perm.WORKFLOWS_CREATE, Perm.WORKFLOWS_EDIT),
    "agent": (Perm.AGENTS_EDIT,),
    "skill": (Perm.SKILLS_EDIT,),
    "app": (Perm.ARTIFACTS_EDIT,),
}


def _column_type(value: str) -> ColumnTypeName:
    for candidate in get_args(ColumnTypeName):
        if value == candidate:
            return candidate
    raise BadRequestError(message=f"Package column type is not supported: {value}")


def _cell_value(value: JsonValue) -> CellValue:
    """A manifest default or seed value, narrowed to what a table cell holds."""
    if value is None or isinstance(value, (str, int, float, bool)):
        return value
    if isinstance(value, list):
        items: list[str] = []
        for item in value:
            if not isinstance(item, str):
                break
            items.append(item)
        else:
            return items
    raise BadRequestError(message="Package value is not a table cell value")


def _seed_cell_value(column: ColumnDef, value: JsonValue) -> CellValue:
    """A seed value as a cell: select choices named by label become option ids.

    A manifest is authored before the clone exists, so its seed rows can only
    name a choice by label; record creation validates by option id. A value
    naming no option passes through for the validator to refuse by name.
    """
    cell = _cell_value(value)
    if column.type == "single_select" and isinstance(cell, str):
        try:
            option = match_option(column, cell)
        except AmbiguousOptionError:
            return cell
        return str(option.id) if option is not None else cell
    if column.type == "multi_select" and isinstance(cell, list):
        resolved: list[str] = []
        for item in cell:
            try:
                option = match_option(column, item)
            except AmbiguousOptionError:
                option = None
            resolved.append(str(option.id) if option is not None else item)
        return resolved
    return cell


def package_column_input(
    column: TableColumnContent, *, link_table_id: UUID | None, column_id: UUID | None = None
) -> ColumnInput:
    """One manifest column as a table-schema input, its loose fields narrowed."""
    return ColumnInput(
        id=column_id,
        label=column.label,
        type=_column_type(column.type),
        nullable=column.nullable,
        default=_cell_value(column.default),
        options=[OptionInput(label=option) for option in column.options],
        link_table_id=link_table_id,
        formula=column.formula,
    )


def _malformed_graph(field: str) -> BadRequestError:
    return BadRequestError(message="Package workflow graph is malformed", details={"field": field})


def _graph_objects(template: dict[str, JsonValue], field: str) -> list[dict[str, JsonValue]]:
    """One graph list (`nodes`, `edges`, `bindings`) as a list of objects."""
    value = template.get(field, [])
    if not isinstance(value, list):
        raise _malformed_graph(field)
    objects: list[dict[str, JsonValue]] = []
    for item in value:
        if not isinstance(item, dict):
            raise _malformed_graph(field)
        objects.append(item)
    return objects


def _graph_field(graph_object: dict[str, JsonValue], field: str) -> JsonValue:
    if field not in graph_object:
        raise _malformed_graph(field)
    return graph_object[field]


def _node_id(node_ids: dict[str, UUID], reference: JsonValue) -> UUID:
    found = node_ids.get(str(reference))
    if found is None:
        raise BadRequestError(
            message="Package reference cannot be rewired",
            details={"reference": str(reference)},
        )
    return found


def required_permissions(manifest: PackageManifest) -> list[str]:
    required: set[Perm] = set()
    for resource in manifest.resources:
        required.update(_KIND_PERMISSIONS[resource.kind])
        if isinstance(resource, AppContent):
            if any(action.agent_key for action in resource.actions):
                required.add(Perm.AGENTS_PUBLISH)
            if any(action.workflow_key for action in resource.actions):
                required.add(Perm.WORKFLOWS_RUN)
    return sorted(permission.value for permission in required)


def plan_install(manifest: PackageManifest) -> InstallPlan:
    digest = manifest_sha256(manifest)
    created: list[str] = []
    for resource in manifest.resources:
        if isinstance(resource, TableContent):
            created.append(f"Table {resource.name} ({len(resource.columns)} columns)")
        elif isinstance(resource, WorkflowContent):
            created.append(f"Workflow {resource.name} (unattended triggers off)")
        elif isinstance(resource, AgentContent):
            created.append(f"Agent {resource.name}")
        elif isinstance(resource, SkillContent):
            created.append(f"Skill {resource.name}")
        elif isinstance(resource, AppContent):
            created.append(f"App {resource.title}")
    seed_rows = sum(len(seed.rows) for seed in manifest.seed)
    fingerprint = hashlib.sha256(
        json.dumps(
            {"package": manifest.package.id, "version": manifest.package.version, "sha": digest},
            sort_keys=True,
        ).encode()
    ).hexdigest()
    return InstallPlan(
        package_id=manifest.package.id,
        version=manifest.package.version,
        manifest_sha256=digest,
        created=created,
        requirements=manifest.requirements,
        permissions=required_permissions(manifest),
        seed_rows=seed_rows,
        fingerprint=fingerprint,
    )


def receipt_key(package_id: str) -> str:
    digest = hashlib.sha256(package_id.encode()).hexdigest()
    return f"mkt-{digest[:40]}"


def _legacy_receipt_key(manifest: PackageManifest) -> str:
    digest = hashlib.sha256(
        f"{manifest.package.id}@{manifest.package.version}".encode()
    ).hexdigest()
    return f"mkt-{digest[:40]}"


@dataclass(frozen=True)
class AppPageSources:
    """What ``publish_with`` needs to (re)bind an app page to its clones."""

    bindings: dict[str, BindingRequest]
    table_grants: dict[UUID, frozenset[str]]
    actions: list[ActionRequest]
    workflow_ids: list[UUID]
    agent_ids: list[UUID]


def app_page_sources(
    manifest: PackageManifest,
    resource: AppContent,
    ids: dict[str, UUID],
    *,
    action_keys: Collection[str] | None = None,
) -> AppPageSources:
    """An app's page queries, grants and actions rewired to the cloned ids.

    Field maps and sorts name columns by label, resolved from the target
    table definitions, so a republish after a schema change binds the new
    columns rather than carrying the previous version's queries forward.
    ``action_keys`` narrows the declared actions (install skips unattended
    workflows); ``None`` declares every action in the manifest.
    """
    bindings: dict[str, BindingRequest] = {}
    for name, binding in resource.bindings.items():
        table = manifest.resource(binding.table_key)
        if not isinstance(table, TableContent):
            raise BadRequestError(
                message="Package reference cannot be rewired",
                details={"reference": binding.table_key},
            )
        labels = {column.key: column.label for column in table.columns}
        try:
            fields = {field: labels[column_key] for field, column_key in binding.fields.items()}
            sort = (
                BindingSort(by=labels[binding.sort_by], direction=binding.sort_direction)
                if binding.sort_by
                else None
            )
        except KeyError as error:
            raise BadRequestError(
                message="Package reference cannot be rewired",
                details={"reference": f"{binding.table_key}:{error.args[0]}"},
            ) from error
        bindings[name] = BindingRequest(
            table=str(ids[binding.table_key]), fields=fields, sort=sort, limit=binding.limit
        )
    actions = [
        ActionRequest(
            workflow=str(ids[action.workflow_key]) if action.workflow_key else None,
            agent=str(ids[action.agent_key]) if action.agent_key else None,
            label=action.label,
        )
        for action in resource.actions
        if action_keys is None or (action.workflow_key or action.agent_key) in action_keys
    ]
    return AppPageSources(
        bindings=bindings,
        table_grants={
            ids[binding.table_key]: frozenset({"read"}) for binding in resource.bindings.values()
        },
        actions=actions,
        workflow_ids=[
            ids[item.key]
            for item in manifest.resources
            if isinstance(item, WorkflowContent) and item.key in ids
        ],
        agent_ids=[
            ids[item.key]
            for item in manifest.resources
            if isinstance(item, AgentContent) and item.key in ids
        ],
    )


class MarketplaceService:
    def __init__(self, db: AsyncSession) -> None:
        self.db = db

    async def catalog(self, ctx: AuthContext) -> list[CatalogEntry]:
        entries: list[CatalogEntry] = []
        for manifest, state, state_reason in await catalog_entries(self.db):
            installed = False
            installed_version = None
            if ctx.subject_id is not None:
                row = await receipts.get(
                    self.db,
                    organization_id=ctx.organization_id,
                    user_id=ctx.subject_id,
                    key=receipt_key(manifest.package.id),
                )
                if row is not None:
                    installed = True
                    installed_version = row.resources.get("__meta__", {}).get("version")
                else:
                    legacy = await receipts.get(
                        self.db,
                        organization_id=ctx.organization_id,
                        user_id=ctx.subject_id,
                        key=_legacy_receipt_key(manifest),
                    )
                    if legacy is not None:
                        installed = True
                        installed_version = manifest.package.version
            if state != "listed" and not installed:
                continue
            entries.append(
                CatalogEntry(
                    id=manifest.package.id,
                    name=manifest.package.name,
                    version=manifest.package.version,
                    publisher=manifest.package.publisher.display_name,
                    summary=manifest.package.summary,
                    category=manifest.package.category,
                    license=manifest.package.license,
                    attribution=manifest.package.attribution,
                    contents=[resource.key for resource in manifest.resources],
                    requirements=manifest.requirements,
                    manifest_sha256=manifest_sha256(manifest),
                    installed=installed,
                    state=state,
                    state_reason=state_reason,
                    installed_version=installed_version,
                    update_available=bool(
                        installed_version and installed_version != manifest.package.version
                    ),
                )
            )
        return entries

    async def provenance(self, ctx: AuthContext) -> list[AppProvenance]:
        """Installed apps in this org with the resources each one owns.

        Receipts are the source of truth, so installs made before this
        endpoint existed backfill with no reinstall.
        """
        manifests = {
            receipt_key(manifest.package.id): manifest
            for manifest, _state, _reason in await catalog_entries(self.db)
        }
        manifests.update(
            {_legacy_receipt_key(manifest): manifest for manifest in manifests.values()}
        )
        apps: list[AppProvenance] = []
        seen: set[UUID] = set()
        for row in await receipts.list_for_organization(
            self.db, organization_id=ctx.organization_id
        ):
            manifest = manifests.get(row.installation_key)
            if manifest is None:
                continue
            resources = [
                InstalledResource(
                    key=resource.key,
                    kind=resource.kind,
                    id=UUID(row.resources[resource.key]["id"]),
                    name=getattr(resource, "name", getattr(resource, "title", resource.key)),
                )
                for resource in manifest.resources
                if resource.key in row.resources
            ]
            app = next((item for item in resources if item.kind == "app"), None)
            if app is None or app.id in seen:
                continue
            seen.add(app.id)
            apps.append(
                AppProvenance(
                    package_id=manifest.package.id,
                    package_name=manifest.package.name,
                    app_id=app.id,
                    app_title=app.name,
                    resources=resources,
                )
            )
        return apps

    async def package_or_404(self, package_id: str, version: str | None = None) -> PackageManifest:
        manifest = await resolve_manifest(self.db, package_id, version)
        if manifest is None:
            raise BadRequestError(message="Package not found", details={"package_id": package_id})
        findings = [*scrub_findings(manifest), *secret_findings(manifest)]
        if findings:
            raise BadRequestError(
                message="Package failed the disclosure scan", details={"findings": findings}
            )
        return manifest

    async def install(
        self, ctx: AuthContext, package_id: str, request: InstallRequest
    ) -> InstallReceipt:
        manifest = await self.package_or_404(package_id)
        if await listing_state(self.db, package_id, manifest.package.version) != "listed":
            raise BadRequestError(message="Package is not listed for install")
        plan = plan_install(manifest)
        if request.fingerprint != plan.fingerprint:
            raise ConflictError(
                message="The package changed since review",
                details={"fingerprint": plan.fingerprint},
            )
        missing = [value for value in plan.permissions if not ctx.has(Perm(value))]
        if missing or ctx.subject_id is None:
            raise AuthorizationError(
                message="You cannot install this package", details={"required": missing}
            )
        key = receipt_key(manifest.package.id)
        await receipts.lock(
            self.db, organization_id=ctx.organization_id, user_id=ctx.subject_id, key=key
        )
        existing = await receipts.get(
            self.db, organization_id=ctx.organization_id, user_id=ctx.subject_id, key=key
        )
        if existing is not None:
            installed_version = existing.resources.get("__meta__", {}).get("version")
            if installed_version != manifest.package.version:
                raise ConflictError(
                    message="Package already installed; apply the update instead",
                    details={"installed_version": installed_version},
                )
            return self._receipt(manifest, existing.resources, replayed=True)

        notes: list[str] = []
        ids: dict[str, UUID] = {}
        names: dict[str, str] = {}
        columns: dict[str, dict[str, UUID]] = {}
        column_defs: dict[str, dict[str, ColumnDef]] = {}

        for resource in manifest.resources:
            if isinstance(resource, TableContent):
                table = await self._create_table(ctx, resource, ids)
                ids[resource.key] = table.id
                names[resource.key] = table.name
                columns[resource.key] = {
                    column.key: created.id
                    for column, created in zip(resource.columns, table.columns, strict=False)
                    if created.label == column.label
                }
                # Column order is preserved by create; map by label as a guard.
                by_label = {created.label: created for created in table.columns}
                columns[resource.key] = {
                    column.key: by_label[column.label].id
                    for column in resource.columns
                    if column.label in by_label
                }
                column_defs[resource.key] = {
                    column.key: by_label[column.label]
                    for column in resource.columns
                    if column.label in by_label
                }
        for resource in manifest.resources:
            if isinstance(resource, SkillContent):
                skill = None
                for suffix in ("", "-2", "-3", "-4", "-5"):
                    try:
                        skill = await SkillService(self.db).create(
                            ctx,
                            name=f"{resource.name}{suffix}",
                            description=resource.description,
                            content=resource.content,
                            category=resource.category,
                            visibility=Visibility.PRIVATE,
                        )
                        break
                    except AlreadyExistsError:
                        continue
                if skill is None:
                    raise AlreadyExistsError(message="Skill name already exists")
                ids[resource.key] = skill.id
                names[resource.key] = skill.name
        workflows: dict[str, Any] = {}
        for resource in manifest.resources:
            if isinstance(resource, WorkflowContent):
                workflow = await self._create_workflow(
                    ctx, resource, ids, columns, request.model_profile_ids, notes
                )
                workflows[resource.key] = workflow
                ids[resource.key] = workflow.id
                names[resource.key] = workflow.name
        agents: dict[str, Any] = {}
        for resource in manifest.resources:
            if isinstance(resource, AgentContent):
                agent = await self._create_agent(ctx, resource, ids, request.model_profile_ids)
                agents[resource.key] = agent
                ids[resource.key] = agent.id
                names[resource.key] = agent.name

        app_id: UUID | None = None
        for resource in manifest.resources:
            if isinstance(resource, AppContent):
                app_id = await self._create_app(
                    ctx, manifest, resource, ids, names, workflows, agents, notes
                )
                ids[resource.key] = app_id
                names[resource.key] = resource.title

        if request.include_seed:
            await self._seed(ctx, manifest, ids, columns, column_defs)
        elif manifest.seed:
            notes.append("Seed rows not installed")

        stored = {
            resource.key: {"kind": resource.kind, "id": str(ids[resource.key])}
            for resource in manifest.resources
            if resource.key in ids
        }
        stored["__meta__"] = {
            "kind": "meta",
            "id": str(app_id or next(iter(ids.values()))),
            "version": manifest.package.version,
            "manifest": manifest_snapshot(manifest),
        }
        await receipts.create(
            self.db,
            organization_id=ctx.organization_id,
            user_id=ctx.subject_id,
            key=key,
            manifest_hash=plan.manifest_sha256,
            resources=stored,
        )
        await record_audit(
            self.db,
            actor_user_id=ctx.subject_id,
            organization_id=ctx.organization_id,
            action="marketplace.installed",
            target_type="marketplace_package",
            target_id=manifest.package.id,
            details={
                "version": manifest.package.version,
                "manifest_sha256": plan.manifest_sha256,
                "resources": sorted(stored),
            },
        )
        receipt = self._receipt(manifest, stored, replayed=False)
        receipt.app_id = app_id
        receipt.notes = notes
        return receipt

    def _receipt(
        self, manifest: PackageManifest, stored: dict[str, dict[str, str]], *, replayed: bool
    ) -> InstallReceipt:
        resources = [
            InstalledResource(
                key=resource.key,
                kind=resource.kind,
                id=UUID(stored[resource.key]["id"]),
                name=getattr(resource, "name", getattr(resource, "title", resource.key)),
            )
            for resource in manifest.resources
            if resource.key in stored
        ]
        app_id = next((item.id for item in resources if item.kind == "app"), None)
        return InstallReceipt(
            package_id=manifest.package.id,
            version=manifest.package.version,
            manifest_sha256=manifest_sha256(manifest),
            resources=resources,
            app_id=app_id,
            replayed=replayed,
        )

    async def _create_table(
        self, ctx: AuthContext, resource: TableContent, ids: dict[str, UUID]
    ) -> Any:
        service = VirtualTableService(self.db)
        name = resource.name
        for attempt in range(1, 20):
            try:
                return await service.create_table(
                    ctx,
                    TableCreate(
                        name=name,
                        description=resource.description,
                        visibility="private",
                        columns=[
                            package_column_input(
                                column, link_table_id=ids.get(column.link_table_key or "")
                            )
                            for column in resource.columns
                        ],
                    ),
                )
            except Exception as error:  # name collision: suffix and retry
                if "already" not in str(error).lower() and attempt > 1:
                    raise
                if attempt == 19:
                    raise
                name = f"{resource.name} ({attempt + 1})"
        raise AssertionError("unreachable")

    def _resolve(
        self,
        value: Any,
        ids: dict[str, UUID],
        columns: dict[str, dict[str, UUID]],
        models: dict[str, UUID],
        notes: list[str],
    ) -> Any:
        if isinstance(value, dict):
            return {
                key: self._resolve(item, ids, columns, models, notes) for key, item in value.items()
            }
        if isinstance(value, list):
            return [self._resolve(item, ids, columns, models, notes) for item in value]
        if not isinstance(value, str):
            return value

        def replace(match: re.Match[str]) -> str:
            kind, reference = match.group(1), match.group(2)
            if kind == "column":
                table_key, _, column_key = reference.rpartition(":")
                found = columns.get(table_key, {}).get(column_key)
            elif kind == "model":
                found = models.get(reference)
                if found is None:
                    notes.append(f"Model requirement {reference} not supplied")
                    return "00000000-0000-0000-0000-000000000000"
            else:
                found = ids.get(reference)
            if found is None:
                raise BadRequestError(
                    message="Package reference cannot be rewired",
                    details={"reference": match.group(0)},
                )
            return str(found)

        return _PLACEHOLDER.sub(replace, value)

    def _graph(
        self,
        resource: WorkflowContent,
        ids: dict[str, UUID],
        columns: dict[str, dict[str, UUID]],
        models: dict[str, UUID],
        notes: list[str],
    ) -> dict[str, Any]:
        template = resource.graph
        template_nodes = _graph_objects(template, "nodes")
        node_ids = {str(_graph_field(node, "key")): uuid4() for node in template_nodes}
        nodes = []
        for node in template_nodes:
            config = self._resolve(node.get("config", {}), ids, columns, models, notes)
            # Table pins name the cloned table and its first schema version.
            table_key = config.pop("table_key", None) if isinstance(config, dict) else None
            if table_key:
                if not isinstance(table_key, str) or table_key not in ids:
                    raise BadRequestError(
                        message="Package reference cannot be rewired",
                        details={"reference": str(table_key)},
                    )
                config["table"] = {
                    "kind": "table",
                    "table_id": str(ids[table_key]),
                    "schema_version": 1,
                }
            nodes.append(
                {
                    "id": str(_node_id(node_ids, _graph_field(node, "key"))),
                    "definition_id": _graph_field(node, "definition_id"),
                    "definition_version": node.get("definition_version", 1),
                    "config": config,
                    "label": node.get("label"),
                    "layout": node.get("layout", {"x": 0, "y": 0}),
                    "disabled": bool(node.get("disabled", False)),
                    **({"policy": node["policy"]} if isinstance(node.get("policy"), dict) else {}),
                }
            )
        edges = [
            {
                "id": str(uuid4()),
                "source_node_id": str(_node_id(node_ids, _graph_field(edge, "source"))),
                "source_port": edge.get("source_port", "out"),
                "target_node_id": str(_node_id(node_ids, _graph_field(edge, "target"))),
                "target_port": edge.get("target_port", "in"),
            }
            for edge in _graph_objects(template, "edges")
        ]
        bindings = []
        for binding in _graph_objects(template, "bindings"):
            source_value = _graph_field(binding, "source")
            if not isinstance(source_value, dict):
                raise _malformed_graph("source")
            source: dict[str, JsonValue] = dict(source_value)
            if source.get("kind") == "node_output":
                source["node_id"] = str(_node_id(node_ids, _graph_field(source, "node")))
                del source["node"]
            if source.get("kind") == "template":
                parts_value = source.get("parts", [])
                if not isinstance(parts_value, list):
                    raise _malformed_graph("parts")
                parts: list[JsonValue] = []
                for part in parts_value:
                    if isinstance(part, dict) and part.get("kind") == "node_output":
                        rewritten = {
                            **part,
                            "node_id": str(_node_id(node_ids, _graph_field(part, "node"))),
                        }
                        del rewritten["node"]
                        part = rewritten
                    parts.append(part)
                source["parts"] = parts
            resolved_source = self._resolve(source, ids, columns, models, notes)
            bindings.append(
                {
                    "target_node_id": str(_node_id(node_ids, _graph_field(binding, "target"))),
                    "target_field": _graph_field(binding, "target_field"),
                    "source": resolved_source,
                }
            )
        return {
            "entry_node_id": str(_node_id(node_ids, _graph_field(template, "entry"))),
            "nodes": nodes,
            "edges": edges,
            "bindings": bindings,
        }

    async def _create_workflow(
        self,
        ctx: AuthContext,
        resource: WorkflowContent,
        ids: dict[str, UUID],
        columns: dict[str, dict[str, UUID]],
        models: dict[str, UUID],
        notes: list[str],
    ) -> Any:
        service = WorkflowRegistryService(self.db)
        workflow = await service.create(
            ctx,
            WorkflowCreate(
                name=resource.name,
                description=resource.description,
                visibility=Visibility.PRIVATE,
            ),
        )
        graph = self._graph(resource, ids, columns, models, notes)
        return await service.update_draft(
            ctx,
            workflow.id,
            WorkflowDraftUpdate(graph=graph, expected_revision=workflow.draft_revision),
        )

    async def _create_agent(
        self,
        ctx: AuthContext,
        resource: AgentContent,
        ids: dict[str, UUID],
        models: dict[str, UUID],
    ) -> Any:
        capabilities = [
            CapabilityBindingSpec(id=capability) for capability in resource.capabilities
        ]
        if resource.workflow_keys:
            capabilities.append(
                CapabilityBindingSpec(
                    id="workflows",
                    config={"workflow_ids": [str(ids[key]) for key in resource.workflow_keys]},
                )
            )
        spec = AgentSpec(
            name=resource.name,
            description=resource.description,
            instructions=resource.instructions,
            model_profile_id=models.get(resource.model_requirement or ""),
            capabilities=capabilities,
            skill_ids=[ids[key] for key in resource.skill_keys],
            table_bindings=[
                TableGrant(
                    table_id=ids[key],
                    operations=(TableOperation.READ, TableOperation.CREATE, TableOperation.UPDATE),
                )
                for key in resource.table_keys
            ],
        )
        return await AgentRegistryService(self.db).create(
            ctx, spec, visibility=Visibility.PRIVATE, choose_model=False
        )

    async def _create_app(
        self,
        ctx: AuthContext,
        manifest: PackageManifest,
        resource: AppContent,
        ids: dict[str, UUID],
        names: dict[str, str],
        workflows: dict[str, Any],
        agents: dict[str, Any],
        notes: list[str],
    ) -> UUID:
        # App actions start published manual workflows / published agents.
        # Unattended workflows stay drafts with triggers off, per design, and
        # are left out of the page's declared actions.
        action_keys: list[str] = []
        for action in resource.actions:
            if action.workflow_key:
                workflow = workflows[action.workflow_key]
                workflow_resource = manifest.resource(action.workflow_key)
                if not isinstance(workflow_resource, WorkflowContent):
                    raise BadRequestError(
                        message="Package reference cannot be rewired",
                        details={"reference": action.workflow_key},
                    )
                entry = next(
                    (
                        node
                        for node in _graph_objects(workflow_resource.graph, "nodes")
                        if node.get("key") == workflow_resource.graph.get("entry")
                    ),
                    {},
                )
                definition_id = entry.get("definition_id")
                if definition_id is not None and not isinstance(definition_id, str):
                    raise _malformed_graph("definition_id")
                if definition_id in _UNATTENDED:
                    notes.append(
                        f"Workflow {names[action.workflow_key]} installed as draft; "
                        "enable its trigger to use it"
                    )
                    continue
                published_workflow = await WorkflowRegistryService(self.db).publish(
                    ctx,
                    workflow.id,
                    WorkflowPublish(expected_revision=workflow.draft_revision),
                )
                workflows[action.workflow_key] = published_workflow
                action_keys.append(action.workflow_key)
            elif action.agent_key:
                agent = agents[action.agent_key]
                await AgentRegistryService(self.db).publish(ctx, agent.id)
                action_keys.append(action.agent_key)
        sources = app_page_sources(manifest, resource, ids, action_keys=action_keys)
        published = await publish_with(
            self.db,
            organization_id=ctx.organization_id,
            agent_id=ids[resource.agent_key],
            owner_user_id=ctx.subject_id,
            run_id=None,
            name=resource.name,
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
        return published.artifact_id

    async def _seed(
        self,
        ctx: AuthContext,
        manifest: PackageManifest,
        ids: dict[str, UUID],
        columns: dict[str, dict[str, UUID]],
        column_defs: dict[str, dict[str, ColumnDef]],
    ) -> None:
        service = VirtualTableService(self.db)
        for seed in manifest.seed:
            rows = [
                {
                    str(columns[seed.table_key][key]): _seed_cell_value(
                        column_defs[seed.table_key][key], value
                    )
                    for key, value in row.items()
                    if key in columns.get(seed.table_key, {})
                }
                for row in seed.rows[:100]
            ]
            if rows:
                result = await service.create_records(
                    ctx,
                    ids[seed.table_key],
                    RecordBatchCreate(records=[RecordCreate(values=row) for row in rows]),
                )
                if result.failed:
                    raise BadRequestError(
                        message="Seed rows could not be installed",
                        details={
                            "failed": len(result.failed),
                            "failures": [
                                {
                                    "index": failure.index,
                                    "code": failure.code,
                                    "message": failure.message,
                                }
                                for failure in result.failed
                            ],
                        },
                    )
