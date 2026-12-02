from django.core.management.base import BaseCommand
from django.db import transaction

from accounts.models import AuditLog, User
from academics.models import (
    AssignmentSchedule,
    GradeLevel,
    GradingPeriod,
    SchoolProfile,
    SchoolYear,
    Section,
    Subject,
    TeacherAssignment,
)
from form137.models import Form137Record
from grades.models import Grade, GradeSubmission, GradeValidation
from students.models import Student, StudentPromotion


class Command(BaseCommand):
    help = "Reset all application data while keeping admin, registrar, and teacher login accounts."

    @transaction.atomic
    def handle(self, *args, **options):
        models_to_clear = [
            Form137Record,
            GradeValidation,
            GradeSubmission,
            Grade,
            StudentPromotion,
            Student,
            AssignmentSchedule,
            TeacherAssignment,
            GradingPeriod,
            Subject,
            Section,
            GradeLevel,
            SchoolYear,
            SchoolProfile,
            AuditLog,
        ]

        for model in models_to_clear:
            deleted_count, _ = model.objects.all().delete()
            if deleted_count:
                self.stdout.write(f"Cleared {model._meta.label}: {deleted_count}")

        removed_users, _ = User.objects.exclude(
            role__in=["admin", "registrar", "teacher"]
        ).delete()
        if removed_users:
            self.stdout.write(f"Removed non-staff user accounts: {removed_users}")

        remaining = User.objects.filter(
            role__in=["admin", "registrar", "teacher"]
        ).order_by("role", "username")

        self.stdout.write(
            self.style.SUCCESS(
                f"Data reset complete. {remaining.count()} account(s) kept:"
            )
        )
        for user in remaining:
            self.stdout.write(
                f"  - [{user.role}] {user.username} ({user.get_full_name() or 'No name'})"
            )
