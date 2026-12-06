from datetime import date
from copy import deepcopy
from io import StringIO
from unittest.mock import patch
from urllib.parse import urlencode

from django.core.management import CommandError, call_command
from django.test import TestCase
from django.urls import reverse

from academics.models import GradeLevel, GradingPeriod, SchoolYear, Section, Subject
from accounts.models import AuditLog, User
from grades.models import Grade
from reports.sf6 import build_sf6_summary
from students.models import Student, StudentPromotion


class StudentPromotionTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.registrar = User.objects.create_user(username='registrar', role='registrar')
        cls.source_year = SchoolYear.objects.create(name='2025-2026')
        cls.destination_year = SchoolYear.objects.create(name='2026-2027', is_current=True)
        cls.grade7 = GradeLevel.objects.create(name='Grade 7', level=7)
        cls.grade8 = GradeLevel.objects.create(name='Grade 8', level=8)
        cls.source_section = Section.objects.create(
            name='A', grade_level=cls.grade7, school_year=cls.source_year,
        )
        cls.destination_section = Section.objects.create(
            name='B', grade_level=cls.grade8, school_year=cls.destination_year,
        )
        cls.student = Student.objects.create(
            lrn='123', first_name='Ana', last_name='Santos', sex='F',
            birthdate=date(2012, 1, 1), grade_level=cls.grade7, status='active',
            school_year=cls.source_year, section=cls.source_section,
        )
        cls.subject = Subject.objects.create(name='English', code='ENG7', grade_level=cls.grade7)
        for order, name in GradingPeriod.PERIOD_CHOICES:
            term = GradingPeriod.objects.create(name=name, order=order, school_year=cls.source_year)
            Grade.objects.create(
                student=cls.student, section=cls.source_section, school_year=cls.source_year,
                subject=cls.subject, grading_period=term, status='validated', quarter_grade=80,
                final_grade=80,
            )

    def setUp(self):
        self.client.force_login(self.registrar)
        self.url = reverse('students:student_promote', args=[self.student.pk])
        self.data = {
            'source_year': self.source_year.pk,
            'source_grade': self.grade7.pk,
            'section': self.destination_section.pk,
        }

    def test_promotion_updates_placement_and_preserves_history(self):
        self.assertContains(self.client.get(self.url), 'Confirm promotion')
        self.assertFalse(StudentPromotion.objects.exists())
        response = self.client.post(self.url, self.data)
        self.assertRedirects(response, reverse('students:student_detail', args=[self.student.pk]))
        self.student.refresh_from_db()
        self.assertEqual(self.student.grade_level, self.grade8)
        self.assertEqual(self.student.school_year, self.destination_year)
        self.assertEqual(self.student.section, self.destination_section)
        self.assertEqual(self.student.status, 'continuing')
        self.assertEqual(Grade.objects.filter(student=self.student, section=self.source_section).count(), 3)
        promotion = StudentPromotion.objects.get(student=self.student)
        self.assertEqual(promotion.from_section, self.source_section)
        self.assertEqual(promotion.promoted_by, self.registrar)
        self.assertTrue(AuditLog.objects.filter(description__startswith='Promoted Ana Santos').exists())
        summary = build_sf6_summary(self.source_year)
        promoted = next(row for row in summary['rows'] if row['label'] == 'PROMOTED')
        self.assertEqual(promoted['cells'][0]['total'], 1)
        self.client.post(self.url, self.data)
        self.assertEqual(StudentPromotion.objects.count(), 1)

    def test_add_student_accepts_continuing_status(self):
        url = reverse('students:student_create')
        for headers in ({}, {'HTTP_HX_REQUEST': 'true'}):
            self.assertContains(self.client.get(url, **headers), '<option value="continuing">Continuing</option>', html=True)

        response = self.client.post(url, {
            'lrn': '789', 'first_name': 'Mia', 'last_name': 'Reyes', 'sex': 'F',
            'birthdate': '2012-01-01', 'address': 'Home address', 'parent_name': 'Reyes',
            'school_year': self.source_year.pk, 'grade_level': self.grade7.pk,
            'section': self.source_section.pk, 'status': 'continuing',
        })
        self.assertRedirects(response, reverse('students:student_list'))
        self.assertEqual(Student.objects.get(lrn='789').get_status_display(), 'Continuing')

    def test_draft_and_failing_grades_block_promotion(self):
        term_grade = Grade.objects.get(student=self.student, grading_period__order=1)
        Grade.objects.filter(pk=term_grade.pk).update(status='draft')
        self.assertContains(self.client.post(self.url, self.data), 'Finalized grades are missing')
        Grade.objects.filter(pk=term_grade.pk).update(status='locked', quarter_grade=50)
        self.assertContains(self.client.post(self.url, self.data), 'A final grade of at least 75')
        self.student.refresh_from_db()
        self.assertEqual(self.student.grade_level, self.grade7)
        self.assertEqual(self.student.status, 'active')
        self.assertFalse(StudentPromotion.objects.exists())

    def test_invalid_section_and_teacher_cannot_promote(self):
        response = self.client.post(self.url, {**self.data, 'section': self.source_section.pk})
        self.assertContains(response, 'Select a valid choice')
        teacher = User.objects.create_user(username='teacher', role='teacher')
        self.client.force_login(teacher)
        self.assertEqual(self.client.post(self.url, self.data).status_code, 302)
        self.assertFalse(StudentPromotion.objects.exists())

    def test_mapeh_requires_both_components_and_uses_the_combined_mark(self):
        subject = Subject.objects.create(name='MAPEH', code='MAPEH7', grade_level=self.grade7)
        for term in GradingPeriod.objects.filter(school_year=self.source_year):
            Grade.objects.create(
                student=self.student, section=self.source_section, school_year=self.source_year,
                subject=subject, grading_period=term, status='validated', component='ma',
                quarter_grade=70, final_grade=70,
            )
        self.assertContains(self.client.post(self.url, self.data), 'Finalized grades are missing')
        for term in GradingPeriod.objects.filter(school_year=self.source_year):
            Grade.objects.create(
                student=self.student, section=self.source_section, school_year=self.source_year,
                subject=subject, grading_period=term, status='locked', component='peh',
                quarter_grade=80, final_grade=80,
            )
        self.assertRedirects(self.client.post(self.url, self.data),
                             reverse('students:student_detail', args=[self.student.pk]))

    def _bulk_url(self, **filters):
        params = {
            'year': self.source_year.pk, 'grade': self.grade7.pk,
            'destination': self.destination_section.pk, **filters,
        }
        return f"{reverse('students:bulk_promotion')}?{urlencode(params)}"

    def _second_student(self, *, passing):
        student = Student.objects.create(
            lrn='456', first_name='Luis', last_name='Reyes', sex='M',
            birthdate=date(2012, 1, 1), grade_level=self.grade7, status='active',
            school_year=self.source_year, section=self.source_section,
        )
        if passing:
            for term in GradingPeriod.objects.filter(school_year=self.source_year):
                Grade.objects.create(
                    student=student, section=self.source_section, school_year=self.source_year,
                    subject=self.subject, grading_period=term, status='validated',
                    quarter_grade=85, final_grade=85,
                )
        return student

    def test_bulk_promotes_selected_students_and_lists_history(self):
        second = self._second_student(passing=True)
        url = self._bulk_url(section=self.source_section.pk)
        preview = self.client.get(url)
        self.assertContains(preview, '2 ready on this page')
        self.assertFalse(StudentPromotion.objects.exists())

        response = self.client.post(url, {'student': [self.student.pk, second.pk]}, follow=True)
        self.assertContains(response, '2 students were promoted')
        self.assertContains(response, '2 recorded for the selected year')
        self.assertEqual(StudentPromotion.objects.filter(to_section=self.destination_section).count(), 2)
        for student in (self.student, second):
            student.refresh_from_db()
            self.assertEqual(student.grade_level, self.grade8)
            self.assertEqual(student.section, self.destination_section)
            self.assertEqual(student.school_year, self.destination_year)
            self.assertEqual(student.status, 'continuing')
        self.assertEqual(Grade.objects.filter(school_year=self.source_year).count(), 6)
        self.assertContains(self.client.post(url, {'student': [second.pk]}), 'no longer in this cohort')

    def test_bulk_preview_explains_blocked_students_and_revalidates_the_batch(self):
        second = self._second_student(passing=True)
        url = self._bulk_url()
        self.assertContains(self.client.get(url), '2 ready on this page')
        Grade.objects.filter(student=second, grading_period__order=1).update(status='returned')
        response = self.client.post(url, {'student': [self.student.pk, second.pk]})
        self.assertContains(response, 'Luis Reyes (456): Finalized grades are missing')
        self.assertContains(response, '1 blocked on this page')
        self.assertFalse(StudentPromotion.objects.exists())
        self.student.refresh_from_db()
        self.assertEqual(self.student.grade_level, self.grade7)

    def test_bulk_rejects_wrong_destination_and_teachers(self):
        url = self._bulk_url(destination=self.source_section.pk)
        response = self.client.post(url, {'student': [self.student.pk]})
        self.assertContains(response, 'select a destination section before confirming')
        teacher = User.objects.create_user(username='bulk-teacher', role='teacher')
        self.client.force_login(teacher)
        self.assertEqual(self.client.get(url).status_code, 302)
        self.assertEqual(self.client.post(url, {'student': [self.student.pk]}).status_code, 302)
        self.assertFalse(StudentPromotion.objects.exists())


