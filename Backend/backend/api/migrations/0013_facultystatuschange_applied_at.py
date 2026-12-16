import datetime

from django.db import migrations, models, router
from django.db.models import F


IST = datetime.timezone(datetime.timedelta(hours=5, minutes=30))


def mark_existing_applied(apps, schema_editor):
    """Changes recorded under the old record-only rule and already in effect
    count as applied, so deploying this changes no one's login. Ones dated
    after today stay upcoming: they show with a Cancel link and are applied on
    their date unless cancelled."""
    alias = schema_editor.connection.alias if schema_editor else "system_db"
    model = apps.get_model("api", "FacultyStatusChange")
    if not router.allow_migrate_model(alias, model):
        return  # the table lives in system_db only
    today = datetime.datetime.now(datetime.timezone.utc).astimezone(IST).date()
    model.objects.using(alias).filter(applied_at__isnull=True, effective_from__lte=today).update(
        applied_at=F("created_at"))


class Migration(migrations.Migration):

    dependencies = [
        ("api", "0012_audit"),
    ]

    operations = [
        migrations.AddField(
            model_name="facultystatuschange",
            name="applied_at",
            field=models.DateTimeField(blank=True, null=True),
        ),
        migrations.AddField(
            model_name="facultystatuschange",
            name="cancelled_at",
            field=models.DateTimeField(blank=True, null=True),
        ),
        migrations.AddField(
            model_name="facultystatuschange",
            name="cancelled_by",
            field=models.CharField(blank=True, default="", max_length=150),
        ),
        migrations.RunPython(mark_existing_applied, migrations.RunPython.noop),
    ]
