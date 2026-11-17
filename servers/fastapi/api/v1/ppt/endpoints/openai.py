from typing import Annotated, List

from fastapi import APIRouter, Body, Depends, HTTPException
from sqlalchemy.ext.asyncio import AsyncSession

from api.v1.auth.users import read_user_from_cookie
from models.sql.user import User
from services.database import get_async_session
from services.provider_credential_vault import CredentialVaultError
from services.provider_egress_policy import (
    EgressCategory,
    EgressPolicyError,
    validate_configured_provider_endpoint,
)
from services.provider_secure_runtime import (
    resolve_provider_secret,
    setting_credential_id,
)
from services.provider_settings import (
    REDACTED_SECRET_PLACEHOLDER,
    get_provider_settings,
)
from utils.available_models import (
    list_available_openai_compatible_models,
    normalize_openai_compatible_base_url,
)
from utils.get_env import is_disable_auth_enabled

OPENAI_ROUTER = APIRouter(prefix="/openai", tags=["OpenAI"])

_OPENAI_DEFAULT_BASE_URL = "https://api.openai.com/v1"


async def _stored_secret_for_placeholder(
    url: str, user: User | None, session: AsyncSession
) -> tuple[str, str]:
    """Return ``(url, api_key)`` for a settings page that holds only the placeholder.

    The settings API never returns a stored secret, so the form sends the
    placeholder. The stored key is used only for the endpoint it was saved for
    (the OpenAI default or the stored custom URL), and only for an admin, so a
    crafted URL can never receive it.
    """
    if not is_disable_auth_enabled() and (user is None or not user.is_superuser):
        raise HTTPException(status_code=403, detail="Admin access required")
    config = await get_provider_settings(session)
    requested = normalize_openai_compatible_base_url(url)
    if requested in {"", _OPENAI_DEFAULT_BASE_URL}:
        setting_key, endpoint_url = "OPENAI_API_KEY", _OPENAI_DEFAULT_BASE_URL
    else:
        stored_url = config.get("CUSTOM_LLM_URL")
        if (
            not isinstance(stored_url, str)
            or normalize_openai_compatible_base_url(stored_url) != requested
        ):
            raise HTTPException(
                status_code=422, detail="No stored API key for this endpoint"
            )
        setting_key, endpoint_url = "CUSTOM_LLM_API_KEY", stored_url
    configured = config.get(setting_key)
    if not isinstance(configured, str) or configured == REDACTED_SECRET_PLACEHOLDER:
        raise HTTPException(status_code=422, detail="Stored API key is missing")
    try:
        api_key = resolve_provider_secret(
            setting_credential_id(setting_key), configured
        )
        if not api_key:
            raise CredentialVaultError("credential_reference_required")
        if setting_key == "CUSTOM_LLM_API_KEY":
            endpoint_url = validate_configured_provider_endpoint(
                endpoint_url,
                category=EgressCategory.PROVIDER,
                service_id="custom-llm",
                allowlist_env="PROVIDER_CUSTOM_EGRESS_ALLOWLIST",
            ).url
    except (CredentialVaultError, EgressPolicyError) as error:
        raise HTTPException(status_code=400, detail=error.code) from error
    return endpoint_url, api_key


@OPENAI_ROUTER.post(
    "/models/available", response_model=List[str], name="get_available_openai_models"
)
async def get_available_openai_models(
    url: Annotated[str, Body()],
    api_key: Annotated[str, Body()],
    user: Annotated[User | None, Depends(read_user_from_cookie)],
    session: Annotated[AsyncSession, Depends(get_async_session)],
):
    if (api_key or "").strip() == REDACTED_SECRET_PLACEHOLDER:
        url, api_key = await _stored_secret_for_placeholder(url, user, session)
    try:
        return await list_available_openai_compatible_models(url, api_key)
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))
