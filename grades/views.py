from django.shortcuts import render, redirect, get_object_or_404, reverse
from django.contrib import messages
from django.http import HttpResponse, JsonResponse
from django.core.paginator import Paginator
from django.views.decorators.cache import never_cache
from django.db import transaction
from django.db.models import Q, Avg, Count, Exists, Subquery, OuterRef, Case, When, Value, IntegerField, DecimalField
from django.db.models.functions import Lower
from django.utils import timezone
from django.utils.http import urlencode
from django.views.decorators.http import require_POST
from .models import (
    Grade, GradeSubmission, GradeValidation, TransmutationBand, weighted_initial_grade, transmute_grade,
    TRANSMUTATION_BANDS, DESCRIPTOR_BANDS, grade_remarks, scores_missing,
    WW_WEIGHT, PT_WEIGHT, AS_WEIGHT, WW_DOMAIN_SHARES, PT_DOMAIN_SHARES,
)
from .forms import TransmutationBandForm
from academics.filters import subject_name_filter
from academics.models import TeacherAssignment, GradingPeriod, SchoolYear, Section, Subject, GradeLevel
from .mapeh import MAPEH_COMPONENTS, is_mapeh_subject, mapeh_component, merge_mapeh_grades
from students.models import Student, ENROLLED_STATUSES
from accounts.models import AuditLog
from accounts.decorators import (
    role_required,
    admin_required,
    registrar_or_admin_required,
    teacher_or_admin_required,
)


@role_required('admin', 'registrar', 'teacher')
def grade_list(request):
    current_sy = SchoolYear.objects.filter(is_current=True).first()
    periods = list(GradingPeriod.objects.filter(school_year=current_sy)) if current_sy else []
    period_filter = request.GET.get('period')
    selected_period = next((period for period in periods if str(period.pk) == period_filter), None)
    if selected_period is None:
        selected_period = next((period for period in periods if period.is_current), None)

    query = request.GET.get('q', '').strip()
    grade_filter = request.GET.get('grade_level', '')
    section_filter = request.GET.get('section', '')
    subject_filter = request.GET.get('subject', '')
    status_filter = request.GET.get('status', '')
    view_type = 'table' if request.GET.get('view') == 'table' else 'grid'
    status_options = (*GradeSubmission.STATUS_CHOICES, ('unsubmitted', 'Not submitted'))

    assignments = TeacherAssignment.objects.filter(school_year=current_sy)
    if request.user.is_teacher:
        assignments = assignments.filter(teacher=request.user)

    grade_levels = list(GradeLevel.objects.filter(pk__in=assignments.order_by().values('section__grade_level_id')))
    if grade_filter in {str(level.pk) for level in grade_levels}:
        assignments = assignments.filter(section__grade_level_id=grade_filter)
    else:
        grade_filter = ''

    sections = list(Section.objects.filter(
        pk__in=assignments.order_by().values('section_id'),
    ).select_related('grade_level'))
    subjects = list(Subject.objects.filter(
        pk__in=assignments.order_by().values('subject_id'),
    ).select_related('grade_level'))
    if section_filter in {str(section.pk) for section in sections}:
        assignments = assignments.filter(section_id=section_filter)
    else:
        section_filter = ''
    if request.user.is_admin:
        subjects, subject_filter, subject_ids = subject_name_filter(subjects, subject_filter)
        if subject_ids:
            assignments = assignments.filter(subject_id__in=subject_ids)
    elif subject_filter in {str(subject.pk) for subject in subjects}:
        assignments = assignments.filter(subject_id=subject_filter)
    else:
        subject_filter = ''

    for term in query.split():
        assignments = assignments.filter(
            Q(teacher__first_name__icontains=term)
            | Q(teacher__last_name__icontains=term)
            | Q(subject__name__icontains=term)
            | Q(subject__code__icontains=term)
            | Q(section__name__icontains=term)
            | Q(section__grade_level__name__icontains=term)
        )

    if selected_period:
        submissions = GradeSubmission.objects.filter(school_year=current_sy, grading_period=selected_period)
        matching_submission = submissions.filter(
            teacher_id=OuterRef('teacher_id'), subject_id=OuterRef('subject_id'), section_id=OuterRef('section_id'),
        )
        assignments = assignments.annotate(submission_status=Subquery(matching_submission.values('status')[:1]))
        if status_filter == 'unsubmitted':
            assignments = assignments.filter(submission_status__isnull=True)
        elif status_filter in dict(GradeSubmission.STATUS_CHOICES):
            assignments = assignments.filter(submission_status=status_filter)
        else:
            status_filter = ''
    else:
        status_filter = ''

    assignments = assignments.select_related(
        'teacher', 'subject', 'section__grade_level',
    ).annotate(student_count=Count('section__student')).order_by(
        'section__grade_level__level', 'section__grade_level_id', 'section__name', 'subject__name', 'pk',
    )
    assignments_page = Paginator(assignments, 15).get_page(request.GET.get('page', 1))

    filters = {
        'q': query, 'grade_level': grade_filter, 'section': section_filter,
        'subject': subject_filter, 'status': status_filter,
        'period': selected_period.pk if selected_period else '',
    }
    filters_query = urlencode({key: value for key, value in filters.items() if value})
    view_query = f'{filters_query}&view={view_type}' if filters_query else f'view={view_type}'
    context = {
        'assignments': assignments_page,
        'current_sy': current_sy,
        'current_period': selected_period,
        'all_periods': periods,
        'grade_levels': grade_levels,
        'subjects': subjects,
        'sections': sections,
        'query': query,
        'grade_filter': grade_filter,
        'subject_filter': subject_filter,
        'section_filter': section_filter,
        'status_filter': status_filter,
        'status_options': status_options,
        'filters_active': bool(query or grade_filter or section_filter or subject_filter or status_filter),
        'filters_query': filters_query,
        'view_query': view_query,
        'view_type': view_type,
        'can_encode': bool(selected_period and (request.user.is_teacher or request.user.is_admin)),
    }

    if request.headers.get('HX-Request'):
        return render(request, 'grades/partials/class_results.html', context)

    context.update(total_assignments=assignments_page.paginator.count,
                   pending_submissions=0, validated_grades=0, at_risk_count=0)
    if selected_period:
        official_grades = Grade.objects.filter(
            status__in=['validated', 'locked'], school_year=current_sy, grading_period=selected_period,
        )
        if request.user.is_teacher:
            submissions = submissions.filter(teacher=request.user)
            official_grades = official_grades.filter(Exists(TeacherAssignment.objects.filter(
                school_year=current_sy, teacher=request.user,
                subject_id=OuterRef('subject_id'), section_id=OuterRef('section_id'),
            )))
        context.update(
            pending_submissions=submissions.filter(status='pending').count(),
            validated_grades=official_grades.count(),
            at_risk_count=official_grades.filter(quarter_grade__lt=75).values('student').distinct().count(),
        )
    return render(request, 'grades/grade_list.html', context)


IMMUTABLE_GRADE_STATUSES = ('validated', 'locked')
SUBMISSIONS_PER_PAGE = 20


def _parse_weights(post_data, prefix=''):
    """Read the three category weight inputs (percent) from POST data.

    Returns ``(weights, error)``. Missing inputs fall back to the defaults
    (WW 20 / PT 50 / QA 30). Weights must be non-negative and total 100 so the
    weighted scores aggregate into a proper 0-100 term grade.
    """
    try:
        ww = float(post_data.get(f'{prefix}written_weight', '') or WW_WEIGHT)
        pt = float(post_data.get(f'{prefix}performance_weight', '') or PT_WEIGHT)
        as_ = float(post_data.get(f'{prefix}assessment_weight', '') or AS_WEIGHT)
    except (ValueError, TypeError):
        return None, 'Category weights must be valid numbers.'
    if ww < 0 or pt < 0 or as_ < 0:
        return None, 'Category weights cannot be negative.'
    if round(ww + pt + as_, 2) != 100:
        return None, (
            f'Category weights must total 100% (got {ww:g}% + {pt:g}% + {as_:g}% = '
            f'{ww + pt + as_:g}%).'
        )
    return {'ww': ww, 'pt': pt, 'as': as_}, None


def _parse_maxes(post_data, prefix='', fallback=None, is_esp=True):
    """Read the class-wide per-item 'highest possible score' from POST data.

    Each item column has its own maximum (the same test for every learner); the
    category maximum that drives the percentage score is the SUM of its items'
    maxima. Returns ``(maxes, error)`` where ``maxes`` carries the per-item lists
    (``ww_items`` etc., ``None`` where nothing was entered) and the summed totals
    (``ww`` etc.). A category with no item values posted falls back to ``fallback``
    (the currently stored maximum) or 100, so a save that omits a category never
    silently resets it. The optional affective/behavioral domains (``wa``/``pa``/
    ``pb``) instead fall back to 0: posted-but-blank inputs mark a domain unused.
    Only ESP (Values Education) uses these domains; for every other subject they
    are forced to 0/unused regardless of what is posted.
    """
    fallback = fallback or {}

    def items(cat, n):
        out, any_entered = [], False
        for i in range(1, n + 1):
            raw = post_data.get(f'{prefix}{cat}_highest_{i}', '')
            if str(raw).strip():
                any_entered = True
            try:
                out.append(float(raw) if str(raw).strip() else 0)
            except (ValueError, TypeError):
                return None, False
        if any(v < 0 for v in out):
            return 'negative', any_entered
        return out, any_entered

    ww_items, ww_any = items('written', 5)
    pt_items, pt_any = items('performance', 3)
    as_items, as_any = items('assessment', 3)
    if is_esp:
        wa_items, wa_any = items('written_affective', 5)
        pa_items, pa_any = items('performance_affective', 3)
        pb_items, pb_any = items('performance_behavioral', 3)
    else:
        wa_items, wa_any = [0] * 5, False
        pa_items, pa_any = [0] * 3, False
        pb_items, pb_any = [0] * 3, False
    for vals in (ww_items, pt_items, as_items, wa_items, pa_items, pb_items):
        if vals == 'negative':
            return None, 'Highest possible scores must be greater than 0.'
        if vals is None:
            return None, 'Highest possible scores must be valid numbers.'

    def total(vals, any_entered, key):
        s = sum(vals)
        if not any_entered or s <= 0:
            return float(fallback.get(key) or 100)
        return s

    def domain_vals(vals, any_entered, key, cat, n):
        """(total, items) for an optional domain. Posted-but-blank inputs mean the
        class does not use the domain (total 0); absent inputs (a disabled table)
        keep the stored configuration."""
        if any_entered:
            return sum(vals), vals
        if f'{prefix}{cat}_highest_1' in post_data:
            return 0.0, [None] * n
        return float(fallback.get(key) or 0), list(fallback.get(f'{key}_items') or [None] * n)

    wa_total, wa_items = domain_vals(wa_items, wa_any, 'wa', 'written_affective', 5)
    pa_total, pa_items = domain_vals(pa_items, pa_any, 'pa', 'performance_affective', 3)
    pb_total, pb_items = domain_vals(pb_items, pb_any, 'pb', 'performance_behavioral', 3)
    if not is_esp:
        wa_total, wa_items = 0.0, [None] * 5
        pa_total, pa_items = 0.0, [None] * 3
        pb_total, pb_items = 0.0, [None] * 3

    return {
        'ww': total(ww_items, ww_any, 'ww'),
        'pt': total(pt_items, pt_any, 'pt'),
        'qa': total(as_items, as_any, 'qa'),
        'ww_items': ww_items if ww_any else [None] * 5,
        'pt_items': pt_items if pt_any else [None] * 3,
        'as_items': as_items if as_any else [None] * 3,
        'wa': wa_total, 'pa': pa_total, 'pb': pb_total,
        'wa_items': wa_items, 'pa_items': pa_items, 'pb_items': pb_items,
    }, None