class SeedSF1ConflictTests(TestCase):
    def test_name_conflict_rolls_back_and_can_be_explicitly_skipped(self):
        birthdate = date(2012, 1, 1)
        existing = Student.objects.create(lrn='123456789012', first_name='Ana', last_name='Reyes',
                                          sex='F', birthdate=birthdate)
        roster = [(("2026-2027", 7, "Jade"), [
            (Student(lrn='123456789013', first_name='Lia', last_name='Cruz', sex='F', birthdate=birthdate),
             'roster.xls, row 15'),
            (Student(lrn=existing.lrn, first_name='Maria', last_name='Reyes', sex='F', birthdate=birthdate),
             'roster.xls, row 16'),
        ])]

        with patch.dict('sys.modules', {'xlrd': object()}), patch(
            'students.management.commands.seed_sf1.read_roster', side_effect=lambda *_: deepcopy(roster[0]),
        ):
            with self.assertRaisesMessage(CommandError, 'conflicting name') as error:
                call_command('seed_sf1', 'roster.xls')
            self.assertNotIn('Maria Reyes', str(error.exception))
            self.assertEqual(Student.objects.count(), 1)

            with self.assertRaisesMessage(CommandError, "SF1: 'Maria Reyes'. Database: 'Ana Reyes'."):
                call_command('seed_sf1', 'roster.xls', '--dry-run', '--show-conflict-details')

            stdout, stderr = StringIO(), StringIO()
            call_command('seed_sf1', 'roster.xls', '--skip-conflicts', stdout=stdout, stderr=stderr)
            self.assertIn('1 skipped due to conflicts', stdout.getvalue())
            self.assertIn('row 16', stderr.getvalue())
            self.assertEqual(Student.objects.get(lrn='123456789013').section.name, 'Jade')
            existing.refresh_from_db()
            self.assertEqual(existing.full_name, 'Ana Reyes')
            self.assertIsNone(existing.section)


