from django.urls import path
from .views import GetWordImageView, ReportInvalidImageView, CommunityImageUploadView
from .tts_views import TriggerTTSView, BatchTTSStatusView, BatchTriggerTTSView, DirectTTSStreamView

urlpatterns = [
    path('image/report/', ReportInvalidImageView.as_view(), name='report_invalid_image'),
    path('image/community/upload/', CommunityImageUploadView.as_view(), name='community_image_upload'),
    path('image/<str:lang>/<uuid:word_id>/', GetWordImageView.as_view(), name='get_word_image'),
    path('tts/', TriggerTTSView.as_view(), name='trigger_tts_generation'),
    path('tts/stream/', DirectTTSStreamView.as_view(), name='direct_tts_stream'),
    path('tts/batch-status/', BatchTTSStatusView.as_view(), name='batch_tts_status'),
    path('tts/batch-trigger/', BatchTriggerTTSView.as_view(), name='batch_tts_trigger'),
]
