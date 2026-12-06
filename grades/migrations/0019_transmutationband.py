from decimal import Decimal
from django.db import migrations, models


DEFAULT_BANDS = [
    (Decimal('99.50'), Decimal('100.00'), 100),
    (Decimal('98.32'), Decimal('99.49'), 99),
    (Decimal('97.14'), Decimal('98.31'), 98),
    (Decimal('95.96'), Decimal('97.13'), 97),
    (Decimal('94.78'), Decimal('95.95'), 96),
    (Decimal('93.60'), Decimal('94.77'), 95),
    (Decimal('92.42'), Decimal('93.59'), 94),
    (Decimal('91.24'), Decimal('92.41'), 93),
    (Decimal('90.06'), Decimal('91.23'), 92),
    (Decimal('88.88'), Decimal('90.05'), 91),
    (Decimal('87.70'), Decimal('88.87'), 90),
    (Decimal('86.52'), Decimal('87.69'), 89),
    (Decimal('85.34'), Decimal('86.51'), 88),
    (Decimal('84.16'), Decimal('85.33'), 87),
    (Decimal('82.98'), Decimal('84.15'), 86),
    (Decimal('81.80'), Decimal('82.97'), 85),
    (Decimal('80.62'), Decimal('81.79'), 84),
    (Decimal('79.44'), Decimal('80.61'), 83),
    (Decimal('78.26'), Decimal('79.43'), 82),
    (Decimal('77.08'), Decimal('78.25'), 81),
    (Decimal('75.90'), Decimal('77.07'), 80),
    (Decimal('74.72'), Decimal('75.89'), 79),
    (Decimal('73.54'), Decimal('74.71'), 78),
    (Decimal('72.36'), Decimal('73.53'), 77),
    (Decimal('71.18'), Decimal('72.35'), 76),
    (Decimal('70.00'), Decimal('71.17'), 75),
    (Decimal('65.34'), Decimal('69.99'), 74),
    (Decimal('60.67'), Decimal('65.33'), 73),
    (Decimal('56.01'), Decimal('60.66'), 72),
    (Decimal('51.34'), Decimal('56.00'), 71),
    (Decimal('46.67'), Decimal('51.33'), 70),
    (Decimal('42.01'), Decimal('46.66'), 69),
    (Decimal('37.34'), Decimal('42.00'), 68),
    (Decimal('32.68'), Decimal('37.33'), 67),
    (Decimal('28.01'), Decimal('32.67'), 66),
    (Decimal('23.35'), Decimal('28.00'), 65),
    (Decimal('18.68'), Decimal('23.34'), 64),
    (Decimal('14.01'), Decimal('18.67'), 63),
    (Decimal('9.35'), Decimal('14.00'), 62),
    (Decimal('4.68'), Decimal('9.34'), 61),
    (Decimal('0.00'), Decimal('4.67'), 60),
]


def seed_transmutation_bands(apps, schema_editor):
    TransmutationBand = apps.get_model('grades', 'TransmutationBand')
    if not TransmutationBand.objects.exists():
        TransmutationBand.objects.bulk_create([
            TransmutationBand(min_initial=low, max_initial=high, transmuted_grade=term)
            for low, high, term in DEFAULT_BANDS
        ])


class Migration(migrations.Migration):

    dependencies = [
        ('grades', '0018_reconcile_approved_submission_grades'),
    ]

    operations = [
        migrations.CreateModel(
            name='TransmutationBand',
            fields=[
                ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
                ('min_initial', models.DecimalField(decimal_places=2, max_digits=5)),
                ('max_initial', models.DecimalField(decimal_places=2, max_digits=5)),
                ('transmuted_grade', models.PositiveSmallIntegerField(unique=True)),
            ],
            options={
                'ordering': ['-min_initial', '-transmuted_grade'],
            },
        ),
        migrations.RunPython(seed_transmutation_bands, migrations.RunPython.noop),
    ]
