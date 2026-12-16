from django.db import models

# Stored code and the label the admin sees, in dropdown order. "Other" is
# last; its wording comes from other_text.
STATUS_CHOICES = [
    ("IN_SERVICE", "In Service"),
    ("ON_LIEN", "On Lien"),
    ("ON_DEPUTATION", "On Deputation"),
    ("ON_SABBATICAL", "On Sabbatical"),
    ("ON_STUDY_LEAVE", "On Study Leave"),
    ("ON_EOL", "On Extraordinary Leave"),
    ("ON_LONG_LEAVE", "On Long Leave (Medical/Earned)"),
    ("SUSPENDED", "Suspended"),
    ("RESIGNED", "Resigned"),
    ("RETIRED", "Retired (Superannuation)"),
    ("VOLUNTARY_RETIREMENT", "Voluntary Retirement"),
    ("DECEASED", "Deceased"),
    ("CONTRACT_ENDED", "Contract Ended"),
    ("RELIEVED", "Relieved"),
    ("REPATRIATED", "Repatriated"),
    ("TERMINATED", "Terminated"),
    ("TRANSFERRED", "Transferred"),
    ("OTHER", "Other"),
]


class FacultyStatusChange(models.Model):
    """One recorded change of a faculty member's service status.

    The status decides login (only In Service and On Lien keep it). A change
    is applied to the ERP account once its date has come (``applied_at``);
    an upcoming change can be cancelled before then (``cancelled_at``). The
    current status is the latest due, uncancelled change by effective date;
    a faculty member with none is In Service.
    """

    username = models.CharField(max_length=150, db_index=True)
    status = models.CharField(max_length=30, choices=STATUS_CHOICES)
    other_text = models.CharField(max_length=100, blank=True, default="")
    effective_from = models.DateField()
    remarks = models.CharField(max_length=255, blank=True, default="")
    changed_by = models.CharField(max_length=150, blank=True, default="")
    created_at = models.DateTimeField(auto_now_add=True)
    applied_at = models.DateTimeField(null=True, blank=True)
    cancelled_at = models.DateTimeField(null=True, blank=True)
    cancelled_by = models.CharField(max_length=150, blank=True, default="")

    class Meta:
        managed = True
        db_table = "faculty_status_changes"
        ordering = ["-created_at", "-id"]

    def __str__(self):
        return f"{self.username}: {self.status} from {self.effective_from}"