def _weights_from_grades(grades):
    """Derive the class weight config for display from the first encoded grade.

    Weights are stored per Grade row but configured per class, so any row's
    values represent the class setup. Falls back to the model defaults.
    """
    first = next((g for g in grades if g is not None), None)
    if first is None:
        ww, pt, as_ = float(WW_WEIGHT), float(PT_WEIGHT), float(AS_WEIGHT)
    else:
        ww = float(first.written_work_weight)
        pt = float(first.performance_task_weight)
        as_ = float(first.assessment_weight)
    return {
        'ww': ww, 'pt': pt, 'as': as_, 'total': round(ww + pt + as_, 2),
        'ww_cognitive': ww * float(WW_DOMAIN_SHARES['cognitive']),
        'ww_affective': ww * float(WW_DOMAIN_SHARES['affective']),
        'pt_cognitive': pt * float(PT_DOMAIN_SHARES['cognitive']),
        'pt_affective': pt * float(PT_DOMAIN_SHARES['affective']),
        'pt_behavioral': pt * float(PT_DOMAIN_SHARES['behavioral']),
    }


def _maxes_from_grades(grades):
    """Derive the class-wide per-item 'highest possible score' for display.

    Like the weights, the maxima are a single class setting (the same test for
    every learner), so they are read from the first encoded grade. Returns the
    per-item lists (``ww_items`` etc.) plus the summed category totals (``ww``
    etc.). Falls back to 100 (with empty item lists) when nothing is encoded yet.
    """
    empty = {'ww': 100.0, 'pt': 100.0, 'qa': 100.0, 'wa': 0.0, 'pa': 0.0, 'pb': 0.0,
             'ww_items': [None] * 5, 'pt_items': [None] * 3, 'as_items': [None] * 3,
             'wa_items': [None] * 5, 'pa_items': [None] * 3, 'pb_items': [None] * 3}
    first = next((g for g in grades if g is not None), None)
    if first is None:
        return empty

    def pick(names):
        return [float(getattr(first, n)) if getattr(first, n) is not None else None
                for n in names]

    return {
        'ww': float(first.written_work_highest or 100),
        'pt': float(first.performance_task_highest or 100),
        'qa': float(first.assessment_highest or 100),
        'ww_items': pick(['written_work_1_highest', 'written_work_2_highest',
                          'written_work_3_highest', 'written_work_4_highest',
                          'written_work_5_highest']),
        'pt_items': pick(['performance_task_1_highest', 'performance_task_2_highest',
                          'performance_task_3_highest']),
        'as_items': pick(['assessment_1_highest', 'assessment_2_highest',
                          'assessment_3_highest']),
        'wa': float(first.written_work_affective_highest or 0),
        'pa': float(first.performance_task_affective_highest or 0),
        'pb': float(first.performance_task_behavioral_highest or 0),
        'wa_items': pick([f'written_work_affective_{i}_highest' for i in range(1, 6)]),
        'pa_items': pick([f'performance_task_affective_{i}_highest' for i in range(1, 4)]),
        'pb_items': pick([f'performance_task_behavioral_{i}_highest' for i in range(1, 4)]),
    }


def _enrolled_students_for_assignment(assignment):
    """Return enrolled students sorted Male first, then Female, alphabetically by last name."""
    return Student.objects.filter(
        grade_level=assignment.section.grade_level,
        section=assignment.section,
        status__in=ENROLLED_STATUSES,
    ).annotate(
        sex_order=Case(
            When(sex='M', then=Value(0)),
            When(sex='F', then=Value(1)),
            default=Value(2),
            output_field=IntegerField(),
        )
    ).order_by('sex_order', Lower('last_name'), Lower('first_name'))


def _enrolled_student_ids(assignment):
    return set(
        Student.objects.filter(
            grade_level=assignment.section.grade_level,
            section=assignment.section,
            status__in=ENROLLED_STATUSES,
        ).values_list('id', flat=True)
    )


def _incomplete_student_count(assignment, grading_period, component=''):
    """Return (incomplete_count, total_enrolled) for this assignment and term.

    A student is considered incomplete if they have no Grade record yet for
    this subject/component/period, or their Grade is still in draft/returned
    status (not yet submitted or validated).
    """
    enrolled_ids = _enrolled_student_ids(assignment)
    if not enrolled_ids:
        return 0, 0
    grade_filter = {
        'student_id__in': enrolled_ids,
        'subject': assignment.subject,
        'section': assignment.section,
        'school_year': assignment.school_year,
        'grading_period': grading_period,
        'status__in': ('submitted', 'validated', 'locked'),
    }
    if component:
        grade_filter['component'] = component
    completed_ids = set(Grade.objects.filter(**grade_filter).values_list('student_id', flat=True))
    return len(enrolled_ids - completed_ids), len(enrolled_ids)


def _can_submit(submission, has_incomplete=False, period_open=True):
    """Whether a grade-entry form may still be edited / submitted.

    Teachers can continue encoding and submitting whenever:
      * the grading period is still open (`period_open` is True), AND
      * either there is no submission yet, the submission was returned, OR
        some enrolled learners still have unencoded/draft grades (`has_incomplete`).
    Once the Registrar/Admin closes the term (`period_open` is False) or all
    enrolled learners are submitted/validated, encoding is locked.
    """
    if not period_open:
        return False
    if submission is None or submission.status == 'returned':
        return True
    return bool(has_incomplete)


def _locked_period_pks(assignment):
    """Return the pks of grading periods that are fully finalized for the given
    teacher assignment.

    A period counts as locked only when it has at least one grade, *every*
    existing grade for that (subject, section, school_year, period) is in an
    immutable state ('validated'/'locked'), AND every currently enrolled
    learner in the section has a finalized grade (so teachers still have time
    to encode missing students while the term remains open).
    """
    enrolled_ids = _enrolled_student_ids(assignment)
    rows = (
        Grade.objects.filter(
            subject=assignment.subject,
            section=assignment.section,
            school_year=assignment.school_year,
        )
        .values('grading_period_id')
        .annotate(
            total=Count('id'),
            finalized=Count('id', filter=Q(status__in=IMMUTABLE_GRADE_STATUSES)),
            finalized_students=Count(
                'student_id',
                filter=Q(student_id__in=enrolled_ids, status__in=IMMUTABLE_GRADE_STATUSES),
                distinct=True,
            ),
        )
    )
    required_grades = len(enrolled_ids)
    if is_mapeh_subject(assignment.subject.name):
        components = [component for component, _, _ in MAPEH_COMPONENTS]
        rows = rows.filter(component__in=components).annotate(
            finalized_components=Count(
                'id', filter=Q(student_id__in=enrolled_ids, status__in=IMMUTABLE_GRADE_STATUSES),
            ),
        )
        required_grades *= len(components)
    locked = set()
    for row in rows:
        if not (row['total'] and row['total'] == row['finalized']):
            continue
        if row.get('finalized_components', row['finalized_students']) < required_grades:
            continue
        locked.add(row['grading_period_id'])
    return locked


def _period_access(assignment, all_periods):
    """Strict T1 -> T2 -> T3 sequential gate for a single assignment.

    Returns ``(access, locked_pks)`` where ``access`` maps every grading period
    pk to one of:
      * ``'locked'``  – contains finalized (validated/locked) grades -> read-only history
      * ``'current'`` – the active term the teacher may enter (all prior
        terms finalized, this one not yet finalized)
      * ``'blocked'`` – a later term whose prior terms are not finalized yet
    """
    locked = _locked_period_pks(assignment)
    access = {}
    awaiting_current = True
    for period in all_periods:  # expected to be ordered by `order`
        if period.pk in locked:
            access[period.pk] = 'locked'
        elif awaiting_current:
            access[period.pk] = 'current'
            awaiting_current = False
        else:
            access[period.pk] = 'blocked'
    return access, locked


def _sequence_context(assignment, all_periods, current_period):
    """Build the sequential-lock context shared by the grade entry views.

    Annotates each period object with ``access_state`` so templates can render
    tabs/rows without dict lookups, and derives flags for the current period.
    """
    access, locked = _period_access(assignment, all_periods)
    for period in all_periods:
        period.access_state = access.get(period.pk, 'blocked')

    current_state = access.get(current_period.pk, 'blocked')
    next_actionable = next(
        (p for p in all_periods if access.get(p.pk) == 'current'), None
    )

    return {
        'all_periods': all_periods,
        'period_access': access,
        'locked_periods': locked,
        'current_state': current_state,
        'current_period_locked': current_state == 'locked',
        'current_period_editable': current_state == 'current',
        'current_period_blocked': current_state == 'blocked',
        'prior_periods_locked': [
            p for p in all_periods
            if p.access_state == 'locked' and p.order < current_period.order
        ],
        'next_actionable_period': next_actionable,
    }


