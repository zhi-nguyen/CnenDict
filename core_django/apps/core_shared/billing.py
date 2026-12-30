from typing import Optional

from django.conf import settings
from rest_framework import status
from rest_framework.response import Response

from apps.core_shared.errors import build_error_response

BILLING_MODE_DISABLED = "disabled"
BILLING_MODE_ENABLE = "enable"
_ENABLED_VALUES = frozenset({BILLING_MODE_ENABLE, "enabled"})

ERROR_CODE_BILLING_DISABLED = "BillingDisabled"
PUBLIC_MSG_BILLING_DISABLED = (
    "Cảm ơn bạn đã sử dụng dịch vụ! "
    "Hiện tại dịch vụ mua gói và nạp thêm Linh Thạch chưa hoạt động. "
    "Vui lòng quay lại sau."
)


def normalize_billing_mode(raw_value: Optional[str]) -> str:
    """Normalize a BILLING_MODE env value to 'enable' or 'disabled'."""
    normalized = (raw_value or "").strip().lower()
    if normalized in _ENABLED_VALUES:
        return BILLING_MODE_ENABLE
    return BILLING_MODE_DISABLED


def get_billing_mode() -> str:
    """Return the active billing mode ('enable' or 'disabled')."""
    raw_mode = getattr(settings, "BILLING_MODE", BILLING_MODE_DISABLED)
    return normalize_billing_mode(raw_mode)


def is_billing_enabled() -> bool:
    """Return True when real-money billing (subscriptions and coin top-ups) is enabled."""
    return get_billing_mode() == BILLING_MODE_ENABLE


def build_billing_disabled_response() -> Response:
    """Return a consistent HTTP 503 response when billing is disabled."""
    return build_error_response(
        error_code=ERROR_CODE_BILLING_DISABLED,
        message=PUBLIC_MSG_BILLING_DISABLED,
        status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
    )
