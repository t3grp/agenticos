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