def _sequential_save_block(assignment, grading_period):
    """Return a user-facing error string when `grading_period` may not be edited
    for this assignment under the strict T1 -> T2 -> T3 sequence, else None.

    Uses ``_locked_period_pks`` (via ``_period_access``) to detect finalized
    terms and enforce that a term is only editable once every prior
    term has been validated by the Registrar.
    """
    all_periods = list(GradingPeriod.objects.filter(
        school_year=assignment.school_year
    ).order_by('order'))
    access, _ = _period_access(assignment, all_periods)
    state = access.get(grading_period.pk, 'blocked')

    if state == 'locked':
        return (
            f'{grading_period.name} has been validated and locked. Finalized grades are '
            'read-only and cannot be modified — contact the Registrar to return it for correction.'
        )
    if state == 'blocked':
        actionable = next((p for p in all_periods if access.get(p.pk) == 'current'), None)
        if actionable:
            return (
                f'You cannot edit {grading_period.name} yet. Complete and submit '
                f'{actionable.name} for validation first — terms follow the '
                'T1 → T2 → T3 sequence.'
            )
        return (
            f'{grading_period.name} is not the active term. Terms must be '
            'completed in order (T1 → T2 → T3).'
        )
    return None


# Display metadata for the MAPEH component tabs; the ordering mirrors
# MAPEH_COMPONENTS so the encode page always shows MA -> PEH left-to-right.
MAPEH_TAB_META = {
    'ma': ('Music & Arts', 'MA'),
    'peh': ('Physical Education & Health', 'PEH'),
}


def _mapeh_component_tabs(assignment, grading_period, current_component, *, select=False):
    """Inline tabs that swap between MA and PEH for the same MAPEH class/term.

    MAPEH is one Subject/TeacherAssignment but is encoded as two components per
    learner per term (Music & Arts, Physical Education & Health) distinguished
    by ``Grade.component``. The tabs switch the ``?component=`` query param on
    the same encode URL so the teacher flips between the two Grade sets without
    leaving the MAPEH screen. Returns ``None`` for non-MAPEH subjects.
    """
    if not is_mapeh_subject(assignment.subject.name):
        return None
    if select:
        base = f"{reverse('grades:grade_encode_select')}?assignment={assignment.pk}&"
    else:
        base = f"{reverse('grades:grade_encode', args=[assignment.pk])}?"
    tabs = []
    for component, _label, _aliases in MAPEH_COMPONENTS:
        display, code = MAPEH_TAB_META[component]
        tabs.append({
            'component': component,
            'display': display,
            'code': code,
            'is_current': component == current_component,
            'url': f"{base}period={grading_period.pk}&component={component}",
        })
    return tabs


def _resolve_mapeh_component(assignment, raw):
    """Normalize the ``?component=`` value for a MAPEH assignment.

    Non-MAPEH subjects always return ``''`` (single combined row). MAPEH
    subjects default to ``'ma'`` when the param is missing or invalid so the
    encode page always shows one of the two components rather than an empty
    combined view.
    """
    if not is_mapeh_subject(assignment.subject.name):
        return ''
    value = (raw or '').strip().lower()
    return value if value in MAPEH_TAB_META else 'ma'


@never_cache
@teacher_or_admin_required
def grade_encode(request, assignment_pk):
    assignment = get_object_or_404(TeacherAssignment, pk=assignment_pk)
    
    period_pk = request.GET.get('period') or request.POST.get('period')
    if period_pk:
        grading_period = get_object_or_404(GradingPeriod, pk=period_pk)
    else:
        grading_period = GradingPeriod.objects.filter(is_current=True).first()
    
    if not grading_period:
        messages.error(request, 'No grading period selected.')
        return redirect('grades:grade_list')
    
    if not grading_period.is_submissions_open:
        messages.error(request, 'Grade submissions are not open for this grading period.')
        return redirect('grades:grade_list')
    
    students = _enrolled_students_for_assignment(assignment)

    # MAPEH is one Subject but two Grade rows per learner/term (component='ma'
    # / 'peh'); the toggle switches the ?component= param and we scope every
    # Grade lookup to the active component. Non-MAPEH subjects use component=''
    # so the extra filter is a no-op there.
    mapeh_component_value = _resolve_mapeh_component(assignment, request.GET.get('component'))

    grade_filter = {
        'subject': assignment.subject,
        'section': assignment.section,
        'school_year': assignment.school_year,
        'grading_period': grading_period,
    }
    if mapeh_component_value:
        grade_filter['component'] = mapeh_component_value

    existing_grades = {}
    for grade in Grade.objects.filter(**grade_filter).select_related('student'):
        existing_grades[grade.student_id] = grade
    
    grade_data = []
    for student in students:
        grade = existing_grades.get(student.id)
        grade_data.append({
            'student': student,
            'grade': grade
        })
    
    all_periods = list(GradingPeriod.objects.filter(
        school_year=assignment.school_year
    ).order_by('order'))

    context = {
        'assignment': assignment,
        'current_period': grading_period,
        'grade_data': grade_data,
        'students': students,
        'weights': _weights_from_grades(item['grade'] for item in grade_data),
        'maxes': _maxes_from_grades(item['grade'] for item in grade_data),
    }
    context.update(_sequence_context(assignment, all_periods, grading_period))

    context['submission'] = GradeSubmission.objects.filter(
        teacher=assignment.teacher,
        subject=assignment.subject,
        section=assignment.section,
        school_year=assignment.school_year,
        grading_period=grading_period
    ).first()
    incomplete_count, total_enrolled = _incomplete_student_count(
        assignment, grading_period, mapeh_component_value
    )
    context['incomplete_count'] = incomplete_count
    context['total_enrolled'] = total_enrolled
    context['has_incomplete_grades'] = incomplete_count > 0
    context['can_submit'] = _can_submit(
        context['submission'],
        has_incomplete=incomplete_count > 0,
        period_open=grading_period.is_submissions_open,
    )

    context['mapeh_component'] = mapeh_component_value
    context['mapeh_tabs'] = _mapeh_component_tabs(assignment, grading_period, mapeh_component_value)

    return render(request, 'grades/grade_encode.html', context)


