import re
from collections import Counter
from datetime import datetime
from pathlib import Path
from unicodedata import normalize

from django.core.exceptions import ValidationError
from django.core.management.base import BaseCommand, CommandError
from django.db import DEFAULT_DB_ALIAS, DatabaseError, connections, transaction

from academics.models import GradeLevel, SchoolYear, Section
from students.models import Student


def clean_text(value):
    return ' '.join(str(value).split())


def matching_name(value):
    normalized = normalize('NFC', value).translate(str.maketrans({'’': "'", '‐': '-', '‑': '-'}))
    return clean_text(normalized).casefold()


def read_roster(path, xlrd):
    try:
        book = xlrd.open_workbook(path, on_demand=True)
    except (OSError, xlrd.XLRDError) as error:
        raise CommandError(f'Could not read {path.name} as a legacy .xls workbook.') from error

    try:
        sheet = book.sheet_by_index(0)
        if (sheet.nrows < 6 or sheet.ncols < 45
                or not clean_text(sheet.cell_value(0, 0)).startswith('School Form 1')
                or clean_text(sheet.cell_value(4, 0)).upper() != 'LRN'):
            raise CommandError(f'{path.name} does not match the supported DepEd SF1 School Register layout.')

        year = re.fullmatch(r'(\d{4})\s*[-–]\s*(\d{4})', clean_text(sheet.cell_value(3, 19)))
        grade = re.match(r'Grade\s+(\d+)\b', clean_text(sheet.cell_value(3, 30)), re.IGNORECASE)
        section = clean_text(sheet.cell_value(3, 38))
        if not year or int(year[2]) != int(year[1]) + 1 or not grade or not section or len(section) > 50:
            raise CommandError(f'{path.name} needs a valid school year, grade level, and section in its header.')
        placement = (f'{year[1]}-{year[2]}', int(grade[1]), section)

        roster = []
        for index in range(6, sheet.nrows):
            row = sheet.row_values(index)
            lrn = clean_text(row[0]).removesuffix('.0')
            name = clean_text(row[2])
            sex = clean_text(row[6]).upper()
            valid_lrn = re.fullmatch(r'\d{12}', lrn)
            has_birthdate = sheet.cell_type(index, 7) == xlrd.XL_CELL_DATE or re.fullmatch(
                r'\d{1,2}[-/]\d{1,2}[-/]\d{4}', clean_text(row[7]),
            )
            # SF1 includes counters and footer text in the LRN column.
            if not (valid_lrn or sex in ('M', 'F') or (name and has_birthdate)):
                continue
            location = f'{path.name}, row {index + 1}'
            if not valid_lrn or not name or sex not in ('M', 'F'):
                raise CommandError(f'{location}: expected a 12-digit LRN, learner name, and sex.')

            parts = [clean_text(part) for part in name.split(',')]
            suffix = ''
            if len(parts) == 4 and re.fullmatch(r'(?:JR|SR|II|III|IV|V)\.?', parts[2], re.IGNORECASE):
                suffix = parts.pop(2)
            if not 2 <= len(parts) <= 3 or not all(parts[:2]):
                raise CommandError(f'{location}: expected learner name as last name, first name, and optional middle name.')
            try:
                if sheet.cell_type(index, 7) == xlrd.XL_CELL_DATE:
                    birthdate = xlrd.xldate_as_datetime(row[7], book.datemode).date()
                else:
                    birthdate = datetime.strptime(clean_text(row[7]).replace('/', '-'), '%m-%d-%Y').date()
            except (ValueError, OverflowError, xlrd.XLDateError) as error:
                raise CommandError(f'{location}: invalid birth date. Expected MM/DD/YYYY.') from error

            # Transfer codes may appear alongside other SF1 indicators.
            remark = clean_text(row[44]).upper()
            status = 'active'
            if re.search(r'\bT/O\b', remark):
                status = 'transferred_out'
            elif re.search(r'\bT/I\b', remark):
                status = 'transferred_in'
            elif re.search(r'\bPENDING\s+TI\b', remark):
                status = ''
            elif re.search(r'\b(?:DRP|DPR)\b', remark):
                status = 'dropped'
            elif re.search(r'\bB/A\b', remark):
                status = 'balik_aral'

            student = Student(
                lrn=lrn, last_name=parts[0], first_name=parts[1],
                middle_name=parts[2] if len(parts) == 3 else '', suffix=suffix,
                sex=sex, birthdate=birthdate, status=status,
                address=', '.join(filter(None, (clean_text(row[col]) for col in (15, 17, 20, 22)))),
                parent_name=clean_text(row[36]) or clean_text(row[31]) or clean_text(row[27]),
                parent_phone=clean_text(row[41]).removesuffix('.0'),
            )
            try:
                student.clean_fields(exclude=('school_year', 'grade_level', 'section', 'user_account'))
            except ValidationError as error:
                fields = ', '.join(error.message_dict)
                raise CommandError(f'{location}: missing or invalid student fields: {fields}.') from error
            roster.append((student, location))
        if not roster:
            raise CommandError(f'{path.name} contains no learner rows.')
        return placement, roster
    finally:
        book.release_resources()


