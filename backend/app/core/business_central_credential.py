"""One Business Central company's app-only credential, sealed with its pinned scope.

Tenant, environment and company are part of the credential, not run input: a
workflow or agent can never redirect a connection at another company. The
client secret is a :data:`SealedStr`, so it masks in every repr and only
serialises on the way into the organization vault.
"""

from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, SecretStr, field_validator

from app.core.secret_kinds import SealedStr


class BusinessCentralCredential(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    tenant_id: UUID
    environment: str = Field(
        min_length=1,
        max_length=64,
        pattern=r"^[A-Za-z0-9][A-Za-z0-9_-]*$",
        description="Business Central environment name, for example Production or Sandbox.",
    )
    company_id: UUID
    client_id: UUID
    client_secret: SealedStr = Field(min_length=8, max_length=512)

    @field_validator("client_secret")
    @classmethod
    def _secret(cls, value: SecretStr) -> SecretStr:
        if any(ord(char) < 33 or ord(char) > 126 for char in value.get_secret_value()):
            raise ValueError("Use a printable ASCII client secret without whitespace")
        return value

    @property
    def api_base(self) -> str:
        """The company-scoped standard API v2.0 base; hosts are code-owned."""
        return (
            f"https://api.businesscentral.dynamics.com/v2.0/{self.tenant_id}"
            f"/{self.environment}/api/v2.0/companies({self.company_id})"
        )

    @property
    def token_url(self) -> str:
        return f"https://login.microsoftonline.com/{self.tenant_id}/oauth2/v2.0/token"


class BusinessCentralSettings(BaseModel):
    """Per-connection parameters an organization edits in the console.

    Defaults preserve the connector's original behaviour. Bounds are platform
    ceilings (memory and abuse limits); within them every value is an
    organization parameter, never an environment flag or a redeploy.
    ``reference_fields`` narrows the code-owned field allowlist per operation;
    it can never widen it.
    """

    model_config = ConfigDict(extra="forbid", frozen=True)

    request_timeout_seconds: float = Field(default=30, gt=0, le=120)
    read_retries: int = Field(default=0, ge=0, le=3)
    max_response_bytes: int = Field(default=8_000_000, ge=10_000, le=32_000_000)
    max_attachment_bytes: int = Field(default=7_500_000, ge=1, le=7_500_000)
    max_lines: int = Field(default=500, ge=1, le=500)
    max_dimensions: int = Field(default=1000, ge=0, le=1000)
    reference_top: int = Field(default=100, ge=1, le=500)
    max_reference_rows: int = Field(default=500, ge=1, le=500)
    reference_fields: dict[str, list[str]] = Field(default_factory=dict, max_length=6)