@teacher_or_admin_required
@transaction.atomic
def grade_save(request, assignment_pk):
    if request.method != 'POST':
        return HttpResponse(status=405)
    
    assignments = TeacherAssignment.objects.select_for_update()
    if request.user.is_teacher:
        assignments = assignments.filter(teacher=request.user)
    assignment = get_object_or_404(assignments, pk=assignment_pk)
    
    period_pk = request.POST.get('period')
    if period_pk:
        grading_period = get_object_or_404(GradingPeriod, pk=period_pk)
    else:
        grading_period = GradingPeriod.objects.filter(is_current=True).first()

    if not grading_period:
        messages.error(request, 'No grading period selected.')
        return redirect('grades:grade_list')
    
    if not grading_period.is_submissions_open:
        messages.error(request, 'Grade submissions are not open for this grading period.')
        return redirect('grades:grade_list')

    mapeh_component_value = _resolve_mapeh_component(assignment, request.POST.get('component'))
    encode_url = (
        f'{reverse("grades:grade_encode_select")}?assignment={assignment.pk}&period={grading_period.pk}'
        + (f'&component={mapeh_component_value}' if mapeh_component_value else '')
    )

    block_msg = _sequential_save_block(assignment, grading_period)
    if block_msg:
        messages.error(request, block_msg)
        return redirect(encode_url)

    incomplete_count, _total_enrolled = _incomplete_student_count(
        assignment, grading_period, mapeh_component_value
    )
    existing_submission = GradeSubmission.objects.select_for_update().filter(
        teacher=assignment.teacher,
        subject=assignment.subject,
        section=assignment.section,
        school_year=assignment.school_year,
        grading_period=grading_period,
    ).first()
    if not _can_submit(existing_submission, has_incomplete=incomplete_count > 0):
        messages.warning(request, f'Grades for {grading_period.name} are already submitted.')
        return redirect(encode_url)

    action = request.POST.get('action', 'draft')

    weights, weight_error = _parse_weights(request.POST)
    if weight_error:
        messages.error(request, weight_error)
        return redirect(encode_url)

    existing_maxes_filter = {
        'subject': assignment.subject,
        'section': assignment.section,
        'school_year': assignment.school_year,
        'grading_period': grading_period,
    }
    if mapeh_component_value:
        existing_maxes_filter['component'] = mapeh_component_value
    existing_maxes = _maxes_from_grades(Grade.objects.filter(**existing_maxes_filter))
    maxes, max_error = _parse_maxes(request.POST, fallback=existing_maxes, is_esp=assignment.subject.is_esp)
    if max_error:
        messages.error(request, max_error)
        return redirect(encode_url)

    students = _enrolled_students_for_assignment(assignment)

    student_ids_with_data = []
    locked_skipped = 0
    is_esp = assignment.subject.is_esp

    for student in students:
        prefix = f'student_{student.id}'
        ww_items = [request.POST.get(f'{prefix}_written_{i}', '') for i in (1, 2, 3, 4, 5)]
        pt_items = [request.POST.get(f'{prefix}_performance_{i}', '') for i in (1, 2, 3)]
        as_items = [request.POST.get(f'{prefix}_assessment_{i}', '') for i in (1, 2, 3)]
        wa_items = [request.POST.get(f'{prefix}_written_affective_{i}', '') for i in (1, 2, 3, 4, 5)] if is_esp else [''] * 5
        pa_items = [request.POST.get(f'{prefix}_performance_affective_{i}', '') for i in (1, 2, 3)] if is_esp else [''] * 3
        pb_items = [request.POST.get(f'{prefix}_performance_behavioral_{i}', '') for i in (1, 2, 3)] if is_esp else [''] * 3

        existing_grade_filter = {
            'student': student,
            'subject': assignment.subject,
            'grading_period': grading_period,
            'school_year': assignment.school_year,
        }
        if mapeh_component_value:
            existing_grade_filter['component'] = mapeh_component_value
        existing_grade = Grade.objects.filter(**existing_grade_filter).first()

        if not existing_grade and not any(v.strip() for v in ww_items + pt_items + as_items + wa_items + pa_items + pb_items):
            continue

        # Backend enforcement of sequential locking: validated/locked grades are
        # immutable to teachers even while the current period's submissions remain
        # open. They can only be changed after the Registrar returns them.
        if existing_grade and existing_grade.status in IMMUTABLE_GRADE_STATUSES:
            locked_skipped += 1
            continue

        try:
            ww_vals = [float(v) if v.strip() else None for v in ww_items]
            pt_vals = [float(v) if v.strip() else None for v in pt_items]
            as_vals = [float(v) if v.strip() else None for v in as_items]
            wa_vals = [float(v) if v.strip() else None for v in wa_items]
            pa_vals = [float(v) if v.strip() else None for v in pa_items]
            pb_vals = [float(v) if v.strip() else None for v in pb_items]
        except (ValueError, TypeError):
            messages.error(request, f'Invalid grade values for {student.full_name}.')
            continue

        # Class-wide maxima (configured once) apply to every learner.
        written_highest = maxes['ww']
        performance_highest = maxes['pt']
        assessment_highest = maxes['qa']
        written_affective_highest = maxes['wa']
        performance_affective_highest = maxes['pa']
        performance_behavioral_highest = maxes['pb']

        written = sum(v or 0 for v in ww_vals)
        performance = sum(v or 0 for v in pt_vals)
        assessment = sum(v or 0 for v in as_vals)
        written_affective = sum(v or 0 for v in wa_vals)
        performance_affective = sum(v or 0 for v in pa_vals)
        performance_behavioral = sum(v or 0 for v in pb_vals)

        if any(v is not None and v < 0 for v in ww_vals + pt_vals + as_vals + wa_vals + pa_vals + pb_vals):
            messages.error(request, f'Item scores for {student.full_name} cannot be negative.')
            continue

        if not (written <= written_highest and performance <= performance_highest and assessment <= assessment_highest):
            messages.error(request, f'Total scores for {student.full_name} cannot exceed their highest possible score.')
            continue

        # Optional domains are only bounded when a maximum is configured (0 means
        # the domain is unused or scored in raw percentage mode).
        if any(h > 0 and t > h for t, h in (
                (written_affective, written_affective_highest),
                (performance_affective, performance_affective_highest),
                (performance_behavioral, performance_behavioral_highest))):
            messages.error(request, f'Domain total scores for {student.full_name} cannot exceed their highest possible score.')
            continue

        student_ids_with_data.append(student.id)

        initial_grade = weighted_initial_grade(
            (('cognitive', written, written_highest, WW_DOMAIN_SHARES['cognitive']),
             ('affective', written_affective, written_affective_highest, WW_DOMAIN_SHARES['affective'])),
            (('cognitive', performance, performance_highest, PT_DOMAIN_SHARES['cognitive']),
             ('affective', performance_affective, performance_affective_highest, PT_DOMAIN_SHARES['affective']),
             ('behavioral', performance_behavioral, performance_behavioral_highest, PT_DOMAIN_SHARES['behavioral'])),
            assessment, assessment_highest,
            weights['ww'], weights['pt'], weights['as'],
        )
        # The weighted total is the initial grade; the official term grade is that
        # value run through the transmutation table. Remarks follow the term grade.
        term_grade = transmute_grade(initial_grade)
        missing = any((
            scores_missing(ww_vals, maxes['ww_items'], written, written_highest),
            scores_missing(pt_vals, maxes['pt_items'], performance, performance_highest),
            scores_missing(as_vals, maxes['as_items'], assessment, assessment_highest),
            is_esp and scores_missing(wa_vals, maxes['wa_items'], written_affective, written_affective_highest),
            is_esp and scores_missing(pa_vals, maxes['pa_items'], performance_affective, performance_affective_highest),
            is_esp and scores_missing(pb_vals, maxes['pb_items'], performance_behavioral, performance_behavioral_highest),
        ))
        remarks = grade_remarks(term_grade, missing)
        
        status = 'submitted' if action == 'submit' else 'draft'

        grade_kwargs = {
            'student': student,
            'subject': assignment.subject,
            'grading_period': grading_period,
            'school_year': assignment.school_year,
        }
        if mapeh_component_value:
            grade_kwargs['component'] = mapeh_component_value
        grade, created = Grade.objects.update_or_create(
            **grade_kwargs,
            defaults={
                'section': assignment.section,
                'written_work_1': ww_vals[0], 'written_work_2': ww_vals[1], 'written_work_3': ww_vals[2],
                'written_work_4': ww_vals[3], 'written_work_5': ww_vals[4],
                'written_work_1_highest': maxes['ww_items'][0], 'written_work_2_highest': maxes['ww_items'][1],
                'written_work_3_highest': maxes['ww_items'][2], 'written_work_4_highest': maxes['ww_items'][3],
                'written_work_5_highest': maxes['ww_items'][4],
                'written_work': written,
                'written_work_highest': written_highest,
                'performance_task_1': pt_vals[0], 'performance_task_2': pt_vals[1], 'performance_task_3': pt_vals[2],
                'performance_task_1_highest': maxes['pt_items'][0], 'performance_task_2_highest': maxes['pt_items'][1],
                'performance_task_3_highest': maxes['pt_items'][2],
                'performance_task': performance,
                'performance_task_highest': performance_highest,
                'assessment_1': as_vals[0], 'assessment_2': as_vals[1], 'assessment_3': as_vals[2],
                'assessment_1_highest': maxes['as_items'][0], 'assessment_2_highest': maxes['as_items'][1],
                'assessment_3_highest': maxes['as_items'][2],
                'assessment': assessment,
                'assessment_highest': assessment_highest,
                'written_work_affective_1': wa_vals[0], 'written_work_affective_2': wa_vals[1],
                'written_work_affective_3': wa_vals[2], 'written_work_affective_4': wa_vals[3],
                'written_work_affective_5': wa_vals[4],
                'written_work_affective_1_highest': maxes['wa_items'][0], 'written_work_affective_2_highest': maxes['wa_items'][1],
                'written_work_affective_3_highest': maxes['wa_items'][2], 'written_work_affective_4_highest': maxes['wa_items'][3],
                'written_work_affective_5_highest': maxes['wa_items'][4],
                'written_work_affective': written_affective,
                'written_work_affective_highest': written_affective_highest,
                'performance_task_affective_1': pa_vals[0], 'performance_task_affective_2': pa_vals[1],
                'performance_task_affective_3': pa_vals[2],
                'performance_task_affective_1_highest': maxes['pa_items'][0], 'performance_task_affective_2_highest': maxes['pa_items'][1],
                'performance_task_affective_3_highest': maxes['pa_items'][2],
                'performance_task_affective': performance_affective,
                'performance_task_affective_highest': performance_affective_highest,
                'performance_task_behavioral_1': pb_vals[0], 'performance_task_behavioral_2': pb_vals[1],
                'performance_task_behavioral_3': pb_vals[2],
                'performance_task_behavioral_1_highest': maxes['pb_items'][0], 'performance_task_behavioral_2_highest': maxes['pb_items'][1],
                'performance_task_behavioral_3_highest': maxes['pb_items'][2],
                'performance_task_behavioral': performance_behavioral,
                'performance_task_behavioral_highest': performance_behavioral_highest,
                'written_work_weight': weights['ww'],
                'performance_task_weight': weights['pt'],
                'assessment_weight': weights['as'],
                'initial_grade': initial_grade,
                'quarter_grade': term_grade,
                'final_grade': term_grade,
                'remarks': remarks,
                'status': status,
                'encoded_by': existing_grade.encoded_by if existing_grade else request.user,
                'updated_by': request.user,
            }
        )
        
        action_desc = 'grade_encode' if created else 'grade_update'
        AuditLog.objects.create(
            user=request.user,
            action=action_desc,
            model_name='Grade',
            object_id=str(grade.id),
            description=f'{"Encoded" if created else "Updated"} grade for {student.full_name} in {assignment.subject}'
        )
    
    if locked_skipped:
        messages.warning(
            request,
            f'{locked_skipped} validated grade(s) are locked and could not be modified. '
            'Contact the Registrar to return them for correction.'
        )
    
    if action == 'submit':
        if mapeh_component_value and not student_ids_with_data:
            messages.warning(request, 'Enter grades for this component before submitting.')
            return redirect(encode_url)
        submission, created = GradeSubmission.objects.get_or_create(
            teacher=assignment.teacher,
            subject=assignment.subject,
            section=assignment.section,
            school_year=assignment.school_year,
            grading_period=grading_period,
            defaults={'status': 'pending'}
        )
        if not created:
            # Resubmission after the Registrar returned the grades: reset the
            # status so it immediately reflects as under review for the Registrar.
            submission.status = 'pending'
            submission.reviewed_at = None
            submission.submitted_at = timezone.now()
            submission.save(update_fields=['status', 'reviewed_at', 'submitted_at'])
        Grade.objects.filter(
            student__id__in=student_ids_with_data,
            subject=assignment.subject,
            section=assignment.section,
            school_year=assignment.school_year,
            grading_period=grading_period,
            **({'component': mapeh_component_value} if mapeh_component_value else {}),
            status='draft'
        ).update(status='submitted')
        
        AuditLog.objects.create(
            user=request.user,
            action='grade_submit',
            model_name='GradeSubmission',
            object_id=str(submission.id),
            description=f'Submitted grades for {assignment.subject} - {assignment.section} ({grading_period.name})'
        )
        messages.success(request, f'Grades submitted for {grading_period.name}. Status: Under Review — awaiting Registrar validation.')
    else:
        messages.success(request, 'Grades saved as draft.')
    
    return redirect(encode_url)