class StudentFormSectionFilterTests(TestCase):
    def setUp(self):
        self.registrar = User.objects.create_user(username='reg-sec', role='registrar')
        self.sy_2026 = SchoolYear.objects.create(name='2026-2027', is_current=False)
        self.sy_2027 = SchoolYear.objects.create(name='2027-2028', is_current=True)
        self.grade7 = GradeLevel.objects.create(name='Grade 7', level=7)
        self.grade8 = GradeLevel.objects.create(name='Grade 8', level=8)
        self.sec_2026_g7 = Section.objects.create(
            name='Rizal', grade_level=self.grade7, school_year=self.sy_2026
        )
        self.sec_2027_g7 = Section.objects.create(
            name='Rizal', grade_level=self.grade7, school_year=self.sy_2027
        )
        self.sec_2027_g8 = Section.objects.create(
            name='Mabini', grade_level=self.grade8, school_year=self.sy_2027
        )
        self.student = Student.objects.create(
            lrn='900001', first_name='Juan', last_name='Dela Cruz', sex='M',
            birthdate=date(2012, 5, 5), address='Main St', parent_name='Pedro',
            grade_level=self.grade7, school_year=self.sy_2027,
            section=self.sec_2027_g7, status='continuing',
        )
        self.client.force_login(self.registrar)

    def test_add_and_edit_modals_include_section_year_and_grade_metadata(self):
        create_response = self.client.get(reverse('students:student_create'), HTTP_HX_REQUEST='true')
        self.assertContains(create_response, 'x-data="studentSectionChoices()"')
        self.assertContains(
            create_response,
            f'<option value="{self.sec_2026_g7.pk}" data-year="{self.sy_2026.pk}" data-grade="{self.grade7.pk}">Grade 7 - Rizal</option>',
            html=True,
        )
        self.assertContains(
            create_response,
            f'<option value="{self.sec_2027_g7.pk}" data-year="{self.sy_2027.pk}" data-grade="{self.grade7.pk}">Grade 7 - Rizal</option>',
            html=True,
        )

        edit_response = self.client.get(
            reverse('students:student_edit', args=[self.student.pk]), HTTP_HX_REQUEST='true'
        )
        self.assertContains(edit_response, 'x-data="studentSectionChoices()"')
        self.assertContains(
            edit_response,
            f'<option value="{self.sec_2027_g7.pk}" data-year="{self.sy_2027.pk}" data-grade="{self.grade7.pk}" selected>Grade 7 - Rizal</option>',
            html=True,
        )
        self.assertNotContains(edit_response, 'name="phone"')
        self.assertNotContains(edit_response, 'name="parent_phone"')

    def test_add_student_defaults_to_current_school_year_and_rejects_mismatched_section(self):
        create_response = self.client.get(reverse('students:student_create'), HTTP_HX_REQUEST='true')
        self.assertEqual(create_response.context['form'].initial.get('school_year'), self.sy_2027)

        # Wrong school year for section
        bad_year_response = self.client.post(
            reverse('students:student_create'),
            {
                'lrn': '900002', 'first_name': 'Liza', 'last_name': 'Santos', 'sex': 'F',
                'birthdate': '2012-02-02', 'address': 'Street', 'parent_name': 'Parent',
                'school_year': self.sy_2027.pk, 'grade_level': self.grade7.pk,
                'section': self.sec_2026_g7.pk, 'status': 'continuing',
            },
            HTTP_HX_REQUEST='true',
        )
        self.assertContains(bad_year_response, 'Selected section does not belong to the chosen school year.')

        # Wrong grade level for section
        bad_grade_response = self.client.post(
            reverse('students:student_create'),
            {
                'lrn': '900003', 'first_name': 'Liza', 'last_name': 'Santos', 'sex': 'F',
                'birthdate': '2012-02-02', 'address': 'Street', 'parent_name': 'Parent',
                'school_year': self.sy_2027.pk, 'grade_level': self.grade7.pk,
                'section': self.sec_2027_g8.pk, 'status': 'continuing',
            },
            HTTP_HX_REQUEST='true',
        )
        self.assertContains(bad_grade_response, 'Selected section does not belong to the chosen grade level.')


