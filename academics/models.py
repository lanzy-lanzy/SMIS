from django.db import models, transaction
from accounts.models import User


VALUES_EDUCATION_NAME = 'GRMC/Values Education'


class SchoolProfile(models.Model):
    DEFAULT_PRINCIPAL_NAME = 'EUGENE A. BATILONG'

    id = models.PositiveSmallIntegerField(primary_key=True, default=1, editable=False)
    principal_name = models.CharField(max_length=100, default=DEFAULT_PRINCIPAL_NAME)

    class Meta:
        constraints = [
            models.CheckConstraint(condition=models.Q(id=1), name='single_school_profile'),
        ]

    @classmethod
    def current(cls):
        return cls.objects.filter(pk=1).first() or cls()


class SchoolYear(models.Model):
    name = models.CharField(max_length=20)
    is_current = models.BooleanField(default=False)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['-name']

    def __str__(self):
        return self.name

    def find_section_carryover_source(self, preferred_source=None, previous_only=False):
        """Return the best school year to copy sections from, or None.

        Prefers the most recent earlier school year (name < self.name) with sections.
        When previous_only is False, falls back to any other school year with sections.
        """
        if preferred_source and preferred_source.pk != self.pk and preferred_source.sections.exists():
            return preferred_source
        earlier = (
            SchoolYear.objects.exclude(pk=self.pk)
            .filter(name__lt=self.name, sections__isnull=False)
            .distinct()
            .order_by('-name', '-created_at')
            .first()
        )
        if earlier or previous_only:
            return earlier
        return (
            SchoolYear.objects.exclude(pk=self.pk)
            .filter(sections__isnull=False)
            .distinct()
            .order_by('-is_current', '-name', '-created_at')
            .first()
        )

    def carry_over_sections(self, source_year=None, only_if_empty=True):
        """Copy sections from source_year into this school year.

        Returns (created_count, resolved_source_year). When only_if_empty is True,
        does nothing if this school year already has sections so switching school
        years never undoes CRUD edits or deletions.
        """
        if not self.pk:
            return 0, None
        if only_if_empty and self.sections.exists():
            return 0, None

        source = self.find_section_carryover_source(preferred_source=source_year)
        if not source:
            return 0, None

        existing_keys = set(
            self.sections.values_list('name', 'grade_level_id')
        )
        new_sections = [
            Section(
                name=section.name,
                grade_level_id=section.grade_level_id,
                school_year=self,
                adviser_id=section.adviser_id,
            )
            for section in source.sections.all()
            if (section.name, section.grade_level_id) not in existing_keys
        ]
        if not new_sections:
            return 0, source

        Section.objects.bulk_create(new_sections, ignore_conflicts=True)
        return len(new_sections), source

    def save(self, *args, **kwargs):
        with transaction.atomic():
            was_current = False
            previous_current = None
            if self.pk:
                was_current = SchoolYear.objects.filter(pk=self.pk, is_current=True).exists()
            if self.is_current:
                previous_current = (
                    SchoolYear.objects.filter(is_current=True)
                    .exclude(pk=self.pk)
                    .first()
                )
                SchoolYear.objects.filter(is_current=True).exclude(pk=self.pk).update(is_current=False)
            super().save(*args, **kwargs)
            self._carried_over_sections = (0, None)
            if self.is_current and not was_current:
                self._carried_over_sections = self.carry_over_sections(
                    source_year=previous_current, only_if_empty=True
                )


class GradeLevel(models.Model):
    name = models.CharField(max_length=50)
    level = models.IntegerField()
    description = models.CharField(max_length=200, blank=True)

    class Meta:
        ordering = ['level']

    def __str__(self):
        return self.name


class Section(models.Model):
    name = models.CharField(max_length=50)
    grade_level = models.ForeignKey(GradeLevel, on_delete=models.CASCADE, related_name='sections')
    school_year = models.ForeignKey(SchoolYear, on_delete=models.CASCADE, related_name='sections')
    adviser = models.ForeignKey(User, on_delete=models.SET_NULL, null=True, blank=True, related_name='advised_sections')
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['grade_level', 'name']
        unique_together = ('name', 'grade_level', 'school_year')

    def __str__(self):
        return f"{self.grade_level} - {self.name}"


