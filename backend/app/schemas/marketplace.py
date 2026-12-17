"""App marketplace package format: logical keys only, requirements declared.

A package definition never carries source UUIDs, records, secrets or
connections. Cross-resource references are logical keys (`table/invoices`)
or placeholders (`{{table:table/invoices}}`) the installer rewires to the
cloned resources in the installer's organization.
"""

from typing import Annotated, Literal
from uuid import UUID

from pydantic import Field, JsonValue, model_validator

from app.schemas.base import BaseSchema

LogicalKey = Annotated[
    str, Field(pattern=r"^(app|table|workflow|agent|skill|view)/[a-z][a-z0-9-]{0,63}$")
]
ColumnKey = Annotated[str, Field(pattern=r"^[a-z][a-z0-9_]{0,63}$")]
RequirementKey = Annotated[str, Field(pattern=r"^[a-z][a-z0-9_]{0,63}$")]


class PackagePublisher(BaseSchema):
    display_name: str = Field(min_length=1, max_length=120)
    # Set by the server at publish for open publishing; curated packages
    # authored in the repository leave it unset.
    org: UUID | None = None


class PackageIdentity(BaseSchema):
    id: str = Field(pattern=r"^[a-z0-9]+(\.[a-z0-9-]+)+$", max_length=160)
    name: str = Field(min_length=1, max_length=120)
    version: str = Field(pattern=r"^\d+\.\d+\.\d+$")
    publisher: PackagePublisher
    license: str = Field(default="proprietary", max_length=64)
    attribution: str = Field(default="", max_length=200)
    summary: str = Field(default="", max_length=300)
    category: str = Field(default="general", max_length=64)


class ConnectionRequirement(BaseSchema):
    key: RequirementKey
    catalog_key: str = Field(min_length=1, max_length=160)
    tools: list[str] = Field(default_factory=list, max_length=50)
    scope: Literal["personal", "organization"] = "personal"


class SecretRequirement(BaseSchema):
    key: RequirementKey
    kind: str = Field(default="api_key", max_length=64)
    label: str = Field(min_length=1, max_length=120)


class ModelRequirement(BaseSchema):
    key: RequirementKey
    label: str = Field(min_length=1, max_length=120)
    provider: str | None = Field(default=None, max_length=64)
    model: str | None = Field(default=None, max_length=160)
    vision: bool = False


class PackageRequirements(BaseSchema):
    connections: list[ConnectionRequirement] = Field(default_factory=list, max_length=20)
    secrets: list[SecretRequirement] = Field(default_factory=list, max_length=20)
    models: list[ModelRequirement] = Field(default_factory=list, max_length=10)
    permissions: list[str] = Field(default_factory=list, max_length=30)


class TableColumnContent(BaseSchema):
    key: ColumnKey
    label: str = Field(min_length=1, max_length=120)
    type: str = Field(min_length=1, max_length=40)
    nullable: bool = True
    default: JsonValue = None
    options: list[str] = Field(default_factory=list, max_length=100)
    link_table_key: LogicalKey | None = None
    formula: str | None = Field(default=None, max_length=1000)


class TableViewContent(BaseSchema):
    key: LogicalKey
    name: str = Field(min_length=1, max_length=120)
    config: dict[str, JsonValue] = Field(default_factory=dict)


class TableContent(BaseSchema):
    kind: Literal["table"] = "table"
    key: LogicalKey
    name: str = Field(min_length=1, max_length=120)
    description: str | None = Field(default=None, max_length=2000)
    columns: list[TableColumnContent] = Field(min_length=1, max_length=100)
    views: list[TableViewContent] = Field(default_factory=list, max_length=20)


class WorkflowContent(BaseSchema):
    kind: Literal["workflow"] = "workflow"
    key: LogicalKey
    name: str = Field(min_length=1, max_length=128)
    description: str | None = Field(default=None, max_length=2000)
    # Graph template: node ids are logical node keys, resource pins are
    # placeholders the installer rewires. See services/marketplace/install.py.
    graph: dict[str, JsonValue]


