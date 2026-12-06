from django.test import TestCase
from django.urls import reverse

from academics.models import GradeLevel, SchoolYear, Section
from accounts.models import User


class SectionCarryOverTests(TestCase):
    def setUp(self):
        self.admin = User.objects.create_user(username='admin', role='admin')
        self.adviser = User.objects.create_user(
            username='adviser1', first_name='Maria', last_name='Cruz', role='teacher'
        )
        self.grade7 = GradeLevel.objects.create(name='Grade 7', level=7)
        self.grade8 = GradeLevel.objects.create(name='Grade 8', level=8)
        self.sy_2026 = SchoolYear.objects.create(name='2026-2027', is_current=True)
        self.sec_rizal = Section.objects.create(
            name='Rizal', grade_level=self.grade7, school_year=self.sy_2026, adviser=self.adviser
        )
        self.sec_mabini = Section.objects.create(
            name='Mabini', grade_level=self.grade8, school_year=self.sy_2026
        )
        self.client.force_login(self.admin)

    def test_switching_current_school_year_carries_over_sections(self):
        sy_2027 = SchoolYear.objects.create(name='2027-2028', is_current=False)
        self.assertEqual(Section.objects.filter(school_year=sy_2027).count(), 0)

        response = self.client.post(
            reverse('academics:school_year_edit', args=[sy_2027.pk]),
            {'name': '2027-2028', 'is_current': 'on'},
        )
        self.assertRedirects(response, reverse('academics:school_year_list'))

        carried = list(
            Section.objects.filter(school_year=sy_2027)
            .order_by('grade_level__level', 'name')
            .values_list('name', 'grade_level_id', 'adviser_id')
        )
        self.assertEqual(
            carried,
            [
                ('Rizal', self.grade7.pk, self.adviser.pk),
                ('Mabini', self.grade8.pk, None),
            ],
        )
        # Original 2026-2027 sections remain untouched
        self.assertEqual(Section.objects.filter(school_year=self.sy_2026).count(), 2)

    def test_creating_school_year_via_view_carries_over_sections(self):
        response = self.client.post(
            reverse('academics:school_year_create'),
            {'name': '2027-2028', 'is_current': 'on'},
        )
        self.assertRedirects(response, reverse('academics:school_year_list'))
        sy_2027 = SchoolYear.objects.get(name='2027-2028')
        self.assertTrue(sy_2027.is_current)
        self.assertEqual(Section.objects.filter(school_year=sy_2027).count(), 2)

        # Creating another school year as non-current also carries over sections
        response = self.client.post(
            reverse('academics:school_year_create'),
            {'name': '2028-2029'},
        )
        self.assertRedirects(response, reverse('academics:school_year_list'))
        sy_2028 = SchoolYear.objects.get(name='2028-2029')
        self.assertFalse(sy_2028.is_current)
        self.assertEqual(Section.objects.filter(school_year=sy_2028).count(), 2)

    def test_carried_sections_are_crud_manageable_and_reswitching_preserves_changes(self):
        sy_2027 = SchoolYear.objects.create(name='2027-2028', is_current=True)
        self.assertEqual(Section.objects.filter(school_year=sy_2027).count(), 2)

        # Edit one carried section in 2027-2028
        rizal_2027 = Section.objects.get(school_year=sy_2027, name='Rizal')
        self.client.post(
            reverse('academics:section_edit', args=[rizal_2027.pk]),
            {
                'name': 'Rizal-Honors',
                'grade_level': self.grade7.pk,
                'school_year': sy_2027.pk,
                'adviser': '',
            },
        )
        # Delete the other carried section in 2027-2028
        mabini_2027 = Section.objects.get(school_year=sy_2027, name='Mabini')
        self.client.post(reverse('academics:section_delete', args=[mabini_2027.pk]))

        # Create a brand new section in 2027-2028
        self.client.post(
            reverse('academics:section_create'),
            {
                'name': 'Bonifacio',
                'grade_level': self.grade8.pk,
                'school_year': sy_2027.pk,
                'adviser': self.adviser.pk,
            },
        )

        # Switch back to 2026-2027 and then back to 2027-2028
        self.sy_2026.is_current = True
        self.sy_2026.save()
        sy_2027.refresh_from_db()
        sy_2027.is_current = True
        sy_2027.save()

        # 2027-2028 CRUD changes must remain intact (deleted Mabini is not resurrected)
        names_2027 = set(Section.objects.filter(school_year=sy_2027).values_list('name', flat=True))
        self.assertEqual(names_2027, {'Rizal-Honors', 'Bonifacio'})

        # 2026-2027 history must remain completely untouched
        names_2026 = set(Section.objects.filter(school_year=self.sy_2026).values_list('name', flat=True))
        self.assertEqual(names_2026, {'Rizal', 'Mabini'})
        self.sec_rizal.refresh_from_db()
        self.assertEqual(self.sec_rizal.adviser, self.adviser)

    def test_empty_school_year_shows_manual_carryover_button_and_copies_sections(self):
        sy_2027 = SchoolYear.objects.create(name='2027-2028', is_current=False)

        list_response = self.client.get(reverse('academics:section_list'), {'school_year': sy_2027.pk})
        self.assertContains(list_response, 'Copy sections from 2026-2027')

        post_response = self.client.post(
            reverse('academics:section_carry_over'),
            {'target_year': sy_2027.pk, 'source_year': self.sy_2026.pk},
        )
        self.assertRedirects(
            post_response,
            f"{reverse('academics:section_list')}?school_year={sy_2027.pk}",
        )
        self.assertEqual(Section.objects.filter(school_year=sy_2027).count(), 2)

    def test_carryover_button_visible_for_current_and_future_years_even_when_non_empty(self):
        sy_2025 = SchoolYear.objects.create(name='2025-2026', is_current=False)
        Section.objects.create(name='Rizal', grade_level=self.grade7, school_year=sy_2025)
        Section.objects.create(name='Luna', grade_level=self.grade7, school_year=sy_2025)
        sy_2027 = SchoolYear.objects.create(name='2027-2028', is_current=False)
        Section.objects.create(name='Rizal', grade_level=self.grade7, school_year=sy_2027)

        # Current year (non-empty) still sees carry over from previous year 2025-2026
        current_resp = self.client.get(reverse('academics:section_list'), {'school_year': self.sy_2026.pk})
        self.assertContains(current_resp, 'Carry over from 2025-2026')

        # Future year (non-empty) still sees carry over from previous year 2026-2027
        future_resp = self.client.get(reverse('academics:section_list'), {'school_year': sy_2027.pk})
        self.assertContains(future_resp, 'Carry over from 2026-2027')

        # Past year does not show carry over button
        past_resp = self.client.get(reverse('academics:section_list'), {'school_year': sy_2025.pk})
        self.assertNotContains(past_resp, 'Carry over from')

        # Triggering carryover into current year only adds the missing section ('Luna')
        self.client.post(
            reverse('academics:section_carry_over'),
            {'target_year': self.sy_2026.pk, 'source_year': sy_2025.pk},
        )
        self.assertEqual(
            set(Section.objects.filter(school_year=self.sy_2026).values_list('name', flat=True)),
            {'Rizal', 'Mabini', 'Luna'},
        )