@role_required('admin', 'registrar', 'teacher')
def submission_list(request):
    current_sy = SchoolYear.objects.filter(is_current=True).first()
    
    period_filter = request.GET.get('period', '')
    selected_period = None
    if period_filter:
        selected_period = GradingPeriod.objects.filter(pk=period_filter).first()
    
    if request.user.is_teacher:
        submissions = GradeSubmission.objects.filter(
            teacher=request.user, school_year=current_sy
        ).select_related('subject', 'section', 'grading_period')
    elif request.user.is_registrar or request.user.is_admin:
        submissions = GradeSubmission.objects.filter(
            school_year=current_sy
        ).select_related('teacher', 'subject', 'section', 'grading_period')
    else:
        submissions = GradeSubmission.objects.none()
    
    if selected_period:
        submissions = submissions.filter(grading_period=selected_period)
    
    # Search across teacher, subject and section (composes with the period filter).
    query = request.GET.get('q', '')
    if query:
        submissions = submissions.filter(
            Q(teacher__first_name__icontains=query)
            | Q(teacher__last_name__icontains=query)
            | Q(subject__name__icontains=query)
            | Q(subject__code__icontains=query)
            | Q(section__name__icontains=query)
        )
    
    # Status summary is computed BEFORE the status filter so the triage cards
    # always reflect the full workload for the current period/search selection.
    summary_counts = {'pending': 0, 'approved': 0, 'returned': 0}
    for row in submissions.values('status').annotate(c=Count('id')):
        if row['status'] in summary_counts:
            summary_counts[row['status']] = row['c']
    summary_total = sum(summary_counts.values())
    
    # Quarter-completion detection for the Registrar's "advance calendar" prompt.
    # Evaluated for the selected quarter (or the current one) independent of the
    # status/search filters: it is complete when every submission is approved
    # (nothing pending or returned remains) and at least one submission exists.
    period_completion = None
    if not request.user.is_teacher and current_sy:
        eval_period = selected_period or GradingPeriod.objects.filter(
            school_year=current_sy, is_current=True
        ).first()
        if eval_period:
            period_subs = GradeSubmission.objects.filter(
                school_year=current_sy, grading_period=eval_period
            )
            total = period_subs.count()
            unresolved = period_subs.filter(status__in=['pending', 'returned']).count()
            if total > 0 and unresolved == 0:
                next_period = GradingPeriod.objects.filter(
                    school_year=current_sy, order__gt=eval_period.order
                ).order_by('order').first()
                period_completion = {
                    'period': eval_period,
                    'total': total,
                    'next_period': next_period,
                }
    
    status_filter = request.GET.get('status', '')
    if status_filter:
        submissions = submissions.filter(status=status_filter)
    
    # Per-submission context (student count, class average, at-risk count) via a
    # single correlated Subquery — avoids N+1 lookups in the template.
    grade_stats = (
        Grade.objects.filter(
            subject=OuterRef('subject'),
            section=OuterRef('section'),
            school_year=OuterRef('school_year'),
            grading_period=OuterRef('grading_period'),
        )
        .values('subject')
        .annotate(
            n=Count('student_id', distinct=True),
            avg=Avg('quarter_grade'),
            at_risk=Count('student_id', filter=Q(quarter_grade__lt=75), distinct=True),
        )
    )
    submissions = submissions.annotate(
        student_count=Subquery(grade_stats.values('n'), output_field=IntegerField()),
        class_avg=Subquery(grade_stats.values('avg'), output_field=DecimalField(max_digits=5, decimal_places=2)),
        at_risk_count=Subquery(grade_stats.values('at_risk'), output_field=IntegerField()),
        # Triage ordering: pending first, then returned, then approved; oldest
        # submissions surface before newer ones within each status bucket.
        status_priority=Case(
            When(status='pending', then=Value(0)),
            When(status='returned', then=Value(1)),
            default=Value(2),
            output_field=IntegerField(),
        ),
    ).order_by('status_priority', 'submitted_at', 'pk')
    
    all_periods = GradingPeriod.objects.filter(school_year=current_sy).order_by('order') if current_sy else GradingPeriod.objects.none()

    paginator = Paginator(submissions, SUBMISSIONS_PER_PAGE)
    page = request.GET.get('page', 1)
    submissions_page = paginator.get_page(page)
    pending_on_page = sum(sub.status == 'pending' for sub in submissions_page)

    context = {
        'submissions': submissions_page,
        'pending_on_page': pending_on_page,
        'can_bulk_approve': bool(pending_on_page and (request.user.is_registrar or request.user.is_admin)),
        'status_filter': status_filter,
        'status_choices': GradeSubmission.STATUS_CHOICES,
        'all_periods': all_periods,
        'selected_period': selected_period,
        'period_filter': period_filter,
        'query': query,
        'summary_counts': summary_counts,
        'summary_total': summary_total,
        'period_completion': period_completion,
    }

    if request.headers.get('HX-Request'):
        return render(request, 'grades/partials/submission_table.html', context)

    return render(request, 'grades/submission_list.html', context)


def _approve_submission(submission, reviewer, remarks=''):
    submission.status = 'approved'
    submission.reviewed_at = timezone.now()
    submission.remarks = remarks
    submission.save(update_fields=['status', 'reviewed_at', 'remarks'])

    grades_to_validate = Grade.objects.filter(
        subject=submission.subject,
        section=submission.section,
        school_year=submission.school_year,
        grading_period=submission.grading_period,
        status__in=['draft', 'submitted', 'returned']
    )
    if is_mapeh_subject(submission.subject.name):
        grades_to_validate = grades_to_validate.filter(
            component__in=MAPEH_TAB_META, status='submitted',
        )
    grades_to_validate.update(status='validated')

    GradeValidation.objects.filter(submission=submission).delete()
    GradeValidation.objects.create(
        submission=submission,
        validated_by=reviewer,
        status='approved',
        remarks=remarks
    )

    AuditLog.objects.create(
        user=reviewer,
        action='grade_validate',
        model_name='GradeSubmission',
        object_id=str(submission.id),
        description=f'Validated grades for {submission.subject} - {submission.section}'
    )


@registrar_or_admin_required
@require_POST
@transaction.atomic
def submission_bulk_approve(request):
    filters = {
        key: request.POST[key] for key in ('period', 'status', 'q', 'page')
        if request.POST.get(key)
    }
    if not filters.get('period', '').isascii() or not filters.get('period', '').isdecimal():
        filters.pop('period', None)
    list_url = reverse('grades:submission_list')
    if filters:
        list_url += f'?{urlencode(filters)}'

    selected = request.POST.getlist('submission_ids')
    if not selected:
        messages.warning(request, 'Select submissions to approve.')
        return redirect(list_url)

    if len(selected) > SUBMISSIONS_PER_PAGE:
        messages.error(request, 'Select submissions from one page at a time.')
        return redirect(list_url)

    try:
        submission_ids = {int(value) for value in selected}
        if any(pk <= 0 or pk > 2**63 - 1 for pk in submission_ids):
            raise ValueError
    except ValueError:
        messages.error(request, 'The submission selection was invalid.')
        return redirect(list_url)

    submissions = GradeSubmission.objects.select_for_update().filter(
        pk__in=submission_ids, status='pending',
        school_year__in=SchoolYear.objects.filter(is_current=True),
    ).order_by('pk')
    approved = 0
    for submission in submissions:
        _approve_submission(submission, request.user)
        approved += 1

    if approved:
        messages.success(request, f'Approved {approved} submission{"s" if approved != 1 else ""}.')
    skipped = len(submission_ids) - approved
    if skipped:
        messages.warning(request, f'Skipped {skipped} selection{"s" if skipped != 1 else ""} unavailable for approval.')
    return redirect(list_url)


@registrar_or_admin_required
@transaction.atomic
def submission_validate(request, pk):
    submissions = GradeSubmission.objects.all()
    if request.method == 'POST':
        submissions = submissions.select_for_update()
    submission = get_object_or_404(submissions, pk=pk)

    if submission.status != 'pending':
        messages.error(request, 'This submission is not pending review.')
        return redirect('grades:submission_list')
    
    if request.method == 'POST':
        action = request.POST.get('action')
        remarks = request.POST.get('remarks', '')
        
        if action == 'validate':
            _approve_submission(submission, request.user, remarks)
            messages.success(request, 'Grades validated successfully.')
        
        elif action == 'return':
            submission.status = 'returned'
            submission.reviewed_at = timezone.now()
            submission.remarks = remarks
            submission.save()
            
            # Returning reopens the class scope: every not-yet-finalized grade
            # (draft/submitted) becomes returned so the teacher can edit and resubmit.
            Grade.objects.filter(
                subject=submission.subject,
                section=submission.section,
                school_year=submission.school_year,
                grading_period=submission.grading_period,
                status__in=['draft', 'submitted']
            ).update(status='returned')
            
            GradeValidation.objects.filter(submission=submission).delete()
            GradeValidation.objects.create(
                submission=submission,
                validated_by=request.user,
                status='returned',
                remarks=remarks
            )
            
            AuditLog.objects.create(
                user=request.user,
                action='grade_return',
                model_name='GradeSubmission',
                object_id=str(submission.id),
                description=f'Returned grades for {submission.subject} - {submission.section}: {remarks}'
            )
            messages.success(request, 'Grades returned for correction.')
        
        return redirect('grades:submission_list')
    
    grades_qs = Grade.objects.filter(
        subject=submission.subject,
        section=submission.section,
        school_year=submission.school_year,
        grading_period=submission.grading_period
    ).select_related('student').order_by('student__last_name', 'student__first_name', 'component', 'pk')

    grades_list = list(grades_qs)
    has_mapeh_components = is_mapeh_subject(submission.subject.name) and any(g.component for g in grades_list)

    # Group by student so each learner always appears in a single row (never duplicated).
    grouped = {}
    for g in grades_list:
        entry = grouped.setdefault(g.student_id, {
            'student': g.student,
            'grade': None,
            'ma': None,
            'peh': None,
        })
        if g.component == 'ma':
            entry['ma'] = g
        elif g.component == 'peh':
            entry['peh'] = g
        else:
            entry['grade'] = g

    student_rows = []
    for entry in grouped.values():
        if has_mapeh_components:
            ma_g = entry['ma']
            peh_g = entry['peh']
            comp_grades = [g.quarter_grade for g in (ma_g, peh_g) if g is not None and g.quarter_grade is not None]
            if ma_g is not None and peh_g is not None:
                merged = merge_mapeh_grades([ma_g.quarter_grade, peh_g.quarter_grade])
                remarks = 'Passed' if merged >= 75 else 'Failed'
            elif comp_grades:
                merged = None
                remarks = 'Incomplete'
            else:
                merged = None
                remarks = 'Incomplete'
            entry['merged_grade'] = merged
            entry['remarks'] = remarks
        else:
            # Prefer non-component row; fall back to first available grade for this student
            entry['grade'] = entry['grade'] or entry['ma'] or entry['peh']
        student_rows.append(entry)

    return render(request, 'grades/submission_validate.html', {
        'submission': submission,
        'grades': grades_list,
        'student_rows': student_rows,
        'has_mapeh_components': has_mapeh_components,
    })