class Command(BaseCommand):
    help = 'Import student rosters from DepEd SF1 .xls workbooks without overwriting existing placements or grades.'

    def add_arguments(self, parser):
        parser.add_argument('files', nargs='+', type=Path, help='Paths to DepEd SF1 .xls workbooks.')
        parser.add_argument('--database', choices=tuple(connections), default=DEFAULT_DB_ALIAS)
        parser.add_argument('--dry-run', action='store_true', help='Validate and show counts without writing any data.')
        parser.add_argument('--show-conflict-details', action='store_true',
                            help='Print the SF1 and database names for a conflicting learner in this terminal.')
        parser.add_argument('--skip-conflicts', action='store_true',
                            help='Skip existing learners with a conflicting name or placement and import the rest.')

    def handle(self, *args, **options):
        try:
            import xlrd
        except ImportError as error:
            raise CommandError('Install xlrd, or run this command with uv run --with xlrd.') from error

        rosters = [read_roster(path, xlrd) for path in options['files']]
        seen = set()
        for _, roster in rosters:
            for student, location in roster:
                if student.lrn in seen:
                    raise CommandError(f'{location}: this LRN appears more than once in the input files.')
                seen.add(student.lrn)

        database, dry_run = options['database'], options['dry_run']
        try:
            with transaction.atomic(using=database):
                counts = self.import_rosters(
                    rosters, database, dry_run=dry_run,
                    show_conflict_details=options['show_conflict_details'], skip_conflicts=options['skip_conflicts'],
                )
        except DatabaseError as error:
            raise CommandError(
                f'Import failed on database alias {database!r}. No changes were saved. Verify its migrations and connection.'
            ) from error

        if dry_run:
            self.stdout.write(f'Dry run on database alias {database!r}. No changes saved.')
        else:
            self.stdout.write(self.style.SUCCESS(f'Import completed on database alias {database!r}.'))
        for (year, grade, section), result in sorted(counts.items()):
            self.stdout.write(
                f'{year} Grade {grade} – {section}: {result["create"]} new, '
                f'{result["place"]} missing placements filled, {result["existing"]} already placed, '
                f'{result["skip"]} skipped due to conflicts.'
            )

    def import_rosters(self, rosters, database, *, dry_run, show_conflict_details, skip_conflicts):
        years = SchoolYear.objects.using(database)
        grades = GradeLevel.objects.using(database)
        sections = Section.objects.using(database)
        students = Student.objects.using(database)
        if not dry_run:
            students = students.select_for_update()

        first_current = max(placement[0] for placement, _ in rosters) if not years.exists() else None
        counts = {}
        for (year_name, level, section_name), roster in sorted(rosters, key=lambda item: item[0]):
            year = self.resolve(years, {'name': year_name}, {}, dry_run)
            if not dry_run and year_name == first_current:
                years.filter(pk=year.pk).update(is_current=True)
            grade = self.resolve(grades, {'level': level}, {'name': f'Grade {level}'}, dry_run)
            section = sections.model(name=section_name, school_year=year, grade_level=grade)
            if year.pk and grade.pk:
                section = self.resolve(
                    sections, {'school_year': year, 'grade_level': grade, 'name__iexact': section_name},
                    {'name': section_name}, dry_run,
                )

            key = (year_name, level, section.name)
            result = counts.setdefault(key, Counter())
            for incoming, location in roster:
                student = students.filter(lrn=incoming.lrn).first()
                placement = {'school_year': year, 'grade_level': grade, 'section': section}
                if student is None:
                    result['create'] += 1
                    if not dry_run:
                        for field, value in placement.items():
                            setattr(incoming, field, value)
                        incoming.save(using=database)
                    continue

                missing = []
                conflicting_fields = []
                for field, value in placement.items():
                    existing_id = getattr(student, f'{field}_id')
                    if existing_id is None:
                        missing.append(field)
                    elif existing_id != value.pk:
                        conflicting_fields.append(field.replace('_', ' '))

                same_first_and_last = all(
                    matching_name(getattr(student, field)) == matching_name(getattr(incoming, field))
                    for field in ('first_name', 'last_name')
                )
                same_full_name = matching_name(student.full_name) == matching_name(incoming.full_name)
                if not (same_first_and_last or same_full_name):
                    conflicting_fields.insert(0, 'name')
                if conflicting_fields:
                    conflict = f'{location}: existing student #{student.pk} has conflicting {", ".join(conflicting_fields)}.'
                    if show_conflict_details:
                        birthdate_match = 'matches' if student.birthdate == incoming.birthdate else 'differs'
                        conflict += f' SF1: {incoming.full_name!r}. Database: {student.full_name!r}. Birth date {birthdate_match}.'
                    if not skip_conflicts:
                        raise CommandError(f'{conflict} No changes saved. Use --show-conflict-details to review the match.')
                    self.stderr.write(self.style.WARNING(conflict))
                    result['skip'] += 1
                    continue
                if missing:
                    result['place'] += 1
                    if not dry_run:
                        for field in missing:
                            setattr(student, field, placement[field])
                        student.save(using=database, update_fields=[*missing, 'updated_at'])
                else:
                    result['existing'] += 1
        return counts

    @staticmethod
    def resolve(queryset, lookup, defaults, dry_run):
        try:
            return queryset.get(**lookup)
        except queryset.model.MultipleObjectsReturned as error:
            raise CommandError(f'Multiple {queryset.model._meta.verbose_name} records match the SF1 placement.') from error
        except queryset.model.DoesNotExist:
            values = {key: value for key, value in lookup.items() if '__' not in key}
            values.update(defaults)
            return queryset.model(**values) if dry_run else queryset.create(**values)
