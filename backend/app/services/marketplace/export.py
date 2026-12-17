"""Export an existing app and its dependency closure as a package.

Three gates: authority (edit on every included definition), schema scrubbing
(identity/authority fields and source UUIDs become logical keys or named
requirements), and disclosure (preview plus attestation, in the routes).
Published/served versions only: the served app version, published workflow
versions and the published agent spec. A resource with no published version
blocks export by name.
"""

import re
from typing import Any
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.agents.spec import AgentSpec
from app.core.exceptions import AuthorizationError, BadRequestError, NotFoundError
from app.core.permissions import AuthContext, Perm
from app.db.models.agent import Agent, AgentVersion
from app.db.models.artifact import Artifact, ArtifactVersion, ConsentState
from app.db.models.skill import Skill
from app.db.models.virtual_table import VirtualTable
from app.db.models.workflow import Workflow, WorkflowVersion
from app.schemas.marketplace import (
    AgentContent,
    AppActionContent,
    AppBindingContent,
    AppContent,
    ModelRequirement,
    PackageManifest,
    PackageRequirements,
    SkillContent,
    TableColumnContent,
    TableContent,
    WorkflowContent,
)
from app.services.access import AGENT, ARTIFACT, SKILL, TABLE, WORKFLOW, resolve_access
from app.services.file_storage import get_file_storage
from app.services.virtual_tables import VirtualTableService

_UUID = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}", re.IGNORECASE)
_IDENTITY_KEYS = frozenset(
    {
        "owner_user_id",
        "created_by",
        "created_by_user_id",
        "organization_id",
        "member_ids",
        "group_ids",
        "user_ids",
        "connection_id",
        "secret_id",
        "public_key",
        "password_hash",
        "webhook_secret",
        "error_workflow_run_as",
        "run_as_user_id",
        "approver_user_id",
        "pinned_output",
        "pin_digest",
        "base_url",
    }
)


def _slug(value: str) -> str:
    slug = re.sub(r"[^a-z0-9]+", "-", value.lower()).strip("-")
    return slug or "resource"


def _column_key(label: str) -> str:
    key = re.sub(r"[^a-z0-9]+", "_", label.lower()).strip("_")
    return key or "column"


async def _require_edit(
    db: AsyncSession, ctx: AuthContext, row: Any, perm: Perm, resource_type: Any, name: str
) -> None:
    if not await resolve_access(db, ctx, row, perm, resource_type=resource_type):
        raise AuthorizationError(
            message="Export requires edit access to every included resource",
            details={"resource": name},
        )


def _scrub(value: Any, replacements: dict[str, str]) -> Any:
    if isinstance(value, dict):
        return {
            key: _scrub(item, replacements)
            for key, item in value.items()
            if key not in _IDENTITY_KEYS
        }
    if isinstance(value, list):
        return [_scrub(item, replacements) for item in value]
    if isinstance(value, str):
        if value in replacements:
            return replacements[value]
        return _UUID.sub(
            lambda match: replacements.get(match.group(0).lower(), match.group(0)), value
        )
    return value


def _graph_template(graph: dict[str, Any], replacements: dict[str, str]) -> dict[str, Any]:
    node_keys = {
        str(node["id"]): f"node-{index + 1}" for index, node in enumerate(graph.get("nodes", []))
    }
    nodes = []
    for node in graph.get("nodes", []):
        config = _scrub(node.get("config", {}), replacements)
        table = config.pop("table", None) if isinstance(config, dict) else None
        if isinstance(table, dict) and str(table.get("table_id")) in replacements:
            config["table_key"] = (
                replacements[str(table["table_id"])].removeprefix("{{table:").removesuffix("}}")
            )
        nodes.append(
            {
                "key": node_keys[str(node["id"])],
                "definition_id": node["definition_id"],
                "definition_version": node.get("definition_version", 1),
                "label": node.get("label"),
                "layout": node.get("layout", {"x": 0, "y": 0}),
                "disabled": bool(node.get("disabled", False)),
                **({"policy": node["policy"]} if isinstance(node.get("policy"), dict) else {}),
                "config": config,
            }
        )
    edges = [
        {
            "source": node_keys[str(edge["source_node_id"])],
            "source_port": edge.get("source_port", "out"),
            "target": node_keys[str(edge["target_node_id"])],
            "target_port": edge.get("target_port", "in"),
        }
        for edge in graph.get("edges", [])
        if str(edge.get("source_node_id")) in node_keys
        and str(edge.get("target_node_id")) in node_keys
    ]
    bindings = []
    for binding in graph.get("bindings", []):
        source = _scrub(binding.get("source", {}), replacements)
        if isinstance(source, dict) and source.get("kind") == "node_output":
            source["node"] = node_keys.get(str(source.pop("node_id", "")), "")
        if isinstance(source, dict) and source.get("kind") == "template":
            parts = []
            for part in source.get("parts", []):
                if isinstance(part, dict) and part.get("kind") == "node_output":
                    part = {**part, "node": node_keys.get(str(part.pop("node_id", "")), "")}
                parts.append(part)
            source["parts"] = parts
        bindings.append(
            {
                "target": node_keys.get(str(binding.get("target_node_id")), ""),
                "target_field": binding.get("target_field"),
                "source": source,
            }
        )
    return {
        "entry": node_keys.get(str(graph.get("entry_node_id")), nodes[0]["key"] if nodes else ""),
        "nodes": nodes,
        "edges": edges,
        "bindings": bindings,
    }


