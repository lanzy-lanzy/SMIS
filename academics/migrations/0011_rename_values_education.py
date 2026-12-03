from django.db import migrations


def rename_values_education(apps, schema_editor):
    subjects = apps.get_model('academics', 'Subject').objects.using(schema_editor.connection.alias)
    aliases = {
        'edukasyon sa pagpapakatao', 'esp', 'values education',
        'gmrc', 'gmrc/values education', 'grmc', 'grmc/values education',
    }
    subject_ids = [
        pk for pk, name in subjects.values_list('pk', 'name')
        if '/'.join(' '.join(part.casefold().split()) for part in name.split('/')) in aliases
    ]
    subjects.filter(pk__in=subject_ids).update(name='GRMC/Values Education')


class Migration(migrations.Migration):
    dependencies = [('academics', '0010_school_profile')]

    operations = [migrations.RunPython(rename_values_education, migrations.RunPython.noop)]
