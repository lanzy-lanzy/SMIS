from datetime import date
from decimal import Decimal

from django.core.management.base import BaseCommand, CommandError
from django.db import transaction

from academics.models import GradeLevel, GradingPeriod, SchoolYear, Section, Subject
from grades.mapeh import MAPEH_COMPONENTS, is_mapeh_subject
from grades.models import Grade
from students.models import Student
from students.promotion import _school_year_start, promotion_destinations, promotion_issues


SAMPLE_LEARNERS = [
    ('Elena', 'Cruz', 'F', date(2013, 3, 14), 88),
    ('Marco', 'Reyes', 'M', date(2013, 6, 22), 91),
    ('Sofia', 'Santos', 'F', date(2013, 1, 9), 85),
    ('Lucas', 'Mendoza', 'M', date(2013, 9, 30), 93),
    ('Camille', 'Bautista', 'F', date(2013, 11, 5), 89),
    ('Daniel', 'Villanueva', 'M', date(2013, 4, 18), 86),
    ('Hannah', 'Garcia', 'F', date(2013, 7, 12), 90),
    ('Gabriel', 'Torres', 'M', date(2013, 2, 27), 84),
    ('Isabela', 'Ramos', 'F', date(2013, 8, 19), 92),
    ('Nathan', 'Aquino', 'M', date(2013, 5, 3), 87),
]


