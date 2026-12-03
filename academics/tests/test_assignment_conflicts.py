import json

from django.db import IntegrityError, transaction
from django.test import TestCase
from django.urls import reverse

from academics.models import GradeLevel, SchoolYear, Section, Subject, TeacherAssignment
from accounts.models import AuditLog, User


class AssignmentConflictTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.admin = User.objects.create_user(username='admin', role='admin')
        cls.teacher = User.objects.create_user(
            username='existing', first_name='Ana', last_name='Reyes', role='teacher',
        )
        cls.other_teacher = User.objects.create_user(username='another', role='teacher')
        cls.year = SchoolYear.objects.create(name='2026-2027', is_current=True)
        level = GradeLevel.objects.create(name='Grade 7', level=7)
        cls.subject = Subject.objects.create(name='Mathematics', code='MATH7', grade_level=level)
        cls.section = Section.objects.create(name='A', grade_level=level, school_year=cls.year)
        cls.free_section = Section.objects.create(name='B', grade_level=level, school_year=cls.year)
        cls.assignment = TeacherAssignment.objects.create(
            teacher=cls.teacher, subject=cls.subject, section=cls.section, school_year=cls.year,
        )

    def setUp(self):
        self.client.force_login(self.admin)
        self.data = {
            'teacher': self.other_teacher.pk,
            'subject': self.subject.pk,
            'section': self.section.pk,
            'school_year': self.year.pk,
        }

    def test_single_create_shows_the_existing_teacher_in_the_modal(self):
        response = self.client.post(
            reverse('academics:assignment_create'), self.data, HTTP_HX_REQUEST='true',
        )
        self.assertContains(response, 'is already assigned to Ana Reyes')
        self.assertEqual(TeacherAssignment.objects.count(), 1)

    def test_edit_can_reassign_its_own_slot_but_cannot_take_another(self):
        free = TeacherAssignment.objects.create(
            teacher=self.other_teacher, subject=self.subject, section=self.free_section, school_year=self.year,
        )
        response = self.client.post(reverse('academics:assignment_edit', args=[free.pk]), self.data)
        self.assertContains(response, 'is already assigned to Ana Reyes')
        free.refresh_from_db()
        self.assertEqual(free.section, self.free_section)

        response = self.client.post(reverse('academics:assignment_edit', args=[self.assignment.pk]), self.data)
        self.assertRedirects(response, reverse('academics:assignment_list'))
        self.assignment.refresh_from_db()
        self.assertEqual(self.assignment.teacher, self.other_teacher)

    def test_bulk_batch_is_all_or_nothing_and_preserves_selections(self):
        url = reverse('academics:assignment_bulk_create')
        data = {
            'teacher': self.other_teacher.pk, 'school_year': self.year.pk,
            'subjects': [self.subject.pk], 'sections': [self.section.pk, self.free_section.pk],
        }
        response = self.client.post(url, data, HTTP_HX_REQUEST='true')
        self.assertContains(response, 'is already assigned to Ana Reyes')
        self.assertContains(response, f'name="sections" value="{self.free_section.pk}"')
        self.assertTrue(list(response.context['form']['sections'])[1].data['selected'])
        self.assertEqual(TeacherAssignment.objects.count(), 1)
        response = self.client.post(url, {**data, 'sections': [self.free_section.pk]}, HTTP_HX_REQUEST='true')
        self.assertIn('close-modal', json.loads(response['HX-Trigger']))
        self.assertTrue(TeacherAssignment.objects.filter(section=self.free_section, teacher=self.other_teacher).exists())

    def test_bulk_skips_existing_assignments_for_the_selected_teacher(self):
        url = reverse('academics:assignment_create')
        data = {
            'teacher': self.teacher.pk, 'school_year': self.year.pk,
            'subjects': [self.subject.pk], 'sections': [self.section.pk, self.free_section.pk],
        }
        response = self.client.post(url, data, HTTP_HX_REQUEST='true')
        events = json.loads(response['HX-Trigger'])
        self.assertEqual(events['bulkAssignmentSaved'], '1 assignment created. 1 already assigned and skipped.')
        self.assertTrue(TeacherAssignment.objects.filter(section=self.free_section, teacher=self.teacher).exists())
        self.assertTrue(TeacherAssignment.objects.filter(pk=self.assignment.pk, teacher=self.teacher).exists())
        self.assertEqual(TeacherAssignment.objects.count(), 2)
        self.assertEqual(AuditLog.objects.filter(model_name='TeacherAssignment').count(), 1)

        response = self.client.post(url, data, HTTP_HX_REQUEST='true')
        self.assertContains(response, 'This teacher already has all the selected assignments.')
        self.assertEqual(TeacherAssignment.objects.count(), 2)
        self.assertEqual(AuditLog.objects.filter(model_name='TeacherAssignment').count(), 1)

    def test_unified_create_accepts_a_schedule_for_one_assignment(self):
        url = reverse('academics:assignment_create')
        response = self.client.get(url, HTTP_HX_REQUEST='true')
        self.assertContains(response, 'Assign Teacher')
        self.assertContains(response, 'Class Schedule')
        self.assertContains(response, 'Add Day Slot')
        data = {
            'teacher': self.teacher.pk, 'school_year': self.year.pk, 'grade': self.subject.grade_level_id,
            'subjects': [self.subject.pk], 'sections': [self.free_section.pk],
            'slot_day': ['Mon'], 'slot_start': ['08:00'], 'slot_end': ['09:00'], 'slot_room': ['Room 101'],
        }
        response = self.client.post(url, {**data, 'sections': [self.section.pk, self.free_section.pk]}, HTTP_HX_REQUEST='true')
        self.assertContains(response, 'Choose which assignment each class schedule belongs to.')
        self.assertEqual(TeacherAssignment.objects.count(), 1)

        response = self.client.post(url, {**data, 'slot_end': ['07:00']}, HTTP_HX_REQUEST='true')
        self.assertContains(response, 'End time must be later than start time.')
        self.assertContains(response, '"end": "07:00"')
        self.assertEqual(TeacherAssignment.objects.count(), 1)

        response = self.client.post(url, data, HTTP_HX_REQUEST='true')
        self.assertIn('close-modal', json.loads(response['HX-Trigger']))
        assignment = TeacherAssignment.objects.get(section=self.free_section)
        self.assertEqual(assignment.schedules.get().room, 'Room 101')

    def test_batch_schedules_each_subject_and_rolls_back_if_they_overlap(self):
        english = Subject.objects.create(name='English', code='ENG7', grade_level=self.subject.grade_level)
        url = reverse('academics:assignment_create')
        data = {
            'teacher': self.teacher.pk, 'school_year': self.year.pk,
            'subjects': [self.subject.pk, english.pk], 'sections': [self.free_section.pk],
        }
        drafts = {
            f'{self.subject.pk}:{self.free_section.pk}': [
                {'day': 'Mon', 'start': '08:00', 'end': '09:00', 'room': 'Room 101'},
            ],
            f'{english.pk}:{self.free_section.pk}': [
                {'day': 'Mon', 'start': '08:30', 'end': '09:30', 'room': 'Room 102'},
            ],
        }
        response = self.client.post(url, {**data, 'schedule_drafts': json.dumps(drafts)}, HTTP_HX_REQUEST='true')
        self.assertContains(response, 'Teacher schedule conflict on Monday')
        self.assertEqual(response.context['schedule_drafts'], drafts)
        self.assertFalse(TeacherAssignment.objects.filter(section=self.free_section).exists())

        drafts[f'{english.pk}:{self.free_section.pk}'][0].update(start='09:00', end='10:00')
        response = self.client.post(url, {**data, 'schedule_drafts': json.dumps(drafts)}, HTTP_HX_REQUEST='true')
        self.assertIn('close-modal', json.loads(response['HX-Trigger']))
        assignments = TeacherAssignment.objects.filter(section=self.free_section)
        self.assertEqual(assignments.get(subject=self.subject).schedules.get().room, 'Room 101')
        self.assertEqual(assignments.get(subject=english).schedules.get().room, 'Room 102')

    def test_database_rejects_duplicate_slots(self):
        with self.assertRaises(IntegrityError), transaction.atomic():
            TeacherAssignment.objects.create(
                teacher=self.other_teacher, subject=self.subject, section=self.section, school_year=self.year,
            )

    def test_single_assignment_rejects_grade_mismatch_and_can_repair_existing_row(self):
        grade_eight = GradeLevel.objects.create(name='Grade 8', level=8)
        english = Subject.objects.create(name='English', code='ENG8', grade_level=grade_eight)
        data = {**self.data, 'subject': english.pk, 'section': self.free_section.pk}
        response = self.client.post(reverse('academics:assignment_create'), data, HTTP_HX_REQUEST='true')
        self.assertContains(response, 'Choose a subject that belongs to the section')
        self.assertEqual(TeacherAssignment.objects.count(), 1)

        legacy = TeacherAssignment.objects.create(
            teacher=self.other_teacher, subject=english, section=self.free_section, school_year=self.year,
        )
        response = self.client.get(reverse('academics:assignment_list'))
        self.assertContains(response, 'Grade mismatch · subject belongs to Grade 8')
        edit_url = reverse('academics:assignment_edit', args=[legacy.pk])
        response = self.client.get(edit_url, HTTP_HX_REQUEST='true')
        self.assertContains(response, 'ENG8 belongs to Grade 8')
        self.assertEqual(response.context['form']['grade'].value(), self.section.grade_level_id)

        response = self.client.post(edit_url, {
            **data, 'subject': self.subject.pk, 'grade': self.section.grade_level_id,
        })
        self.assertRedirects(response, reverse('academics:assignment_list'))
        legacy.refresh_from_db()
        self.assertEqual(legacy.subject_id, self.subject.pk)
        self.assertEqual(legacy.section_id, self.free_section.pk)

    def test_bulk_rejects_mixed_grades_without_creating_any_assignments(self):
        grade_eight = GradeLevel.objects.create(name='Grade 8', level=8)
        english = Subject.objects.create(name='English', code='ENG8', grade_level=grade_eight)
        grade_eight_section = Section.objects.create(name='Diamond', grade_level=grade_eight, school_year=self.year)
        url = reverse('academics:assignment_bulk_create')
        data = {
            'teacher': self.teacher.pk, 'school_year': self.year.pk,
            'subjects': [self.subject.pk, english.pk], 'sections': [self.free_section.pk, grade_eight_section.pk],
        }
        for grade in ('', grade_eight.pk):
            with self.subTest(grade=grade):
                response = self.client.post(url, {**data, 'grade': grade}, HTTP_HX_REQUEST='true')
                self.assertContains(response, 'Select subjects and sections from one matching grade.')
                self.assertEqual(TeacherAssignment.objects.count(), 1)

    def test_schedule_creation_conflict_detection_and_display(self):
        english = Subject.objects.create(name='English', code='ENG7', grade_level=self.subject.grade_level)

        # 1. Assign schedule to existing assignment (Ana Reyes, Math, Grade 7-A, Mon/Wed 08:00-09:00, Room 101)
        edit_url = reverse('academics:assignment_edit', args=[self.assignment.pk])
        res = self.client.post(edit_url, {
            'teacher': self.teacher.pk,
            'subject': self.subject.pk,
            'section': self.section.pk,
            'school_year': self.year.pk,
            'days': ['Mon', 'Wed'],
            'start_time': '08:00',
            'end_time': '09:00',
            'room': 'Room 101',
        })
        self.assertRedirects(res, reverse('academics:assignment_list'))
        self.assignment.refresh_from_db()
        self.assertEqual(self.assignment.days_display, 'Mon, Wed')
        self.assertEqual(self.assignment.time_range, '8:00 AM – 9:00 AM')
        self.assertEqual(self.assignment.room, 'Room 101')

        # 2. Invalid time range (end <= start) rejected
        res_bad = self.client.post(reverse('academics:assignment_create'), {
            'teacher': self.other_teacher.pk,
            'subject': english.pk,
            'section': self.free_section.pk,
            'school_year': self.year.pk,
            'days': ['Mon'],
            'start_time': '10:00',
            'end_time': '09:00',
        })
        self.assertContains(res_bad, 'End time must be later than start time.')

        # 3. Teacher schedule conflict: Ana Reyes on Mon 08:30-09:30 in Section B
        res_teacher_conflict = self.client.post(reverse('academics:assignment_create'), {
            'teacher': self.teacher.pk,
            'subject': english.pk,
            'section': self.free_section.pk,
            'school_year': self.year.pk,
            'days': ['Mon', 'Fri'],
            'start_time': '08:30',
            'end_time': '09:30',
        })
        self.assertContains(res_teacher_conflict, 'Teacher schedule conflict')

        # 4. Section schedule conflict: Another teacher in Grade 7-A on Wed 08:00-09:00
        res_section_conflict = self.client.post(reverse('academics:assignment_create'), {
            'teacher': self.other_teacher.pk,
            'subject': english.pk,
            'section': self.section.pk,
            'school_year': self.year.pk,
            'days': ['Wed'],
            'start_time': '08:00',
            'end_time': '09:00',
        })
        self.assertContains(res_section_conflict, 'Section schedule conflict')

        # 5. Back-to-back non-overlapping slot (09:00-10:00) succeeds
        res_ok = self.client.post(reverse('academics:assignment_create'), {
            'teacher': self.other_teacher.pk,
            'subject': english.pk,
            'section': self.section.pk,
            'school_year': self.year.pk,
            'days': ['Mon', 'Wed'],
            'start_time': '09:00',
            'end_time': '10:00',
            'room': 'Room 102',
        })
        self.assertRedirects(res_ok, reverse('academics:assignment_list'))
        list_resp = self.client.get(reverse('academics:assignment_list'))
        self.assertContains(list_resp, '8:00 AM – 9:00 AM')
        self.assertContains(list_resp, 'Room 102')

    def test_different_schedules_per_day_and_conflict_detection(self):
        english = Subject.objects.create(name='English', code='ENG7B', grade_level=self.subject.grade_level)
        edit_url = reverse('academics:assignment_edit', args=[self.assignment.pk])

        # Intra-assignment overlap on Monday is rejected
        res_self = self.client.post(edit_url, {
            'teacher': self.teacher.pk,
            'subject': self.subject.pk,
            'section': self.section.pk,
            'school_year': self.year.pk,
            'slot_day': ['Mon', 'Mon'],
            'slot_start': ['08:00', '08:30'],
            'slot_end': ['09:00', '09:30'],
            'slot_room': ['Room 101', 'Room 101'],
        })
        self.assertContains(res_self, 'Overlapping schedule on Monday')

        # Save different schedules per day: Mon/Wed 8:00-9:00 (Room 101) & Fri 10:00-11:30 (Lab 1)
        res_save = self.client.post(edit_url, {
            'teacher': self.teacher.pk,
            'subject': self.subject.pk,
            'section': self.section.pk,
            'school_year': self.year.pk,
            'slot_day': ['Mon', 'Wed', 'Fri'],
            'slot_start': ['08:00', '08:00', '10:00'],
            'slot_end': ['09:00', '09:00', '11:30'],
            'slot_room': ['Room 101', 'Room 101', 'Lab 1'],
        })
        self.assertRedirects(res_save, reverse('academics:assignment_list'))
        self.assignment.refresh_from_db()
        groups = self.assignment.schedule_groups
        self.assertEqual(len(groups), 2)
        self.assertEqual(groups[0]['days'], 'Mon, Wed')
        self.assertEqual(groups[0]['time_range'], '8:00 AM – 9:00 AM')
        self.assertEqual(groups[1]['days'], 'Fri')
        self.assertEqual(groups[1]['time_range'], '10:00 AM – 11:30 AM')
        self.assertEqual(groups[1]['room'], 'Lab 1')

        # Teacher conflict specifically on Friday's distinct time (10:30-11:30)
        res_t_conflict = self.client.post(reverse('academics:assignment_create'), {
            'teacher': self.teacher.pk,
            'subject': english.pk,
            'section': self.free_section.pk,
            'school_year': self.year.pk,
            'slot_day': ['Fri'],
            'slot_start': ['10:30'],
            'slot_end': ['11:30'],
            'slot_room': ['Room 103'],
        })
        self.assertContains(res_t_conflict, 'Teacher schedule conflict on Friday')

        # Section conflict specifically on Friday's distinct time (11:00-12:00)
        res_s_conflict = self.client.post(reverse('academics:assignment_create'), {
            'teacher': self.other_teacher.pk,
            'subject': english.pk,
            'section': self.section.pk,
            'school_year': self.year.pk,
            'slot_day': ['Fri'],
            'slot_start': ['11:00'],
            'slot_end': ['12:00'],
            'slot_room': ['Room 103'],
        })
        self.assertContains(res_s_conflict, 'Section schedule conflict on Friday')

        # Friday 08:00-09:00 is FREE for both teacher and section (since Friday Math is 10:00-11:30)
        res_free = self.client.post(reverse('academics:assignment_create'), {
            'teacher': self.teacher.pk,
            'subject': english.pk,
            'section': self.section.pk,
            'school_year': self.year.pk,
            'slot_day': ['Fri'],
            'slot_start': ['08:00'],
            'slot_end': ['09:00'],
            'slot_room': ['Room 101'],
        })
        self.assertRedirects(res_free, reverse('academics:assignment_list'))