class AgentContent(BaseSchema):
    kind: Literal["agent"] = "agent"
    key: LogicalKey
    name: str = Field(min_length=1, max_length=128)
    description: str | None = Field(default=None, max_length=1000)
    instructions: str = Field(default="", max_length=100_000)
    skill_keys: list[LogicalKey] = Field(default_factory=list, max_length=20)
    table_keys: list[LogicalKey] = Field(default_factory=list, max_length=20)
    workflow_keys: list[LogicalKey] = Field(default_factory=list, max_length=20)
    model_requirement: RequirementKey | None = None
    capabilities: list[str] = Field(default_factory=list, max_length=30)


class SkillContent(BaseSchema):
    kind: Literal["skill"] = "skill"
    key: LogicalKey
    name: str = Field(min_length=1, max_length=120)
    description: str = Field(default="", max_length=1000)
    category: str = Field(default="general", max_length=64)
    content: str = Field(min_length=1, max_length=200_000)


class AppBindingContent(BaseSchema):
    table_key: LogicalKey
    fields: dict[str, ColumnKey]
    limit: int = Field(default=200, ge=1, le=1000)
    sort_by: ColumnKey | None = None
    sort_direction: Literal["asc", "desc"] = "desc"


class AppActionContent(BaseSchema):
    label: str = Field(min_length=1, max_length=80)
    workflow_key: LogicalKey | None = None
    agent_key: LogicalKey | None = None

    @model_validator(mode="after")
    def _one_target(self) -> AppActionContent:
        if (self.workflow_key is None) == (self.agent_key is None):
            raise ValueError("An app action names exactly one workflow or agent")
        return self


class AppContent(BaseSchema):
    kind: Literal["app"] = "app"
    key: LogicalKey
    name: str = Field(min_length=1, max_length=64)
    title: str = Field(min_length=1, max_length=200)
    media_type: Literal["text/html", "text/markdown"] = "text/html"
    body: str = Field(min_length=1, max_length=2_000_000)
    agent_key: LogicalKey
    bindings: dict[str, AppBindingContent] = Field(default_factory=dict, max_length=5)
    actions: list[AppActionContent] = Field(default_factory=list, max_length=10)


ResourceContent = Annotated[
    TableContent | WorkflowContent | AgentContent | SkillContent | AppContent,
    Field(discriminator="kind"),
]


class SeedRows(BaseSchema):
    table_key: LogicalKey
    rows: list[dict[str, JsonValue]] = Field(default_factory=list, max_length=100)


class PackageManifest(BaseSchema):
    format: Literal["t3os.app-package"] = "t3os.app-package"
    format_version: Literal[1] = 1
    package: PackageIdentity
    app_key: LogicalKey | None = None
    resources: list[ResourceContent] = Field(min_length=1, max_length=100)
    requirements: PackageRequirements = Field(default_factory=PackageRequirements)
    seed: list[SeedRows] = Field(default_factory=list, max_length=20)

    @model_validator(mode="after")
    def _keys(self) -> PackageManifest:
        keys = [resource.key for resource in self.resources]
        if len(keys) != len(set(keys)):
            raise ValueError("Package resources need distinct logical keys")
        for resource in self.resources:
            if not resource.key.startswith(resource.kind + "/"):
                raise ValueError(f"Resource key {resource.key} does not match its kind")
        known = set(keys)
        if self.app_key is not None and self.app_key not in known:
            raise ValueError("app_key names no resource in the package")
        for resource in self.resources:
            references: list[str] = []
            if isinstance(resource, AgentContent):
                references = [*resource.skill_keys, *resource.table_keys, *resource.workflow_keys]
            elif isinstance(resource, AppContent):
                references = [
                    resource.agent_key,
                    *(binding.table_key for binding in resource.bindings.values()),
                    *(action.workflow_key or action.agent_key or "" for action in resource.actions),
                ]
            elif isinstance(resource, TableContent):
                references = [
                    column.link_table_key for column in resource.columns if column.link_table_key
                ]
            unknown = [reference for reference in references if reference not in known]
            if unknown:
                raise ValueError(f"{resource.key} references unknown resources: {unknown}")
        return self

    def resource(self, key: str) -> ResourceContent:
        for resource in self.resources:
            if resource.key == key:
                return resource
        raise KeyError(key)