class Command(BaseCommand):
    help = (
        'Seed sample enrolled students with complete finalized passing grades across '
        'all 3 terms so they are immediately eligible for individual or bulk promotion.'
    )

    def add_arguments(self, parser):
        parser.add_argument(
            '--count', type=int, default=5,
            help='Number of promotable sample students to create (default: 5).',
        )
        parser.add_argument(
            '--grade', type=int, default=7,
            help='Source grade level number, e.g. 7 to promote to Grade 8 (default: 7).',
        )
        parser.add_argument(
            '--source-year', type=str, default='',
            help='Source school year name, e.g. 2026-2027 (defaults to current or previous year).',
        )
        parser.add_argument(
            '--target-year', type=str, default='',
            help='Destination (current) school year name, e.g. 2027-2028.',
        )
        parser.add_argument(
            '--section', type=str, default='Promo Sample',
            help='Section name to use in source and destination years (default: "Promo Sample").',
        )
        parser.add_argument(
            '--revert', action='store_true',
            help='Remove seeded sample students (LRN 990*), their promotions/grades, and empty sample sections.',
        )

    def _resolve_year_names(self, source_arg, target_arg):
        if source_arg and target_arg:
            src_start = _school_year_start(source_arg)
            tgt_start = _school_year_start(target_arg)
            if src_start is None or tgt_start is None or tgt_start != src_start + 1:
                raise CommandError('Target school year must immediately follow source school year (e.g. 2026-2027 -> 2027-2028).')
            return source_arg, target_arg

        if source_arg:
            src_start = _school_year_start(source_arg)
            if src_start is None:
                raise CommandError(f'Invalid school year format: {source_arg}. Use YYYY-YYYY.')
            return source_arg, f'{src_start + 1}-{src_start + 2}'

        if target_arg:
            tgt_start = _school_year_start(target_arg)
            if tgt_start is None:
                raise CommandError(f'Invalid school year format: {target_arg}. Use YYYY-YYYY.')
            return f'{tgt_start - 1}-{tgt_start}', target_arg

        current = SchoolYear.objects.filter(is_current=True).first()
        if current:
            cur_start = _school_year_start(current.name)
            if cur_start is not None:
                return current.name, f'{cur_start + 1}-{cur_start + 2}'
        return '2026-2027', '2027-2028'

    def _handle_revert(self, options):
        section_name = options['section'].strip() or 'Promo Sample'
        sample_students = Student.objects.filter(lrn__startswith='990')
        student_count = sample_students.count()
        sample_students.delete()  # Cascades to Grade and StudentPromotion

        removed_sections = 0
        for sec in Section.objects.filter(name=section_name):
            if not sec.student_set.exists() and not sec.assignments.exists():
                sec.delete()
                removed_sections += 1

        restored_year = None
        source_arg = options['source_year'].strip()
        if source_arg:
            source_sy = SchoolYear.objects.filter(name=source_arg).first()
            if source_sy and not source_sy.is_current:
                source_sy.is_current = True
                source_sy.save()
                restored_year = source_sy.name
        else:
            current = SchoolYear.objects.filter(is_current=True).first()
            if current and not Student.objects.filter(school_year=current).exists():
                cur_start = _school_year_start(current.name)
                if cur_start is not None:
                    prev_sy = SchoolYear.objects.filter(name=f'{cur_start - 1}-{cur_start}').first()
                    if prev_sy:
                        prev_sy.is_current = True
                        prev_sy.save()
                        restored_year = prev_sy.name

        self.stdout.write(self.style.SUCCESS(
            f'Reverted sample seed: removed {student_count} sample student(s) '
            f'and {removed_sections} empty "{section_name}" section(s).'
        ))
        if restored_year:
            self.stdout.write(f'Restored active school year to {restored_year}.')

    @transaction.atomic
    def handle(self, *args, **options):
        if options['revert']:
            return self._handle_revert(options)

        count = options['count']
        if count < 1:
            raise CommandError('--count must be at least 1.')

        source_level_num = options['grade']
        if source_level_num < 7 or source_level_num > 11:
            raise CommandError('--grade must be between 7 and 11 so a next grade level exists.')
        target_level_num = source_level_num + 1

        source_name, target_name = self._resolve_year_names(
            options['source_year'].strip(),
            options['target_year'].strip(),
        )

        # 1. Grade levels
        source_grade, _ = GradeLevel.objects.get_or_create(
            level=source_level_num,
            defaults={'name': f'Grade {source_level_num}'},
        )
        target_grade, _ = GradeLevel.objects.get_or_create(
            level=target_level_num,
            defaults={'name': f'Grade {target_level_num}'},
        )

        # 2. School years (destination must be is_current=True for promotion eligibility)
        source_year, _ = SchoolYear.objects.get_or_create(name=source_name)
        target_year, _ = SchoolYear.objects.get_or_create(name=target_name)
        if not target_year.is_current:
            target_year.is_current = True
            target_year.save()

        # 3. Sections
        section_name = options['section'].strip() or 'Promo Sample'
        source_section, _ = Section.objects.get_or_create(
            name=section_name,
            grade_level=source_grade,
            school_year=source_year,
        )
        target_section, _ = Section.objects.get_or_create(
            name=section_name,
            grade_level=target_grade,
            school_year=target_year,
        )

        # 4. All 3 grading periods for source_year
        periods = []
        for order, label in GradingPeriod.PERIOD_CHOICES:
            period, _ = GradingPeriod.objects.get_or_create(
                order=order,
                school_year=source_year,
                defaults={'name': label},
            )
            periods.append(period)

        # 5. Active subjects for source_grade (create a default one if none configured)
        subjects = list(Subject.objects.filter(grade_level=source_grade, is_active=True))
        if not subjects:
            subj, _ = Subject.objects.get_or_create(
                code=f'MATH{source_level_num}',
                defaults={
                    'name': 'Mathematics',
                    'grade_level': source_grade,
                    'is_active': True,
                },
            )
            subjects = [subj]

        # 6. Create sample students and validated passing grades across all 3 terms & subjects
        seeded_students = []
        for idx in range(count):
            template = SAMPLE_LEARNERS[idx % len(SAMPLE_LEARNERS)]
            first, last, sex, bdate, base_mark = template
            if idx >= len(SAMPLE_LEARNERS):
                last = f'{last} {idx + 1}'
            lrn = f'990{source_level_num:02d}{idx + 1:07d}'

            student, _ = Student.objects.update_or_create(
                lrn=lrn,
                defaults={
                    'first_name': first,
                    'last_name': last,
                    'sex': sex,
                    'birthdate': bdate,
                    'address': 'Poblacion, Sample Municipality',
                    'parent_name': f'Parent of {first} {last}',
                    'grade_level': source_grade,
                    'section': source_section,
                    'school_year': source_year,
                    'status': 'continuing',
                },
            )
            seeded_students.append(student)

            for subject in subjects:
                components = (
                    [key for key, _label, _aliases in MAPEH_COMPONENTS]
                    if is_mapeh_subject(subject.name)
                    else ['']
                )
                for period in periods:
                    mark = Decimal(str(min(98, base_mark + period.order - 1)))
                    for component in components:
                        Grade.objects.update_or_create(
                            student=student,
                            subject=subject,
                            section=source_section,
                            school_year=source_year,
                            grading_period=period,
                            component=component,
                            defaults={
                                'initial_grade': mark,
                                'quarter_grade': mark,
                                'final_grade': mark,
                                'remarks': 'Passed',
                                'status': 'validated',
                            },
                        )

        destinations = promotion_destinations(source_year, source_grade)
        issues = promotion_issues(seeded_students, source_year, source_grade, target_section)
        ready = len(seeded_students) - len(issues)

        self.stdout.write(self.style.SUCCESS(
            f'Seeded {len(seeded_students)} sample students in {source_section} ({source_year.name}).'
        ))
        self.stdout.write(
            f'Active destination year: {target_year.name} | '
            f'Destination section: {target_section} ({destinations.count()} destination option(s) available).'
        )
        self.stdout.write(f'Promotion ready: {ready}/{len(seeded_students)} students.')
        for student in seeded_students:
            status_note = issues.get(student.pk, 'READY')
            self.stdout.write(f'  - {student.full_name} (LRN: {student.lrn}): {status_note}')
