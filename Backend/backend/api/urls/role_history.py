from django.urls import path

from ..views import role_history

urlpatterns = [
    path("role-history/", role_history.list_role_history, name="role-history-list"),
]