@registrar_or_admin_required
def submission_delete(request, pk):
    """Delete a grade submission (and its validation record). Grade rows themselves
    are not linked to the submission and remain untouched."""
    if request.method != 'POST':
        return HttpResponse(status=405)

    submission = get_object_or_404(GradeSubmission, pk=pk)
    description = (f'{submission.teacher.get_full_name()} - {submission.subject} '
                   f'- {submission.section} - {submission.grading_period}')
    submission.delete()  # cascades to the related GradeValidation

    AuditLog.objects.create(
        user=request.user,
        action='delete',
        model_name='GradeSubmission',
        object_id=str(pk),
        description=f'Deleted grade submission: {description}',
    )
    messages.success(request, 'Submission deleted.')
    return redirect(request.POST.get('next') or 'grades:submission_list')


@registrar_or_admin_required
def grade_export(request):
    import csv
    from django.http import HttpResponse
    
    response = HttpResponse(content_type='text/csv')
    response['Content-Disposition'] = 'attachment; filename="grades_export.csv"'
    
    writer = csv.writer(response)
    writer.writerow(['Student', 'LRN', 'Subject', 'Section', 'Grade Level', 'School Year', 'Grading Period', 'WW 1', 'WW 2', 'WW 3', 'WW Total', 'WW Highest', 'PT 1', 'PT 2', 'PT 3', 'PT Total', 'PT Highest', 'QA 1', 'QA 2', 'QA 3', 'QA Total', 'QA Highest', 'Initial Grade', 'Term Grade', 'Final Grade', 'Remarks', 'Status'])
    
    grades = Grade.objects.select_related(
        'student', 'subject', 'section', 'section__grade_level', 'school_year', 'grading_period'
    ).all()
    
    for grade in grades:
        writer.writerow([
            grade.student.full_name,
            grade.student.lrn,
            grade.subject.name,
            grade.section.name,
            grade.section.grade_level,
            grade.school_year.name,
            grade.grading_period.name,
            grade.written_work_1, grade.written_work_2, grade.written_work_3,
            grade.written_work,
            grade.written_work_highest,
            grade.performance_task_1, grade.performance_task_2, grade.performance_task_3,
            grade.performance_task,
            grade.performance_task_highest,
            grade.assessment_1, grade.assessment_2, grade.assessment_3,
            grade.assessment,
            grade.assessment_highest,
            grade.initial_grade,
            grade.quarter_grade,
            grade.final_grade,
            grade.remarks,
            grade.status,
        ])
    
    return response


@admin_required
def transmutation_table(request):
    """Admin-only management page for the initial -> term grade transmutation table."""
    if not TransmutationBand.objects.exists():
        TransmutationBand.reset_to_defaults()
    bands = list(TransmutationBand.objects.order_by('-min_initial', '-transmuted_grade'))
    descriptor_rows = []
    previous_low = None
    for index, (low, name, summary) in enumerate(DESCRIPTOR_BANDS):
        if index == 0:
            label = f'{low} – 100'
        elif index == len(DESCRIPTOR_BANDS) - 1:
            label = f'Below {previous_low}'
        else:
            label = f'{low} – {previous_low - 1}'
        descriptor_rows.append({'range': label, 'name': name, 'summary': summary})
        previous_low = low

    return render(request, 'grades/transmutation_table.html', {
        'bands': bands,
        'descriptors': DESCRIPTOR_BANDS,
        'descriptor_rows': descriptor_rows,
    })


@admin_required
def transmutation_band_create(request):
    if request.method == 'POST':
        form = TransmutationBandForm(request.POST)
        if form.is_valid():
            band = form.save()
            AuditLog.objects.create(
                user=request.user,
                action='create',
                model_name='TransmutationBand',
                object_id=str(band.pk),
                description=f'Added transmutation band {band}',
            )
            messages.success(request, f'Transmutation band for term grade {band.transmuted_grade} added.')
            if request.headers.get('HX-Request'):
                return HttpResponse(
                    '<script>closeModal(); window.location.reload();</script>',
                    headers={'HX-Trigger': 'closeModal'},
                )
            return redirect('grades:transmutation_table')
    else:
        form = TransmutationBandForm()
    return render(request, 'grades/partials/transmutation_band_form.html', {
        'form': form,
        'title': 'Add Transmutation Band',
    })


@admin_required
def transmutation_band_edit(request, pk):
    band = get_object_or_404(TransmutationBand, pk=pk)
    if request.method == 'POST':
        form = TransmutationBandForm(request.POST, instance=band)
        if form.is_valid():
            band = form.save()
            AuditLog.objects.create(
                user=request.user,
                action='update',
                model_name='TransmutationBand',
                object_id=str(band.pk),
                description=f'Updated transmutation band {band}',
            )
            messages.success(request, f'Transmutation band for term grade {band.transmuted_grade} updated.')
            if request.headers.get('HX-Request'):
                return HttpResponse(
                    '<script>closeModal(); window.location.reload();</script>',
                    headers={'HX-Trigger': 'closeModal'},
                )
            return redirect('grades:transmutation_table')
    else:
        form = TransmutationBandForm(instance=band)
    return render(request, 'grades/partials/transmutation_band_form.html', {
        'form': form,
        'band': band,
        'title': f'Edit Term Grade {band.transmuted_grade}',
    })


@admin_required
@require_POST
def transmutation_band_delete(request, pk):
    band = get_object_or_404(TransmutationBand, pk=pk)
    label = str(band)
    band.delete()
    AuditLog.objects.create(
        user=request.user,
        action='delete',
        model_name='TransmutationBand',
        object_id=str(pk),
        description=f'Deleted transmutation band {label}',
    )
    messages.success(request, f'Removed transmutation band ({label}).')
    return redirect('grades:transmutation_table')


@admin_required
@require_POST
def transmutation_reset(request):
    with transaction.atomic():
        TransmutationBand.reset_to_defaults()
        AuditLog.objects.create(
            user=request.user,
            action='update',
            model_name='TransmutationBand',
            object_id='all',
            description='Reset transmutation table to default bands',
        )
    messages.success(request, 'Transmutation table reset to default DepEd bands.')
    return redirect('grades:transmutation_table')


@teacher_or_admin_required
def encode_modal(request):
    """Returns a modal listing the teacher's assignments for encoding grades for a selected period."""
    current_sy = SchoolYear.objects.filter(is_current=True).first()
    current_period = GradingPeriod.objects.filter(is_current=True).first()
    
    period_pk = request.GET.get('period')
    if period_pk:
        grading_period = get_object_or_404(GradingPeriod, pk=period_pk)
    else:
        grading_period = current_period
    
    if request.user.is_teacher:
        assignments = TeacherAssignment.objects.filter(
            teacher=request.user, school_year=current_sy
        ).select_related('subject', 'section', 'section__grade_level')
    else:
        assignments = TeacherAssignment.objects.filter(
            school_year=current_sy
        ).select_related('teacher', 'subject', 'section', 'section__grade_level')
    
    assignments = assignments.order_by(
        'section__grade_level__level', 'section__grade_level_id',
        'section__name', 'section_id', 'subject__name', 'pk',
    )

    # Get submission statuses for the selected period
    submissions_status = {}
    if current_sy and grading_period:
        for sub in GradeSubmission.objects.filter(
            school_year=current_sy, grading_period=grading_period
        ).order_by('-submitted_at'):
            key = (sub.teacher_id, sub.subject_id, sub.section_id)
            if key not in submissions_status:
                submissions_status[key] = sub.status
    
    submission_status_by_pk = {}
    for assignment in assignments:
        key = (assignment.teacher_id, assignment.subject_id, assignment.section_id)
        submission_status_by_pk[assignment.pk] = submissions_status.get(key)
    
    return render(request, 'grades/partials/encode_modal.html', {
        'assignments': assignments,
        'grading_period': grading_period,
        'submission_status_by_pk': submission_status_by_pk,
    })


