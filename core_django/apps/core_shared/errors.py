import logging
import uuid
from typing import Optional

from rest_framework import status
from rest_framework.response import Response

ERROR_CODE_INTERNAL = "InternalServerError"
ERROR_CODE_DATABASE_UNAVAILABLE = "DatabaseUnavailable"
ERROR_CODE_CACHE_UNAVAILABLE = "CacheServiceUnavailable"
ERROR_CODE_BUSINESS = "BusinessError"

PUBLIC_MSG_INTERNAL = "Đã xảy ra lỗi nội bộ trong hệ thống. Vui lòng thử lại sau."
PUBLIC_MSG_DATABASE_UNAVAILABLE = (
    "Dịch vụ tạm thời không khả dụng do sự cố kết nối cơ sở dữ liệu."
)
PUBLIC_MSG_CACHE_UNAVAILABLE = (
    "Dịch vụ tạm thời không khả dụng do sự cố hệ thống bộ nhớ đệm."
)


class PublicError(Exception):
    """Exception carrying a message that is safe to display to end users."""

    def __init__(
        self,
        public_message: str,
        code: str = ERROR_CODE_BUSINESS,
        status_code: int = status.HTTP_400_BAD_REQUEST,
    ) -> None:
        super().__init__(public_message)
        self.public_message = public_message
        self.code = code
        self.status_code = status_code


def log_and_mask(
    logger: logging.Logger,
    exc: BaseException,
    context: str,
) -> str:
    """Log the full exception with traceback under a unique error_id and return that ID."""
    error_id = uuid.uuid4().hex[:12]
    logger.error("[%s] %s: %s", error_id, context, exc, exc_info=True)
    return error_id


def build_error_payload(
    error_code: str,
    message: str,
    error_id: Optional[str] = None,
) -> dict[str, str]:
    payload: dict[str, str] = {
        "error": error_code,
        "message": message,
    }
    if error_id:
        payload["error_id"] = error_id
    return payload


def build_error_response(
    error_code: str,
    message: str,
    status_code: int,
    error_id: Optional[str] = None,
) -> Response:
    return Response(
        build_error_payload(error_code=error_code, message=message, error_id=error_id),
        status=status_code,
    )