class CatalogEntry(BaseSchema):
    id: str
    name: str
    version: str
    publisher: str
    summary: str
    category: str
    license: str
    attribution: str
    contents: list[str]
    requirements: PackageRequirements
    manifest_sha256: str
    installed: bool = False
    state: str = "listed"
    state_reason: str | None = None
    installed_version: str | None = None
    update_available: bool = False


class InstallPlan(BaseSchema):
    package_id: str
    version: str
    manifest_sha256: str
    created: list[str]
    requirements: PackageRequirements
    permissions: list[str]
    seed_rows: int
    fingerprint: str


class InstallRequest(BaseSchema):
    fingerprint: str = Field(pattern=r"^[0-9a-f]{64}$")
    model_profile_ids: dict[str, UUID] = Field(default_factory=dict)
    include_seed: bool = False


class InstalledResource(BaseSchema):
    key: str
    kind: str
    id: UUID
    name: str


class InstallReceipt(BaseSchema):
    package_id: str
    version: str
    manifest_sha256: str
    resources: list[InstalledResource]
    app_id: UUID | None = None
    notes: list[str] = Field(default_factory=list)
    replayed: bool = False


class AppProvenance(BaseSchema):
    package_id: str
    package_name: str
    app_id: UUID
    app_title: str
    resources: list[InstalledResource]


class ExportPreview(BaseSchema):
    package_id: str
    version: str
    manifest_sha256: str
    resources: list[str]
    free_text_fields: list[str]
    external_urls: list[str]
    secret_findings: list[str]
    requirements: PackageRequirements


class ExportRequest(BaseSchema):
    attested: bool = False


class AppExportRequest(BaseSchema):
    package_id: str
    version: str = "1.0.0"
    publisher_name: str
    attested: bool = False
    summary: str = Field(default="", max_length=300)
    category: str = Field(default="general", max_length=64)
    license: str = Field(default="proprietary", max_length=64)
    attribution: str = Field(default="", max_length=200)


class ListingRead(BaseSchema):
    package_id: str
    name: str
    version: str
    state: str
    publisher: str
    manifest_sha256: str
    state_reason: str | None = None


class UpdateResourceDiff(BaseSchema):
    key: str
    kind: str
    change: str  # added | removed | changed | unchanged
    edited: bool = False
    destructive: bool = False
    details: list[str] = Field(default_factory=list)


class UpdatePlan(BaseSchema):
    package_id: str
    installed_version: str
    target_version: str
    manifest_sha256: str
    resources: list[UpdateResourceDiff]
    requirement_changes: list[str] = Field(default_factory=list)
    fingerprint: str


class UpdateRequest(BaseSchema):
    fingerprint: str = Field(pattern=r"^[0-9a-f]{64}$")
    # Keys the installer chose to take from the new version. Edited
    # resources default to the installer's copy when omitted.
    apply: list[str] = Field(default_factory=list, max_length=100)
    confirm_destructive: bool = False
    model_profile_ids: dict[str, UUID] = Field(default_factory=dict)


class UpdateReceipt(BaseSchema):
    package_id: str
    from_version: str
    to_version: str
    applied: list[str]
    kept: list[str]
    notes: list[str] = Field(default_factory=list)


class ListingStateRequest(BaseSchema):
    reason: str = Field(default="", max_length=500)


class UninstallRequest(BaseSchema):
    confirm_delete_rows: bool = False


class UninstallReceipt(BaseSchema):
    package_id: str
    version: str
    removed: list[str]
    kept: list[str]
    rows_kept: int = 0
    notes: list[str] = Field(default_factory=list)
