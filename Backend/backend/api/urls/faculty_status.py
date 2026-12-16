from django.urls import path

from ..views import faculty_status

urlpatterns = [
    path("faculty-status/list/", faculty_status.list_faculty, name="faculty-status-list"),
    path("faculty-status/history/", faculty_status.faculty_history, name="faculty-status-history"),
    path("faculty-status/set/", faculty_status.set_faculty_status, name="faculty-status-set"),
    path("faculty-status/change/", faculty_status.change_faculty_status, name="faculty-status-change"),
    path("faculty-status/restore/", faculty_status.restore_faculty, name="faculty-status-restore"),
    path("faculty-status/cancel/", faculty_status.cancel_faculty_status, name="faculty-status-cancel"),
]
