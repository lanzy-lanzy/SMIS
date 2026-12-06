from decimal import Decimal
from django import forms
from .models import TransmutationBand


class TransmutationBandForm(forms.ModelForm):
    class Meta:
        model = TransmutationBand
        fields = ('min_initial', 'max_initial', 'transmuted_grade')
        labels = {
            'min_initial': 'Initial Grade (Min)',
            'max_initial': 'Initial Grade (Max)',
            'transmuted_grade': 'Term Grade',
        }
        widgets = {
            'min_initial': forms.NumberInput(attrs={'step': '0.01', 'min': '0', 'max': '100'}),
            'max_initial': forms.NumberInput(attrs={'step': '0.01', 'min': '0', 'max': '100'}),
            'transmuted_grade': forms.NumberInput(attrs={'step': '1', 'min': '0', 'max': '100'}),
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        for field in self.fields.values():
            field.widget.attrs.update({
                'class': 'w-full px-3.5 py-2 text-sm border border-gray-300 dark:border-gray-600 rounded-lg focus:ring-2 focus:ring-primary-500 focus:border-transparent dark:bg-gray-700 dark:text-white',
            })

    def clean(self):
        cleaned = super().clean()
        low = cleaned.get('min_initial')
        high = cleaned.get('max_initial')
        term = cleaned.get('transmuted_grade')
        if low is not None and (low < Decimal('0') or low > Decimal('100')):
            self.add_error('min_initial', 'Minimum initial grade must be between 0.00 and 100.00.')
        if high is not None and (high < Decimal('0') or high > Decimal('100')):
            self.add_error('max_initial', 'Maximum initial grade must be between 0.00 and 100.00.')
        if low is not None and high is not None and low > high:
            self.add_error('max_initial', 'Maximum initial grade must be greater than or equal to minimum.')
        if term is not None and (term < 0 or term > 100):
            self.add_error('transmuted_grade', 'Term grade must be between 0 and 100.')
        return cleaned
