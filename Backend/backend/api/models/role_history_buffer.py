from django.db import models


class RoleHistoryRestoreBuffer(models.Model):
    """A copy of sysadmin_role_history taken just before a database restore.

    It lives in system_db, which a restore of the ERP database never touches,
    so the history can be merged back after pg_restore replaces the ERP's copy.
    Rows are deleted once the merge has run.
    """

    restore_id = models.UUIDField(db_index=True)
    action = models.CharField(max_length=10)
    user_id = models.BigIntegerField(null=True)
    username = models.CharField(max_length=150, null=True)
    designation_id = models.BigIntegerField(null=True)
    designation = models.CharField(max_length=50, null=True)
    working_id = models.BigIntegerField(null=True)
    working_username = models.CharField(max_length=150, null=True)
    changed_at = models.DateTimeField()
    recorded_at = models.DateTimeField()
    actor = models.CharField(max_length=150, null=True)
    app = models.CharField(max_length=64, default="")
    db_user = models.CharField(max_length=64, default="")
    note = models.CharField(max_length=255, default="")

    class Meta:
        db_table = "role_history_restore_buffer"
