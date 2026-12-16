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
    path("logs/activity-users/", logs.activity_users, name="logs-activity-users"),
    path("logs/activity-person/", logs.activity_person, name="logs-activity-person"),
    path("logs/changes/", logs.change_list, name="logs-changes"),
    path("logs/record-history/", logs.record_history, name="logs-record-history"),
    path("logs/audit-health/", logs.audit_health, name="logs-audit-health"),
]