@never_cache
@teacher_or_admin_required
def grade_encode_select(request):
    """Teacher selects a subject from dropdown and dynamically loads the grade entry table."""
    current_sy = SchoolYear.objects.filter(is_current=True).first()
    current_period = GradingPeriod.objects.filter(is_current=True).first()
    all_periods = list(GradingPeriod.objects.filter(school_year=current_sy).order_by('order')) if current_sy else []
    
    period_pk = request.GET.get('period')
    if period_pk:
        grading_period = get_object_or_404(GradingPeriod, pk=period_pk)
    else:
        grading_period = current_period
    
    if not grading_period:
        messages.error(request, 'No grading period selected.')
        return redirect('grades:grade_list')
    
    if not grading_period.is_submissions_open:
        messages.error(request, 'Grade submissions are not open for this grading period.')
        return redirect('grades:grade_list')
    
    if request.user.is_teacher:
        assignments = TeacherAssignment.objects.filter(
            teacher=request.user, school_year=current_sy
        ).select_related('subject', 'section', 'section__grade_level')
    else:
        assignments = TeacherAssignment.objects.filter(
            school_year=current_sy
        ).select_related('teacher', 'subject', 'section', 'section__grade_level')
    
    assignments = assignments.order_by(
        'section__grade_level__level', 'section__grade_level_id',
        'section__name', 'section_id', 'subject__name', 'pk',
    )

    selected_assignment = None
    assignment_pk = request.GET.get('assignment')
    if assignment_pk:
        selected_assignment = get_object_or_404(TeacherAssignment, pk=assignment_pk)
        # Ensure teacher can only access their own assignments
        if request.user.is_teacher and selected_assignment.teacher != request.user:
            messages.error(request, 'Access denied.')
            return redirect('grades:grade_encode_select')
    
    context = {
        'assignments': assignments,
        'grading_period': grading_period,
        'all_periods': all_periods,
        'selected_assignment': selected_assignment,
    }
    
    if selected_assignment:
        component = _resolve_mapeh_component(selected_assignment, request.GET.get('component'))
        context.update(_sequence_context(selected_assignment, all_periods, grading_period))

        students = _enrolled_students_for_assignment(selected_assignment)
        
        existing_grades = {
            g.student_id: g for g in Grade.objects.filter(
                subject=selected_assignment.subject,
                section=selected_assignment.section,
                school_year=selected_assignment.school_year,
                grading_period=grading_period,
                component=component,
            ).select_related('student')
        }
        
        grade_data = []
        for student in students:
            grade_data.append({
                'student': student,
                'grade': existing_grades.get(student.id)
            })

        weights = _weights_from_grades(item['grade'] for item in grade_data)
        maxes = _maxes_from_grades(item['grade'] for item in grade_data)
        
        submission = GradeSubmission.objects.filter(
            teacher=selected_assignment.teacher,
            subject=selected_assignment.subject,
            section=selected_assignment.section,
            school_year=selected_assignment.school_year,
            grading_period=grading_period
        ).first()
        
        incomplete_count, _ = _incomplete_student_count(selected_assignment, grading_period, component)
        context.update({
            'mapeh_component': component,
            'mapeh_tabs': _mapeh_component_tabs(selected_assignment, grading_period, component, select=True),
            'has_draft_grades': any(grade.status == 'draft' for grade in existing_grades.values()),
            'students': students,
            'grade_data': grade_data,
            'weights': weights,
            'maxes': maxes,
            'submission': submission,
            'can_submit': _can_submit(submission, has_incomplete=bool(component and incomplete_count)),
        })
        
        if request.headers.get('HX-Request'):
            return render(request, 'grades/partials/grade_encode_select_table.html', context)
    
    return render(request, 'grades/grade_encode_select.html', context)


@never_cache
@teacher_or_admin_required
def grade_encode_all(request):
    """Show all teacher assignments with students so teacher can enter all grades at once."""
    current_sy = SchoolYear.objects.filter(is_current=True).first()
    current_period = GradingPeriod.objects.filter(is_current=True).first()
    all_periods = list(GradingPeriod.objects.filter(school_year=current_sy).order_by('order')) if current_sy else []
    
    period_pk = request.GET.get('period')
    if period_pk:
        grading_period = get_object_or_404(GradingPeriod, pk=period_pk)
    else:
        grading_period = current_period
    
    if not grading_period:
        messages.error(request, 'No grading period selected.')
        return redirect('grades:grade_list')
    
    if not grading_period.is_submissions_open:
        messages.error(request, 'Grade submissions are not open for this grading period.')
        return redirect('grades:grade_list')
    
    if request.user.is_teacher:
        assignments = TeacherAssignment.objects.filter(
            teacher=request.user, school_year=current_sy
        ).select_related('subject', 'section', 'section__grade_level')
    else:
        assignments = TeacherAssignment.objects.filter(
            school_year=current_sy
        ).select_related('teacher', 'subject', 'section', 'section__grade_level')
    
    # Build data structure: assignment -> list of {student, grade}
    # Also compute the strict Q1->Q4 sequential state per assignment and aggregate
    # a shared state for the period tabs at the top of the page.
    assignment_data = []
    locked_periods = set()
    total_assignments = 0
    period_locked_count = {p.pk: 0 for p in all_periods}
    period_has_current = {p.pk: False for p in all_periods}

    for assignment in assignments:
        total_assignments += 1
        access, assignment_locked = _period_access(assignment, all_periods)
        locked_periods |= assignment_locked
        for p in all_periods:
            if access.get(p.pk) == 'locked':
                period_locked_count[p.pk] += 1
            elif access.get(p.pk) == 'current':
                period_has_current[p.pk] = True

        if is_mapeh_subject(assignment.subject.name):
            assignment_data.append({'assignment': assignment, 'is_mapeh': True, 'can_submit': False})
            continue

        students = _enrolled_students_for_assignment(assignment)
        
        existing_grades = {
            g.student_id: g for g in Grade.objects.filter(
                subject=assignment.subject,
                section=assignment.section,
                school_year=assignment.school_year,
                grading_period=grading_period
            ).select_related('student')
        }
        
        student_grades = []
        for student in students:
            student_grades.append({
                'student': student,
                'grade': existing_grades.get(student.id)
            })

        weights = _weights_from_grades(sg['grade'] for sg in student_grades)
        maxes = _maxes_from_grades(sg['grade'] for sg in student_grades)
        
        submission = GradeSubmission.objects.filter(
            teacher=request.user,
            subject=assignment.subject,
            section=assignment.section,
            school_year=assignment.school_year,
            grading_period=grading_period
        ).first()

        current_state = access.get(grading_period.pk, 'blocked')
        assignment_data.append({
            'assignment': assignment,
            'field_prefix': f'assignment_{assignment.pk}_',
            'student_grades': student_grades,
            'weights': weights,
            'maxes': maxes,
            'submission': submission,
            'locked': current_state == 'locked',
            'blocked': current_state == 'blocked',
            'editable': current_state == 'current',
            'can_submit': current_state == 'current' and _can_submit(submission),
        })

    # Aggregate tab state across all of the teacher's assignments.
    for p in all_periods:
        if total_assignments and period_locked_count[p.pk] == total_assignments:
            p.access_state = 'locked'
        elif period_has_current[p.pk]:
            p.access_state = 'current'
        else:
            p.access_state = 'blocked'

    current_all_locked = total_assignments > 0 and period_locked_count.get(grading_period.pk, 0) == total_assignments
    next_actionable = next((p for p in all_periods if p.access_state == 'current'), None)
    any_submittable = any(item['can_submit'] for item in assignment_data)

    return render(request, 'grades/grade_encode_all.html', {
        'grading_period': grading_period,
        'all_periods': all_periods,
        'assignment_data': assignment_data,
        'locked_periods': locked_periods,
        'any_submittable': any_submittable,
        'current_period_locked': current_all_locked,
        'current_period_editable': period_has_current.get(grading_period.pk, False),
        'current_period_blocked': (not current_all_locked) and not period_has_current.get(grading_period.pk, False),
        'next_actionable_period': next_actionable,
        'prior_periods_locked': [
            p for p in all_periods
            if p.access_state == 'locked' and p.order < grading_period.order
        ],
    })


