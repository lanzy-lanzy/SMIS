from django.shortcuts import render, redirect, get_object_or_404
from django.contrib import messages
from django.http import HttpResponse, JsonResponse
from django.views.decorators.http import require_POST
from django.core.paginator import Paginator
from django.db.models import Q, Count
from django.utils import timezone
from datetime import timedelta
from .models import Form137Record
from .utils import BACK_PAGE_LEVELS, build_form137_pages, build_grade_blocks
from students.models import Student
from grades.models import Grade
from academics.models import SchoolProfile, SchoolYear, GradeLevel, GradingPeriod, Subject
from academics.filters import select_school_year
from accounts.models import AuditLog
from accounts.decorators import role_required


def _form137_print_context(student, school_year, record, grade_blocks):
    pages = build_form137_pages(grade_blocks)
    year_blocks = [block for block in grade_blocks if block['school_year'] == school_year]
    active_grade = year_blocks[-1]['grade_level'] if year_blocks else record.grade_level
    has_back_grades = any(not block['is_blank'] for block in pages['back_blocks'])
    has_front_grades = any(not block['is_blank'] for block in pages['front_blocks'])
    show_back = has_back_grades and (active_grade.level in BACK_PAGE_LEVELS or not has_front_grades)
    return {
        'student': student,
        'school_year': school_year,
        'record': record,
        'school_head_name': SchoolProfile.current().principal_name,
        'show_back': show_back,
        **pages,
    }


@role_required('admin', 'registrar')
def form137_list(request):
    school_years = list(SchoolYear.objects.order_by('-is_current', '-name'))
    grade_levels = GradeLevel.objects.all()
    
    sy_filter, year = select_school_year(request.GET.get('sy'), school_years)
    gl_filter = request.GET.get('gl', '')
    query = request.GET.get('q', '')
    
    records = Form137Record.objects.select_related(
        'student', 'school_year', 'grade_level', 'generated_by'
    ).all()
    
    if year:
        records = records.filter(school_year=year)
    if gl_filter:
        records = records.filter(grade_level_id=gl_filter)
    if query:
        records = records.filter(
            Q(student__first_name__icontains=query) |
            Q(student__last_name__icontains=query) |
            Q(student__lrn__icontains=query)
        )
    
    # Stats
    total_records = records.count()
    printed_count = records.filter(is_printed=True).count()
    unprinted_count = total_records - printed_count
    this_month_count = records.filter(
        date_generated__year=timezone.now().year,
        date_generated__month=timezone.now().month
    ).count()

    paginator = Paginator(records, 15)
    page = request.GET.get('page', 1)
    records_page = paginator.get_page(page)
    pagination_params = request.GET.copy()
    pagination_params.pop('page', None)
    pagination_params['sy'] = sy_filter

    return render(request, 'form137/form137_list.html', {
        'records': records_page,
        'school_years': school_years,
        'grade_levels': grade_levels,
        'sy_filter': sy_filter,
        'gl_filter': gl_filter,
        'query': query,
        'pagination_query': pagination_params.urlencode(),
        'total_records': total_records,
        'printed_count': printed_count,
        'unprinted_count': unprinted_count,
        'this_month_count': this_month_count,
    })


@role_required('admin', 'registrar')
def form137_generate(request, student_pk, sy_pk):
    student = get_object_or_404(Student, pk=student_pk)
    school_year = get_object_or_404(SchoolYear, pk=sy_pk)

    grade_blocks = build_grade_blocks(student)

    if not grade_blocks:
        messages.warning(request, 'No validated grades found for this student.')
        return redirect('form137:form137_list')

    year_blocks = [block for block in grade_blocks if block['school_year'] == school_year]
    grade_level = (year_blocks or grade_blocks)[-1]['grade_level']

    record, created = Form137Record.objects.get_or_create(
        student=student,
        school_year=school_year,
        grade_level=grade_level,
        defaults={'generated_by': request.user}
    )

    if created:
        AuditLog.objects.create(
            user=request.user,
            action='form137_generate',
            model_name='Form137Record',
            object_id=str(record.id),
            description=f'Generated Form 137 for {student.full_name}'
        )

    return render(request, 'form137/form137_print.html', _form137_print_context(
        student,
        school_year,
        record,
        grade_blocks,
    ))


@role_required('admin', 'registrar')
def form137_preview(request, record_pk):
    record = get_object_or_404(Form137Record.objects.select_related('student', 'school_year', 'grade_level'), pk=record_pk)

    return render(request, 'form137/form137_print.html', _form137_print_context(
        record.student,
        record.school_year,
        record,
        build_grade_blocks(record.student),
    ))


@role_required('admin', 'registrar')
@require_POST
def form137_mark_printed(request, record_pk):
    """Mark a Form 137 record as printed; called from the print view and record list."""
    record = get_object_or_404(Form137Record, pk=record_pk)

    was_printed = record.is_printed
    if not was_printed:
        record.is_printed = True
        record.save(update_fields=['is_printed'])
        AuditLog.objects.create(
            user=request.user,
            action='form137_print',
            model_name='Form137Record',
            object_id=str(record.id),
            description=f'Marked Form 137 as printed for {record.student.full_name} ({record.school_year})'
        )

    return JsonResponse({
        'status': 'ok',
        'record_id': record.id,
        'is_printed': record.is_printed,
        'newly_marked': not was_printed,
    })


@role_required('admin', 'registrar')
def form137_bulk_generate(request):
    if request.method == 'POST':
        sy_pk = request.POST.get('school_year')
        school_year = get_object_or_404(SchoolYear, pk=sy_pk)
        
        students_with_grades = Student.objects.filter(
            grades__school_year=school_year,
            grades__status__in=['validated', 'locked']
        ).distinct()
        
        count = 0
        for student in students_with_grades:
            grades = Grade.objects.filter(
                student=student,
                school_year=school_year,
                status__in=['validated', 'locked']
            ).select_related('section__grade_level', 'subject__grade_level')
            
            grade = grades.first()
            if grade:
                grade_level = grade.section.grade_level if grade.section else grade.subject.grade_level
                record, created = Form137Record.objects.get_or_create(
                    student=student,
                    school_year=school_year,
                    grade_level=grade_level,
                    defaults={'generated_by': request.user}
                )
                if created:
                    count += 1
        
        messages.success(request, f'{count} Form 137 records generated successfully.')
        return redirect('form137:form137_list')
    
    school_years = SchoolYear.objects.all()
    return render(request, 'form137/bulk_generate.html', {
        'school_years': school_years
    })


@role_required('admin', 'registrar')
def form137_export(request):
    import csv
    
    response = HttpResponse(content_type='text/csv')
    response['Content-Disposition'] = 'attachment; filename="form137_records_export.csv"'
    
    writer = csv.writer(response)
    writer.writerow(['Student Name', 'LRN', 'School Year', 'Grade Level', 'Generated By', 'Date Generated', 'Printed'])
    
    records = Form137Record.objects.select_related(
        'student', 'school_year', 'grade_level', 'generated_by'
    ).all()
    
    for record in records:
        writer.writerow([
            record.student.full_name,
            record.student.lrn,
            record.school_year.name,
            record.grade_level.name,
            record.generated_by.get_full_name() if record.generated_by else '',
            record.date_generated.strftime('%Y-%m-%d'),
            'Yes' if record.is_printed else 'No',
        ])
    
    return response