class Subject(models.Model):
    name = models.CharField(max_length=100)
    code = models.CharField(max_length=20, unique=True)
    description = models.TextField(blank=True)
    grade_level = models.ForeignKey(GradeLevel, on_delete=models.CASCADE, related_name='subjects')
    is_active = models.BooleanField(default=True)

    class Meta:
        ordering = ['grade_level', 'name']

    # Values Education uses the Cognitive/Affective/Behavioral domains.
    ESP_NAME_ALIASES = {
        'edukasyon sa pagpapakatao', 'esp', 'values education',
        'gmrc', 'gmrc/values education', 'gmrc / values education',
        'grmc', VALUES_EDUCATION_NAME.lower(), 'grmc / values education',
    }
    ESP_CODE_ALIASES = {'esp', 'gmrc', 'grmc', 've'}

    def __str__(self):
        return f"{self.code} - {self.name}"

    @property
    def is_esp(self):
        name = ' '.join((self.name or '').lower().split())
        code = (self.code or '').strip().lower()
        return name in self.ESP_NAME_ALIASES or code in self.ESP_CODE_ALIASES


class TeacherAssignment(models.Model):
    DAY_CHOICES = (
        ('Mon', 'Monday'),
        ('Tue', 'Tuesday'),
        ('Wed', 'Wednesday'),
        ('Thu', 'Thursday'),
        ('Fri', 'Friday'),
        ('Sat', 'Saturday'),
    )
    DAY_ORDER = [code for code, _ in DAY_CHOICES]

    teacher = models.ForeignKey(User, on_delete=models.CASCADE, related_name='assignments')
    subject = models.ForeignKey(Subject, on_delete=models.CASCADE, related_name='assignments')
    section = models.ForeignKey(Section, on_delete=models.CASCADE, related_name='assignments')
    school_year = models.ForeignKey(SchoolYear, on_delete=models.CASCADE, related_name='assignments')
    days = models.CharField(
        max_length=50, blank=True, default='',
        help_text='Comma-separated weekday codes (e.g. Mon,Wed,Fri).',
    )
    start_time = models.TimeField(null=True, blank=True)
    end_time = models.TimeField(null=True, blank=True)
    room = models.CharField(max_length=50, blank=True, default='')
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=('subject', 'section', 'school_year'),
                name='one_teacher_per_subject_section_year',
                violation_error_message='This subject already has a teacher assigned for this section and school year.',
            ),
        ]

    def __str__(self):
        return f"{self.teacher.get_full_name()} - {self.subject} - {self.section}"

    @property
    def day_list(self):
        if not self.days:
            return []
        raw = {d.strip() for d in self.days.split(',') if d.strip()}
        return [code for code in self.DAY_ORDER if code in raw]

    @property
    def days_display(self):
        days = self.day_list
        if not days:
            return ''
        if days == ['Mon', 'Tue', 'Wed', 'Thu', 'Fri']:
            return 'Mon–Fri'
        return ', '.join(days)

    @property
    def time_range(self):
        if not (self.start_time and self.end_time):
            return ''
        start = self.start_time.strftime('%I:%M %p').lstrip('0')
        end = self.end_time.strftime('%I:%M %p').lstrip('0')
        return f"{start} – {end}"

    @property
    def has_schedule(self):
        return bool(self.schedule_groups)

    @property
    def schedule_groups(self):
        """Group per-day schedule slots that share the same time & room for compact display."""
        if self.pk:
            # Use prefetched cache when available to avoid N+1 queries
            prefetched = getattr(self, '_prefetched_objects_cache', {})
            slots = list(prefetched['schedules']) if 'schedules' in prefetched else list(self.schedules.all())
        else:
            slots = []

        if slots:
            grouped = {}
            for slot in slots:
                key = (slot.start_time, slot.end_time, slot.room or '')
                grouped.setdefault(key, []).append(slot.day)
            result = []
            for (start_t, end_t, room), day_codes in grouped.items():
                ordered_days = [d for d in self.DAY_ORDER if d in set(day_codes)]
                days_label = 'Mon–Fri' if ordered_days == ['Mon', 'Tue', 'Wed', 'Thu', 'Fri'] else ', '.join(ordered_days)
                start_str = start_t.strftime('%I:%M %p').lstrip('0')
                end_str = end_t.strftime('%I:%M %p').lstrip('0')
                result.append({
                    'days': days_label,
                    'time_range': f"{start_str} – {end_str}",
                    'room': room,
                })
            return result

        # Fallback for legacy single-slot fields
        if self.day_list and self.start_time and self.end_time:
            return [{
                'days': self.days_display,
                'time_range': self.time_range,
                'room': self.room,
            }]
        return []

    @property
    def schedule_display(self):
        groups = self.schedule_groups
        if not groups:
            return ''
        parts = []
        for g in groups:
            line = f"{g['days']} · {g['time_range']}"
            if g['room']:
                line += f" · {g['room']}"
            parts.append(line)
        return '; '.join(parts)