class SeedPromotableStudentsCommandTests(TestCase):
    def test_seed_command_creates_five_immediately_promotable_students(self):
        from students.promotion import promote_cohort, promotion_destinations, promotion_issues

        grade7 = GradeLevel.objects.create(name='Grade 7', level=7)
        Subject.objects.create(name='MAPEH', code='MAPEH7', grade_level=grade7, is_active=True)
        Subject.objects.create(name='Science', code='SCI7', grade_level=grade7, is_active=True)

        out = StringIO()
        call_command('seed_promotable_students', stdout=out)
        self.assertIn('Promotion ready: 5/5 students.', out.getvalue())

        source_year = SchoolYear.objects.get(name='2026-2027')
        target_year = SchoolYear.objects.get(name='2027-2028')
        self.assertTrue(target_year.is_current)

        cohort = Student.objects.filter(school_year=source_year, grade_level=grade7)
        self.assertEqual(cohort.count(), 5)

        destination = promotion_destinations(source_year, grade7).first()
        self.assertIsNotNone(destination)
        self.assertEqual(promotion_issues(list(cohort), source_year, grade7, destination), {})

        registrar = User.objects.create_user(username='promo-reg', role='registrar')
        promote_cohort(
            cohort,
            list(cohort.values_list('pk', flat=True)),
            source_year,
            grade7,
            destination.pk,
            registrar,
        )
        self.assertEqual(StudentPromotion.objects.count(), 5)
        self.assertEqual(Student.objects.filter(school_year=target_year, section=destination).count(), 5)

        # --revert cleanly removes seeded students, their promotions, empty sample sections, and restores source year
        revert_out = StringIO()
        call_command('seed_promotable_students', '--revert', stdout=revert_out)
        self.assertIn('removed 5 sample student(s)', revert_out.getvalue())
        self.assertEqual(Student.objects.filter(lrn__startswith='990').count(), 0)
        self.assertEqual(StudentPromotion.objects.count(), 0)
        self.assertFalse(Section.objects.filter(name='Promo Sample').exists())
        source_year.refresh_from_db()
        self.assertTrue(source_year.is_current)