async def export_app(
    db: AsyncSession,
    ctx: AuthContext,
    artifact_id: UUID,
    *,
    package_id: str,
    version: str,
    publisher_name: str,
    summary: str = "",
    category: str = "general",
    license_name: str = "proprietary",
    attribution: str = "",
) -> PackageManifest:
    artifact = await db.scalar(
        select(Artifact).where(
            Artifact.id == artifact_id, Artifact.organization_id == ctx.organization_id
        )
    )
    if artifact is None or artifact.agent_id is None:
        raise NotFoundError(message="App not found", details={"artifact_id": str(artifact_id)})
    await _require_edit(db, ctx, artifact, Perm.ARTIFACTS_EDIT, ARTIFACT, artifact.title)
    served = await db.scalar(
        select(ArtifactVersion)
        .where(
            ArtifactVersion.artifact_id == artifact.id,
            ArtifactVersion.consent_state.in_(
                [ConsentState.CONSENTED.value, ConsentState.NOT_NEEDED.value]
            ),
        )
        .order_by(ArtifactVersion.number.desc())
        .limit(1)
    )
    if served is None:
        raise BadRequestError(
            message="App has no served version to export", details={"app": artifact.title}
        )
    body = (await get_file_storage().load(served.storage_path)).decode("utf-8")

    agent = await db.scalar(
        select(Agent).where(
            Agent.id == artifact.agent_id, Agent.organization_id == ctx.organization_id
        )
    )
    if agent is None:
        raise NotFoundError(message="App agent not found")
    await _require_edit(db, ctx, agent, Perm.AGENTS_EDIT, AGENT, agent.name)
    agent_version = (
        await db.scalar(select(AgentVersion).where(AgentVersion.id == agent.current_version_id))
        if agent.current_version_id
        else None
    )
    spec_payload = agent_version.spec if agent_version else None
    if not spec_payload:
        raise BadRequestError(
            message="Agent has no published version to export", details={"agent": agent.name}
        )
    spec = AgentSpec.model_validate(spec_payload)

    resources: list[Any] = []
    replacements: dict[str, str] = (
        {str(spec.model_profile_id).lower(): "{{model:model}}"} if spec.model_profile_id else {}
    )
    table_keys: dict[UUID, str] = {}
    bindings: dict[str, AppBindingContent] = {}
    for binding in served.bindings or []:
        table_id = binding.get("table_id") or binding.get("table")
        if not table_id:
            continue
        table_uuid = UUID(str(table_id))
        if table_uuid not in table_keys:
            table = await db.scalar(
                select(VirtualTable).where(
                    VirtualTable.id == table_uuid,
                    VirtualTable.organization_id == ctx.organization_id,
                )
            )
            if table is None:
                raise BadRequestError(message="Bound table not found")
            await _require_edit(db, ctx, table, Perm.TABLES_EDIT, TABLE, table.name)
            read = await VirtualTableService(db).describe_table(ctx, table_uuid)
            key = f"table/{_slug(table.name)}"
            table_keys[table_uuid] = key
            replacements[str(table_uuid)] = "{{table:" + key + "}}"
            resources.append(
                TableContent(
                    key=key,
                    name=table.name,
                    description=table.description or "",
                    columns=[
                        TableColumnContent(
                            key=_column_key(column.label),
                            label=column.label,
                            type=column.type,
                            nullable=column.nullable,
                            options=[option.label for option in column.options],
                        )
                        for column in read.columns
                        if not column.archived
                    ],
                )
            )
        fields = binding.get("fields") or {}
        bindings[str(binding.get("name") or f"binding{len(bindings) + 1}")] = AppBindingContent(
            table_key=table_keys[table_uuid],
            fields={
                str(field): _column_key(str(label))
                for field, label in (fields.items() if isinstance(fields, dict) else [])
            }
            or {"title": "title"},
        )

    workflow_keys: dict[UUID, str] = {}
    actions: list[AppActionContent] = []
    for action in served.actions or []:
        workflow_id = action.get("workflow_id")
        if not workflow_id:
            continue
        workflow_uuid = UUID(str(workflow_id))
        workflow = await db.scalar(
            select(Workflow).where(
                Workflow.id == workflow_uuid,
                Workflow.organization_id == ctx.organization_id,
            )
        )
        if workflow is None:
            raise BadRequestError(message="Action workflow not found")
        await _require_edit(db, ctx, workflow, Perm.WORKFLOWS_EDIT, WORKFLOW, workflow.name)
        published = await db.scalar(
            select(WorkflowVersion)
            .where(WorkflowVersion.workflow_id == workflow.id)
            .order_by(WorkflowVersion.version.desc())
            .limit(1)
        )
        if published is None:
            raise BadRequestError(
                message="Workflow has no published version to export",
                details={"workflow": workflow.name},
            )
        key = f"workflow/{_slug(workflow.name)}"
        workflow_keys[workflow_uuid] = key
        replacements[str(workflow_uuid)] = "{{workflow:" + key + "}}"
        resources.append(
            WorkflowContent(
                key=key,
                name=workflow.name,
                description=workflow.description,
                graph=_graph_template(published.graph, replacements),
            )
        )
        actions.append(
            AppActionContent(label=str(action.get("label") or workflow.name), workflow_key=key)
        )

    skill_keys: list[str] = []
    for skill_id in spec.skill_ids:
        skill = await db.scalar(
            select(Skill).where(Skill.id == skill_id, Skill.organization_id == ctx.organization_id)
        )
        if skill is None:
            continue
        await _require_edit(db, ctx, skill, Perm.SKILLS_EDIT, SKILL, skill.name)
        key = f"skill/{_slug(skill.name)}"
        skill_keys.append(key)
        resources.append(
            SkillContent(
                key=key,
                name=skill.name,
                description=skill.description or "",
                category=skill.category or "general",
                content=skill.content,
            )
        )

    agent_key = f"agent/{_slug(agent.name)}"
    resources.append(
        AgentContent(
            key=agent_key,
            name=agent.name,
            description=spec.description,
            instructions=spec.instructions,
            skill_keys=skill_keys,
            table_keys=list(table_keys.values()),
            workflow_keys=list(workflow_keys.values()),
            model_requirement="model" if spec.model_profile_id else None,
            capabilities=[capability.id for capability in spec.capabilities],
        )
    )
    app_key = f"app/{artifact.name}"
    if served.media_type not in ("text/html", "text/markdown"):
        # The ck_artifact_version_media_type CHECK makes this
        # unreachable; refuse rather than export an untyped body.
        raise BadRequestError(
            message="App version has an unsupported media type",
            details={"app": artifact.title, "media_type": served.media_type},
        )
    resources.append(
        AppContent(
            key=app_key,
            name=artifact.name,
            title=artifact.title,
            media_type=served.media_type,
            body=_scrub(body, replacements),
            agent_key=agent_key,
            bindings=bindings,
            actions=actions,
        )
    )
    return PackageManifest.model_validate(
        {
            "package": {
                "id": package_id,
                "name": artifact.title,
                "version": version,
                "publisher": {"display_name": publisher_name, "org": str(ctx.organization_id)},
                "summary": summary,
                "category": category,
                "license": license_name,
                "attribution": attribution,
            },
            "app_key": app_key,
            "resources": [resource.model_dump(mode="json") for resource in resources],
            "requirements": PackageRequirements(
                models=[ModelRequirement(key="model", label="Model")]
                if spec.model_profile_id
                else []
            ).model_dump(mode="json"),
        }
    )