class AssignmentSchedule(models.Model):
    DAY_CHOICES = TeacherAssignment.DAY_CHOICES
    DAY_ORDER = TeacherAssignment.DAY_ORDER

    assignment = models.ForeignKey(
        TeacherAssignment, on_delete=models.CASCADE, related_name='schedules'
    )
    day = models.CharField(max_length=3, choices=DAY_CHOICES)
    start_time = models.TimeField()
    end_time = models.TimeField()
    room = models.CharField(max_length=50, blank=True, default='')

    class Meta:
        ordering = ['start_time', 'day']

    def __str__(self):
        return f"{self.get_day_display()} {self.time_range}"

    @property
    def time_range(self):
        start = self.start_time.strftime('%I:%M %p').lstrip('0')
        end = self.end_time.strftime('%I:%M %p').lstrip('0')
        return f"{start} – {end}"


class GradingPeriod(models.Model):
    PERIOD_CHOICES = (
        (1, 'First Term'),
        (2, 'Second Term'),
        (3, 'Third Term'),
    )

    MONTH_CHOICES = (
        (1, 'January'), (2, 'February'), (3, 'March'), (4, 'April'),
        (5, 'May'), (6, 'June'), (7, 'July'), (8, 'August'),
        (9, 'September'), (10, 'October'), (11, 'November'), (12, 'December'),
    )
    
    name = models.CharField(max_length=50)
    order = models.IntegerField(choices=PERIOD_CHOICES)
    start_month = models.IntegerField(
        choices=MONTH_CHOICES, null=True, blank=True, verbose_name="Start Month",
        help_text="First calendar month this term covers (e.g. June).",
    )
    end_month = models.IntegerField(
        choices=MONTH_CHOICES, null=True, blank=True, verbose_name="End Month",
        help_text="Last calendar month this term covers (e.g. August).",
    )
    school_year = models.ForeignKey(SchoolYear, on_delete=models.CASCADE, related_name='grading_periods')
    is_current = models.BooleanField(default=False)
    is_submissions_open = models.BooleanField(default=False, verbose_name="Open for Grade Submissions")
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['order']
        unique_together = ('order', 'school_year')

    def __str__(self):
        return f"{self.name} - {self.school_year}"

    @property
    def month_range(self):
        """Human-readable month coverage, e.g. 'June \u2013 August'. Empty if unset."""
        labels = dict(self.MONTH_CHOICES)
        if self.start_month and self.end_month:
            return f"{labels[self.start_month]} \u2013 {labels[self.end_month]}"
        if self.start_month:
            return labels[self.start_month]
        if self.end_month:
            return labels[self.end_month]
        return ""

    def save(self, *args, **kwargs):
        if self.is_current:
            GradingPeriod.objects.filter(
                is_current=True, school_year=self.school_year
            ).exclude(pk=self.pk).update(is_current=False)
        super().save(*args, **kwargs)
