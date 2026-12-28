import logging

from django.db import DatabaseError
from rest_framework import status
from rest_framework.views import exception_handler

from apps.core_shared.errors import (
    ERROR_CODE_CACHE_UNAVAILABLE,
    ERROR_CODE_DATABASE_UNAVAILABLE,
    ERROR_CODE_INTERNAL,
    PUBLIC_MSG_CACHE_UNAVAILABLE,
    PUBLIC_MSG_DATABASE_UNAVAILABLE,
    PUBLIC_MSG_INTERNAL,
    PublicError,
    build_error_response,
    log_and_mask,
)

logger = logging.getLogger("core_project.exceptions")


def custom_exception_handler(exc, context):
    """
    Custom exception handler for REST framework.
    Guarantees clean JSON output for business and infrastructure exceptions to prevent
    leaking internal details, while securely logging full tracebacks with a correlation ID.
    """
    if isinstance(exc, PublicError):
        return build_error_response(
            error_code=exc.code,
            message=exc.public_message,
            status_code=exc.status_code,
        )

    response = exception_handler(exc, context)

    # Return structured JSON for unhandled infrastructure/runtime errors
    if response is None:
        request = context.get("request")
        view = context.get("view")
        view_name = view.__class__.__name__ if view else "UnknownView"
        path = request.path if request else "UnknownPath"
        method = request.method if request else "UnknownMethod"

        error_id = log_and_mask(
            logger,
            exc,
            f"Unhandled Exception in view {view_name} on {method} {path}",
        )

        exc_class_name = exc.__class__.__name__.lower()

        if (
            isinstance(exc, DatabaseError)
            or "database" in exc_class_name
            or "operationalerror" in exc_class_name
        ):
            response = build_error_response(
                error_code=ERROR_CODE_DATABASE_UNAVAILABLE,
                message=PUBLIC_MSG_DATABASE_UNAVAILABLE,
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                error_id=error_id,
            )
        elif "connectionerror" in exc_class_name or "redis" in exc_class_name:
            response = build_error_response(
                error_code=ERROR_CODE_CACHE_UNAVAILABLE,
                message=PUBLIC_MSG_CACHE_UNAVAILABLE,
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                error_id=error_id,
            )
        else:
            response = build_error_response(
                error_code=ERROR_CODE_INTERNAL,
                message=PUBLIC_MSG_INTERNAL,
                status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
                error_id=error_id,
            )

    return response
