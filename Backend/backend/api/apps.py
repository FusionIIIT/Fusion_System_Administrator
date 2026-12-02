from django.apps import AppConfig


class ApiConfig(AppConfig):
    default_auto_field = "django.db.models.BigAutoField"
    name = "api"

    # No scheduler starts here. Every gunicorn worker runs ready(), so a
    # scheduler started here would run each backup once per worker. Scheduled
    # backups are run by `manage.py run_backup_scheduler` (see api/scheduler.py).