@teacher_or_admin_required
def grade_save_all(request):
    """Save grades for all teacher assignments at once."""
    if request.method != 'POST':
        return HttpResponse(status=405)
    
    period_pk = request.POST.get('period')
    if period_pk:
        grading_period = get_object_or_404(GradingPeriod, pk=period_pk)
    else:
        grading_period = GradingPeriod.objects.filter(is_current=True).first()
    
    if not grading_period:
        messages.error(request, 'No grading period selected.')
        return redirect('grades:grade_list')
    
    if not grading_period.is_submissions_open:
        messages.error(request, 'Grade submissions are not open for this grading period.')
        return redirect('grades:grade_list')
    
    current_sy = SchoolYear.objects.filter(is_current=True).first()
    
    if request.user.is_teacher:
        assignments = TeacherAssignment.objects.filter(
            teacher=request.user, school_year=current_sy
        ).select_related('subject', 'section')
    else:
        assignments = TeacherAssignment.objects.filter(
            school_year=current_sy
        ).select_related('subject', 'section')
    
    action = request.POST.get('action', 'draft')
    saved_assignments = []
    locked_skipped_total = 0
    blocked_assignments = 0
    under_review_skipped = 0
    
    for assignment in assignments:
        if is_mapeh_subject(assignment.subject.name):
            continue

        # Backend enforcement of the strict Q1 -> Q2 -> Q3 -> Q4 sequence: skip any
        # assignment whose target quarter is finalized or out of sequence.
        if _sequential_save_block(assignment, grading_period):
            blocked_assignments += 1
            continue

        # Prevent duplicate submissions: skip assignments already under review
        # (pending) or already validated (approved). Only missing/returned may submit.
        under_review = GradeSubmission.objects.filter(
            teacher=request.user,
            subject=assignment.subject,
            section=assignment.section,
            school_year=assignment.school_year,
            grading_period=grading_period,
            status__in=['pending', 'approved'],
        ).exists()
        if under_review:
            under_review_skipped += 1
            continue

        students = Student.objects.filter(
            grade_level=assignment.section.grade_level,
            section=assignment.section,
            status__in=ENROLLED_STATUSES
        )
        
        # Per-class weight config (each assignment's table posts its own weights).
        weights, weight_error = _parse_weights(request.POST, prefix=f'assignment_{assignment.pk}_')
        if weight_error:
            messages.error(request, f'{assignment.subject} — {assignment.section}: {weight_error}')
            continue

        # Class-wide 'highest possible score' per category, posted once per
        # assignment's table and applied to every learner (mirrors grade_save).
        is_esp = assignment.subject.is_esp
        existing_maxes = _maxes_from_grades(Grade.objects.filter(
            subject=assignment.subject, section=assignment.section,
            school_year=assignment.school_year, grading_period=grading_period,
        ))
        maxes, max_error = _parse_maxes(request.POST, prefix=f'assignment_{assignment.pk}_', fallback=existing_maxes, is_esp=is_esp)
        if max_error:
            messages.error(request, f'{assignment.subject} — {assignment.section}: {max_error}')
            continue
        written_highest = maxes['ww']
        performance_highest = maxes['pt']
        assessment_highest = maxes['qa']

        student_ids_with_data = []
        has_data = False
        
        for student in students:
            prefix = f'assignment_{assignment.pk}_student_{student.id}'
            ww_items = [request.POST.get(f'{prefix}_written_{i}', '') for i in (1, 2, 3, 4, 5)]
            pt_items = [request.POST.get(f'{prefix}_performance_{i}', '') for i in (1, 2, 3)]
            as_items = [request.POST.get(f'{prefix}_assessment_{i}', '') for i in (1, 2, 3)]
            wa_items = [request.POST.get(f'{prefix}_written_affective_{i}', '') for i in (1, 2, 3, 4, 5)] if is_esp else [''] * 5
            pa_items = [request.POST.get(f'{prefix}_performance_affective_{i}', '') for i in (1, 2, 3)] if is_esp else [''] * 3
            pb_items = [request.POST.get(f'{prefix}_performance_behavioral_{i}', '') for i in (1, 2, 3)] if is_esp else [''] * 3

            existing_grade = Grade.objects.filter(
                student=student,
                subject=assignment.subject,
                grading_period=grading_period,
                school_year=assignment.school_year,
            ).first()

            if not existing_grade and not any(v.strip() for v in ww_items + pt_items + as_items + wa_items + pa_items + pb_items):
                continue

            # Backend enforcement of sequential locking: validated/locked grades
            # stay immutable to teachers even while submissions are open.
            if existing_grade and existing_grade.status in IMMUTABLE_GRADE_STATUSES:
                locked_skipped_total += 1
                continue
            
            try:
                ww_vals = [float(v) if v.strip() else None for v in ww_items]
                pt_vals = [float(v) if v.strip() else None for v in pt_items]
                as_vals = [float(v) if v.strip() else None for v in as_items]
                wa_vals = [float(v) if v.strip() else None for v in wa_items]
                pa_vals = [float(v) if v.strip() else None for v in pa_items]
                pb_vals = [float(v) if v.strip() else None for v in pb_items]
            except (ValueError, TypeError):
                messages.error(request, f'Invalid grade values for {student.full_name} in {assignment.subject}.')
                continue

            written = sum(v or 0 for v in ww_vals)
            performance = sum(v or 0 for v in pt_vals)
            assessment = sum(v or 0 for v in as_vals)
            written_affective = sum(v or 0 for v in wa_vals)
            performance_affective = sum(v or 0 for v in pa_vals)
            performance_behavioral = sum(v or 0 for v in pb_vals)

            if any(v is not None and v < 0 for v in ww_vals + pt_vals + as_vals + wa_vals + pa_vals + pb_vals):
                messages.error(request, f'Item scores for {student.full_name} in {assignment.subject} cannot be negative.')
                continue

            if not (written <= written_highest and performance <= performance_highest and assessment <= assessment_highest):
                messages.error(request, f'Total scores for {student.full_name} in {assignment.subject} cannot exceed their highest possible score.')
                continue

            # Optional domains are only bounded when a maximum is configured.
            if any(h > 0 and t > h for t, h in (
                    (written_affective, maxes['wa']),
                    (performance_affective, maxes['pa']),
                    (performance_behavioral, maxes['pb']))):
                messages.error(request, f'Domain total scores for {student.full_name} in {assignment.subject} cannot exceed their highest possible score.')
                continue

            student_ids_with_data.append(student.id)
            has_data = True

            initial_grade = weighted_initial_grade(
                (('cognitive', written, written_highest, WW_DOMAIN_SHARES['cognitive']),
                 ('affective', written_affective, maxes['wa'], WW_DOMAIN_SHARES['affective'])),
                (('cognitive', performance, performance_highest, PT_DOMAIN_SHARES['cognitive']),
                 ('affective', performance_affective, maxes['pa'], PT_DOMAIN_SHARES['affective']),
                 ('behavioral', performance_behavioral, maxes['pb'], PT_DOMAIN_SHARES['behavioral'])),
                assessment, assessment_highest,
                weights['ww'], weights['pt'], weights['as'],
            )
            # Weighted total = initial grade; the stored term grade is transmuted.
            term_grade = transmute_grade(initial_grade)
            missing = any((
                scores_missing(ww_vals, maxes['ww_items'], written, written_highest),
                scores_missing(pt_vals, maxes['pt_items'], performance, performance_highest),
                scores_missing(as_vals, maxes['as_items'], assessment, assessment_highest),
                is_esp and scores_missing(wa_vals, maxes['wa_items'], written_affective, maxes['wa']),
                is_esp and scores_missing(pa_vals, maxes['pa_items'], performance_affective, maxes['pa']),
                is_esp and scores_missing(pb_vals, maxes['pb_items'], performance_behavioral, maxes['pb']),
            ))
            remarks = grade_remarks(term_grade, missing)
            status = 'submitted' if action == 'submit' else 'draft'
            
            grade, created = Grade.objects.update_or_create(
                student=student,
                subject=assignment.subject,
                grading_period=grading_period,
                school_year=assignment.school_year,
                defaults={
                    'section': assignment.section,
                    'written_work_1': ww_vals[0], 'written_work_2': ww_vals[1], 'written_work_3': ww_vals[2],
                    'written_work_4': ww_vals[3], 'written_work_5': ww_vals[4],
                    'written_work_1_highest': maxes['ww_items'][0], 'written_work_2_highest': maxes['ww_items'][1],
                    'written_work_3_highest': maxes['ww_items'][2], 'written_work_4_highest': maxes['ww_items'][3],
                    'written_work_5_highest': maxes['ww_items'][4],
                    'written_work': written,
                    'written_work_highest': written_highest,
                    'performance_task_1': pt_vals[0], 'performance_task_2': pt_vals[1], 'performance_task_3': pt_vals[2],
                    'performance_task_1_highest': maxes['pt_items'][0], 'performance_task_2_highest': maxes['pt_items'][1],
                    'performance_task_3_highest': maxes['pt_items'][2],
                    'performance_task': performance,
                    'performance_task_highest': performance_highest,
                    'assessment_1': as_vals[0], 'assessment_2': as_vals[1], 'assessment_3': as_vals[2],
                    'assessment_1_highest': maxes['as_items'][0], 'assessment_2_highest': maxes['as_items'][1],
                    'assessment_3_highest': maxes['as_items'][2],
                    'assessment': assessment,
                    'assessment_highest': assessment_highest,
                    'written_work_affective_1': wa_vals[0], 'written_work_affective_2': wa_vals[1],
                    'written_work_affective_3': wa_vals[2], 'written_work_affective_4': wa_vals[3],
                    'written_work_affective_5': wa_vals[4],
                    'written_work_affective_1_highest': maxes['wa_items'][0], 'written_work_affective_2_highest': maxes['wa_items'][1],
                    'written_work_affective_3_highest': maxes['wa_items'][2], 'written_work_affective_4_highest': maxes['wa_items'][3],
                    'written_work_affective_5_highest': maxes['wa_items'][4],
                    'written_work_affective': written_affective,
                    'written_work_affective_highest': maxes['wa'],
                    'performance_task_affective_1': pa_vals[0], 'performance_task_affective_2': pa_vals[1],
                    'performance_task_affective_3': pa_vals[2],
                    'performance_task_affective_1_highest': maxes['pa_items'][0], 'performance_task_affective_2_highest': maxes['pa_items'][1],
                    'performance_task_affective_3_highest': maxes['pa_items'][2],
                    'performance_task_affective': performance_affective,
                    'performance_task_affective_highest': maxes['pa'],
                    'performance_task_behavioral_1': pb_vals[0], 'performance_task_behavioral_2': pb_vals[1],
                    'performance_task_behavioral_3': pb_vals[2],
                    'performance_task_behavioral_1_highest': maxes['pb_items'][0], 'performance_task_behavioral_2_highest': maxes['pb_items'][1],
                    'performance_task_behavioral_3_highest': maxes['pb_items'][2],
                    'performance_task_behavioral': performance_behavioral,
                    'performance_task_behavioral_highest': maxes['pb'],
                    'written_work_weight': weights['ww'],
                    'performance_task_weight': weights['pt'],
                    'assessment_weight': weights['as'],
                    'initial_grade': initial_grade,
                    'quarter_grade': term_grade,
                    'final_grade': term_grade,
                    'remarks': remarks,
                    'status': status,
                    'encoded_by': existing_grade.encoded_by if existing_grade else request.user,
                    'updated_by': request.user,
                }
            )

            action_desc = 'grade_encode' if created else 'grade_update'
            AuditLog.objects.create(
                user=request.user,
                action=action_desc,
                model_name='Grade',
                object_id=str(grade.id),
                description=f'{"Encoded" if created else "Updated"} grade for {student.full_name} in {assignment.subject}'
            )
        
        if action == 'submit' and has_data:
            submission, created = GradeSubmission.objects.get_or_create(
                teacher=request.user,
                subject=assignment.subject,
                section=assignment.section,
                school_year=assignment.school_year,
                grading_period=grading_period,
                defaults={'status': 'pending'}
            )
            if not created:
                # Resubmission after return: reset so it immediately shows under review.
                submission.status = 'pending'
                submission.reviewed_at = None
                submission.submitted_at = timezone.now()
                submission.save(update_fields=['status', 'reviewed_at', 'submitted_at'])
            Grade.objects.filter(
                student__id__in=student_ids_with_data,
                subject=assignment.subject,
                section=assignment.section,
                school_year=assignment.school_year,
                grading_period=grading_period,
                status='draft'
            ).update(status='submitted')
            
            AuditLog.objects.create(
                user=request.user,
                action='grade_submit',
                model_name='GradeSubmission',
                object_id=str(submission.id),
                description=f'Submitted grades for {assignment.subject} - {assignment.section} ({grading_period.name})'
            )
            saved_assignments.append(assignment.subject.name)
    
    if locked_skipped_total:
        messages.warning(
            request,
            f'{locked_skipped_total} validated grade(s) are locked and could not be modified. '
            'Contact the Registrar to return them for correction.'
        )
    
    if under_review_skipped:
        messages.warning(
            request,
            f'{under_review_skipped} class(es) were skipped for {grading_period.name}: '
            'already submitted and under review by the Registrar. Duplicate submissions are not allowed.'
        )
    
    if blocked_assignments:
        messages.warning(
            request,
            f'{blocked_assignments} class(es) were skipped for {grading_period.name}: finalized or '
            'not yet reachable in the T1 → T2 → T3 sequence.'
        )
    
    if action == 'submit':
        if saved_assignments:
            messages.success(request, f'Grades submitted for {len(saved_assignments)} subject(s) for {grading_period.name}.')
        else:
            messages.info(request, 'No grades were submitted. Make sure to enter grades before submitting.')
    else:
        messages.success(request, 'Grades saved as draft.')
    
    return redirect(f'{reverse("grades:grade_encode_all")}?period={grading_period.pk}')
