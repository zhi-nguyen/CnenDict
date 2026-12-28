import os
import logging
import datetime
from django.utils import timezone
from django.core.cache import cache
from django.core.files.base import ContentFile
from celery import shared_task
from apps.core_shared.errors import log_and_mask
from core_project.ws_utils import ws_notify
from .models import PDFExportTask
from .services.pdf_service import render_pdf_buffer

logger = logging.getLogger(__name__)

MSG_PDF_EXPORT_FAILED = "Có lỗi xảy ra trong quá trình xuất PDF. Vui lòng thử lại sau."


@shared_task(bind=True, max_retries=2, default_retry_delay=10)
def generate_pdf_task(self, task_id, notebook_id, user_id, words_data, safe_options, rate_limit_key, **kwargs):
    logger.info(f"Starting PDF generation task: {task_id}")
    
    try:
        task = PDFExportTask.objects.get(id=task_id)
    except PDFExportTask.DoesNotExist:
        logger.error(f"PDFExportTask {task_id} not found.")
        return {"error": "Task not found"}

    task.status = 'PROCESSING'
    task.save(update_fields=['status'])

    try:
        pdf_buffer = render_pdf_buffer(
            title=task.notebook.name,
            words=words_data,
            options=safe_options,
        )
        task.pdf_file.save(
            f"notebook_{notebook_id}_{str(task_id)[:8]}.pdf",
            ContentFile(pdf_buffer.read()),
        )

        task.status = 'COMPLETED'
        task.save(update_fields=['status', 'pdf_file'])
        
        logger.info(f"Successfully generated PDF for task: {task_id}")

        # Send WebSocket notification
        from django.utils import timezone
        from datetime import timedelta
        
        pdf_expires_at = timezone.now() + timedelta(hours=1)

        ws_notify(
            user_id=user_id,
            event_type='pdf_complete',
            title='Xuất vở tập viết PDF thành công!',
            payload={
                'task_id': str(task_id),
                'notebook_id': notebook_id,
                'status': 'COMPLETED',
                'download_url': f'/notes/notebooks/export-pdf/download/{task_id}/',
                'expires_at': pdf_expires_at.isoformat(),
            },
            expires_at=pdf_expires_at,
        )

        return {"status": "success", "task_id": str(task_id)}

    except Exception as exc:
        error_id = log_and_mask(logger, exc, f"Error generating PDF for task {task_id}")

        # Check if the rate limit key exists before decrementing to prevent negative OOM/bypass values
        if rate_limit_key and cache.get(rate_limit_key) is not None:
            cache.decr(rate_limit_key)

        task.status = 'FAILED'
        task.error_message = MSG_PDF_EXPORT_FAILED
        task.save(update_fields=['status', 'error_message'])

        # Send WebSocket notification
        ws_notify(
            user_id=user_id,
            event_type='pdf_failed',
            title='Xuất vở tập viết PDF thất bại',
            payload={
                'task_id': str(task_id),
                'notebook_id': notebook_id,
                'status': 'FAILED',
                'error': MSG_PDF_EXPORT_FAILED,
                'error_id': error_id,
            }
        )

        return {"status": "failed", "error": MSG_PDF_EXPORT_FAILED, "error_id": error_id}


@shared_task(name="apps.notes.tasks.purge_old_pdf_exports_task")
def purge_old_pdf_exports_task():
    """
    Tự động rà soát và giải phóng không gian lưu trữ bằng cách xóa các tệp PDF 
    và bản ghi tác vụ đã hoàn tất hoặc thất bại có vòng đời quá 24 giờ.
    """
    expiry_time = timezone.now() - datetime.timedelta(hours=24)
    
    old_tasks = PDFExportTask.objects.filter(
        created_at__lt=expiry_time,
        status__in=['COMPLETED', 'FAILED']
    )
    
    count = 0
    for task in old_tasks:
        if task.pdf_file:
            # save=False prevents triggering an unnecessary model save during deletion
            task.pdf_file.delete(save=False) 
            
        task.delete()
        count += 1
        
    return f"Tiến trình hoàn tất: Đã giải phóng {count} tệp PDF quá hạn."
