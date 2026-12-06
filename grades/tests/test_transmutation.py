from decimal import Decimal
import re

from django.test import TestCase
from django.urls import reverse

from accounts.models import User
from grades.models import TRANSMUTATION_BANDS, TransmutationBand, transmute_grade


class TransmutationManagementTests(TestCase):
    def setUp(self):
        self.admin = User.objects.create_user(username='admin-tr', role='admin')
        self.teacher = User.objects.create_user(username='teacher-tr', role='teacher')
        self.registrar = User.objects.create_user(username='registrar-tr', role='registrar')

    def test_transmutation_is_admin_only_in_views_and_sidebar(self):
        url = reverse('grades:transmutation_table')
        for user in (self.teacher, self.registrar):
            self.client.force_login(user)
            self.assertNotEqual(self.client.get(url).status_code, 200)
            dash = self.client.get(reverse('dashboard:index'))
            self.assertNotContains(dash, '<span>Transmutation Table</span>')

        self.client.force_login(self.admin)
        response = self.client.get(url)
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, '<span>Transmutation Table</span>')

    def test_sidebar_highlights_only_transmutation_not_class(self):
        self.client.force_login(self.admin)
        response = self.client.get(reverse('grades:transmutation_table'))
        html = response.content.decode()
        # Class link must NOT have is-active while on transmutation table
        class_link = re.search(r'<a href="/grades/"[^>]*>', html)
        self.assertIsNotNone(class_link)
        self.assertNotIn('is-active', class_link.group(0))
        # Transmutation Table link MUST have is-active
        trans_link = re.search(r'<a href="/grades/transmutation/"[^>]*>', html)
        self.assertIsNotNone(trans_link)
        self.assertIn('is-active', trans_link.group(0))

    def test_admin_can_crud_and_reset_transmutation_bands_and_live_transmute_updates(self):
        self.client.force_login(self.admin)
        self.client.get(reverse('grades:transmutation_table'))
        self.assertEqual(TransmutationBand.objects.count(), len(TRANSMUTATION_BANDS))

        # Edit band for term grade 100 so 99.00+ maps to 100
        band_100 = TransmutationBand.objects.get(transmuted_grade=100)
        resp = self.client.post(
            reverse('grades:transmutation_band_edit', args=[band_100.pk]),
            {'min_initial': '99.00', 'max_initial': '100.00', 'transmuted_grade': '100'},
        )
        self.assertRedirects(resp, reverse('grades:transmutation_table'))
        self.assertEqual(transmute_grade(Decimal('99.10')), 100)

        # Delete band for term grade 60 and create a custom band for term grade 59
        band_60 = TransmutationBand.objects.get(transmuted_grade=60)
        self.client.post(reverse('grades:transmutation_band_delete', args=[band_60.pk]))
        self.assertFalse(TransmutationBand.objects.filter(transmuted_grade=60).exists())

        self.client.post(
            reverse('grades:transmutation_band_create'),
            {'min_initial': '0.00', 'max_initial': '4.67', 'transmuted_grade': '59'},
        )
        self.assertEqual(transmute_grade(Decimal('2.00')), 59)

        # Reset restores all default DepEd bands
        self.client.post(reverse('grades:transmutation_reset'))
        self.assertEqual(TransmutationBand.objects.count(), len(TRANSMUTATION_BANDS))
        self.assertEqual(transmute_grade(Decimal('99.10')), 99)
        self.assertEqual(transmute_grade(Decimal('2.00')), 60)
