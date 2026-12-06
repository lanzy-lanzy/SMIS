from django import forms
from academics.models import SchoolYear, Section
from .models import Student
from .promotion import promotion_sections


class StudentSectionSelect(forms.Select):
    def create_option(self, *args, **kwargs):
        option = super().create_option(*args, **kwargs)
        instance = getattr(option['value'], 'instance', None)
        if isinstance(instance, Section):
            option['attrs']['data-year'] = instance.school_year_id
            option['attrs']['data-grade'] = instance.grade_level_id
        return option


class StudentForm(forms.ModelForm):
    class Meta:
        model = Student
        fields = ('lrn', 'first_name', 'middle_name', 'last_name', 'suffix', 'sex', 
                  'birthdate', 'birthplace', 'address',
                  'parent_name', 'parent_address',
                  'grade_level', 'section', 'school_year', 'status')
        widgets = {
            'birthdate': forms.DateInput(attrs={'type': 'date'}),
            'section': StudentSectionSelect(),
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields['section'].queryset = Section.objects.select_related(
            'grade_level', 'school_year'
        ).order_by('grade_level__level', 'name')
        self.fields['section'].empty_label = 'Select section'
        self.fields['school_year'].queryset = SchoolYear.objects.order_by('-is_current', '-name')
        if not self.instance.pk:
            current_sy = SchoolYear.objects.filter(is_current=True).first()
            if current_sy:
                self.initial.setdefault('school_year', current_sy)

        for field_name, field in self.fields.items():
            if field_name != 'sex' and field_name != 'status':
                field.widget.attrs.update({
                    'class': 'w-full px-4 py-2 border border-gray-300 dark:border-gray-600 rounded-lg focus:ring-2 focus:ring-primary-500 focus:border-transparent dark:bg-gray-700 dark:text-white'
                })
            else:
                field.widget.attrs.update({
                    'class': 'w-full px-4 py-2 border border-gray-300 dark:border-gray-600 rounded-lg focus:ring-2 focus:ring-primary-500 focus:border-transparent dark:bg-gray-700 dark:text-white'
                })

        # The address fields are TextAreas, which default to a ten-row box and a
        # draggable resize handle. Pin them to one line so they match every other
        # field's height, and drop the handle so the box cannot be stretched.
        for field in self.fields.values():
            if isinstance(field.widget, forms.Textarea):
                field.widget.attrs['rows'] = 1
                field.widget.attrs['class'] += ' resize-none'

        # Status describes the pupil's enrolment (Transferred In / Out,
        # Balik-Aral, Repeater), so it is chosen explicitly. A record saved
        # under the old status set keeps its value when edited.
        status_field = self.fields['status']
        status_field.required = True
        options = [('', 'Select status')] + list(Student.STATUS_CHOICES)
        current = self.instance.status
        if self.instance.pk and current and current not in dict(Student.STATUS_CHOICES):
            options.append((current, self.instance.get_status_display()))
        status_field.choices = options

    def clean_grade_level(self):
        level = self.cleaned_data['grade_level']
        current_level = self.instance.grade_level
        if self.instance.pk and current_level and level and level.level > current_level.level:
            raise forms.ValidationError('Use Promote on the student profile to move to a higher grade.')
        return level

    def clean(self):
        cleaned = super().clean()
        section = cleaned.get('section')
        school_year = cleaned.get('school_year')
        grade_level = cleaned.get('grade_level')
        if section and school_year and section.school_year_id != school_year.pk:
            self.add_error('section', 'Selected section does not belong to the chosen school year.')
        if section and grade_level and section.grade_level_id != grade_level.pk:
            self.add_error('section', 'Selected section does not belong to the chosen grade level.')
        return cleaned


class StudentCreateForm(StudentForm):
    class Meta(StudentForm.Meta):
        fields = tuple(field for field in StudentForm.Meta.fields if field not in ('phone', 'parent_phone'))


class StudentPromotionForm(forms.Form):
    section = forms.ModelChoiceField(
        queryset=None, label='Destination section', empty_label='Choose a section',
        widget=forms.Select(attrs={
            'class': 'w-full px-4 py-2 text-sm',
            'aria-describedby': 'promotion-requirements',
        }),
    )
    source_year = forms.IntegerField(widget=forms.HiddenInput)
    source_grade = forms.IntegerField(widget=forms.HiddenInput)

    def __init__(self, *args, student, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields['section'].queryset = promotion_sections(student)
        self.fields['section'].label_from_instance = (
            lambda section: f'{section} ({section.school_year})'
        )
        self.initial.update(source_year=student.school_year_id, source_grade=student.grade_level_id)
