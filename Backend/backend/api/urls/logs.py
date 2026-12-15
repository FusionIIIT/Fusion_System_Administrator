from django.urls import path

from ..views import logs

urlpatterns = [
    path("logs/overview/", logs.overview, name="logs-overview"),
    path("logs/issues/", logs.issue_list, name="logs-issues"),
    path("logs/issues/<int:pk>/", logs.issue_detail, name="logs-issue"),
    path("logs/issues/<int:pk>/status/", logs.issue_status, name="logs-issue-status"),
    path("logs/events/", logs.event_list, name="logs-events"),
    path("logs/requests/", logs.request_list, name="logs-requests"),
    path("logs/security/", logs.security, name="logs-security"),
    path("logs/activity/", logs.activity, name="logs-activity"),
    path("logs/tail/", logs.tail, name="logs-tail"),
    path("logs/health/", logs.health, name="logs-health"),
]
