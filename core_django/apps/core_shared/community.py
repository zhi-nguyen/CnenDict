import re
from typing import Optional

from django.conf import settings
from django.http import JsonResponse
from rest_framework import status
from rest_framework.response import Response

from apps.core_shared.errors import build_error_payload, build_error_response

COMMUNITY_MODE_DISABLED = "disabled"
COMMUNITY_MODE_ENABLE = "enable"
_ENABLED_VALUES = frozenset({COMMUNITY_MODE_ENABLE, "enabled"})

ERROR_CODE_COMMUNITY_DISABLED = "CommunityDisabled"
PUBLIC_MSG_COMMUNITY_DISABLED = "Tính năng chưa hoạt động."

COMMUNITY_API_PREFIXES = (
    "/api/v1/community/",
    "/api/v1/leaderboard/",
    "/api/v1/media/image/community/",
)

_MULTI_SLASH_RE = re.compile(r"/+")


def normalize_community_mode(raw_value: Optional[str]) -> str:
    """Normalize a COMMUNITY_MODE env value to 'enable' or 'disabled'."""
    normalized = (raw_value or "").strip().lower()
    if normalized in _ENABLED_VALUES:
        return COMMUNITY_MODE_ENABLE
    return COMMUNITY_MODE_DISABLED


def get_community_mode() -> str:
    """Return the active community mode ('enable' or 'disabled')."""
    raw_mode = getattr(settings, "COMMUNITY_MODE", COMMUNITY_MODE_DISABLED)
    return normalize_community_mode(raw_mode)


def is_community_enabled() -> bool:
    """Return True when community, leaderboard, and community uploads are enabled."""
    return get_community_mode() == COMMUNITY_MODE_ENABLE


def is_community_api_path(path: str) -> bool:
    """Return True when request path targets a community-related API endpoint."""
    collapsed = _MULTI_SLASH_RE.sub("/", path or "")
    normalized = collapsed if collapsed.endswith("/") else f"{collapsed}/"
    return normalized.startswith(COMMUNITY_API_PREFIXES)


def build_community_disabled_response() -> Response:
    """Return a consistent DRF HTTP 503 response when community is disabled."""
    return build_error_response(
        error_code=ERROR_CODE_COMMUNITY_DISABLED,
        message=PUBLIC_MSG_COMMUNITY_DISABLED,
        status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
    )


def build_community_disabled_json_response() -> JsonResponse:
    """Return a lightweight Django JsonResponse HTTP 503 for middleware gating."""
    payload = build_error_payload(
        error_code=ERROR_CODE_COMMUNITY_DISABLED,
        message=PUBLIC_MSG_COMMUNITY_DISABLED,
    )
    return JsonResponse(
        payload,
        status=status.HTTP_503_SERVICE_UNAVAILABLE,
    )
