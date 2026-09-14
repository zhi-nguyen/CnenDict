import logging
from django.db import DatabaseError
from rest_framework.views import exception_handler
from rest_framework.response import Response
from rest_framework import status

logger = logging.getLogger("core_project.exceptions")

def custom_exception_handler(exc, context):
    """
    Custom exception handler for REST framework.
    Guarantees clean JSON output for infrastructure and database exceptions to prevent frontend crashes,
    while securely logging full tracebacks on the server.
    """
    response = exception_handler(exc, context)

    # Return structured JSON for unhandled infrastructure/runtime errors
    if response is None:
        request = context.get('request')
        view = context.get('view')
        view_name = view.__class__.__name__ if view else "UnknownView"
        path = request.path if request else "UnknownPath"
        method = request.method if request else "UnknownMethod"

        logger.error(
            f"❌ Unhandled Exception in view {view_name} on {method} {path}: {exc}",
            exc_info=True
        )

        exc_class_name = exc.__class__.__name__
        
        if isinstance(exc, DatabaseError) or "database" in exc_class_name.lower() or "operationalerror" in exc_class_name.lower():
            response = Response({
                "error": "DatabaseUnavailable",
                "message": "Dịch vụ tạm thời không khả dụng do sự cố kết nối cơ sở dữ liệu."
            }, status=status.HTTP_503_SERVICE_UNAVAILABLE)
            
        elif "connectionerror" in exc_class_name.lower() or "redis" in exc_class_name.lower():
            response = Response({
                "error": "CacheServiceUnavailable",
                "message": "Dịch vụ tạm thời không khả dụng do sự cố hệ thống bộ nhớ đệm."
            }, status=status.HTTP_503_SERVICE_UNAVAILABLE)
            
        else:
            response = Response({
                "error": "InternalServerError",
                "message": "Đã xảy ra lỗi nội bộ trong hệ thống. Vui lòng liên hệ quản trị viên."
            }, status=status.HTTP_500_INTERNAL_SERVER_ERROR)

    return response
