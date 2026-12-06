document.addEventListener('DOMContentLoaded', function() {
    // HTMX CSRF token configuration
    function getCookie(name) {
        let cookieValue = null;
        if (document.cookie && document.cookie !== '') {
            const cookies = document.cookie.split(';');
            for (let i = 0; i < cookies.length; i++) {
                const cookie = cookies[i].trim();
                if (cookie.substring(0, name.length + 1) === (name + '=')) {
                    cookieValue = decodeURIComponent(cookie.substring(name.length + 1));
                    break;
                }
            }
        }
        return cookieValue;
    }
    document.body.addEventListener('htmx:configRequest', function(e) {
        e.detail.headers['X-CSRFToken'] = getCookie('csrftoken');
    });

    // Toast notification system
    window.showToast = function(message, type = 'success') {
        const container = document.getElementById('toast-container');
        if (!container) return;
        
        const accents = {
            success: 'toast-success',
            error: 'toast-error',
            warning: 'toast-warning',
            info: 'toast-info'
        };
        const icons = {
            success: '<path stroke-linecap="round" stroke-linejoin="round" stroke-width="1.8" d="M9 12l2 2 4-4m6 2a9 9 0 11-18 0 9 9 0 0118 0z"/>',
            error: '<path stroke-linecap="round" stroke-linejoin="round" stroke-width="1.8" d="M12 9v4m0 4h.01M10.29 3.86L1.82 18a2 2 0 001.71 3h16.94a2 2 0 001.71-3L13.71 3.86a2 2 0 00-3.42 0z"/>',
            warning: '<path stroke-linecap="round" stroke-linejoin="round" stroke-width="1.8" d="M12 9v4m0 4h.01M10.29 3.86L1.82 18a2 2 0 001.71 3h16.94a2 2 0 001.71-3L13.71 3.86a2 2 0 00-3.42 0z"/>',
            info: '<path stroke-linecap="round" stroke-linejoin="round" stroke-width="1.8" d="M13 16h-1v-4h-1m1-4h.01M21 12a9 9 0 11-18 0 9 9 0 0118 0z"/>'
        };
        const accent = accents[type] || accents.info;

        const toast = document.createElement('div');
        toast.className = 'toast ' + accent + ' translate-x-full opacity-0';
        toast.innerHTML = '<svg class="h-5 w-5 shrink-0" fill="none" stroke="currentColor" viewBox="0 0 24 24">' + (icons[type] || icons.info) + '</svg><span>' + message + '</span>';
        container.appendChild(toast);
        
        requestAnimationFrame(() => {
            toast.classList.remove('translate-x-full', 'opacity-0');
        });
        
        setTimeout(() => {
            toast.classList.add('translate-x-full', 'opacity-0');
            setTimeout(() => toast.remove(), 300);
        }, 3000);
    };

    document.body.addEventListener('bulkAssignmentSaved', function (event) {
        window.showToast(event.detail.value);
    });
    
    // Auto-dismiss Django messages as toasts (initial page load).
    document.querySelectorAll('[data-toast]').forEach(function (msg) {
        if (msg.dataset.toastShown === '1') return;
        msg.dataset.toastShown = '1';
        window.showToast(msg.textContent, msg.dataset.toast);
    });

    // Bridge HTMX swaps with Alpine.js and the toast system.
    //
    // When HTMX injects a partial (e.g. a modal form, a filtered table) any
    // Alpine component inside that fragment must be re-initialised -- Alpine's
    // own MutationObserver occasionally misses nodes replaced via `outerHTML`
    // swap or inserted with a click-outside/`x-cloak` still visible.
    // `Alpine.initializeTree` is idempotent, safe to call on already-hydrated
    // trees. Django [data-toast] markers injected via HTMX also need a
    // re-scan because the top-level loop above only runs once at boot.
    document.body.addEventListener('htmx:afterSwap', function (evt) {
        const target = evt.detail && evt.detail.target;
        if (!target || !target.querySelectorAll) return;

        if (window.Alpine) {
            // Alpine v3 exposes `initTree` (some builds alias it as
            // `initializeTree`). Both are idempotent on already-hydrated nodes.
            const initFn = window.Alpine.initTree || window.Alpine.initializeTree;
            if (typeof initFn === 'function') {
                try { initFn.call(window.Alpine, target); } catch (_) { /* no-op */ }
            }
        }

        if (target.matches && target.matches('[data-toast]') && target.dataset.toastShown !== '1') {
            target.dataset.toastShown = '1';
            window.showToast(target.textContent, target.dataset.toast);
        }
        target.querySelectorAll('[data-toast]').forEach(function (msg) {
            if (msg.dataset.toastShown === '1') return;
            msg.dataset.toastShown = '1';
            window.showToast(msg.textContent, msg.dataset.toast);
        });
    });

    // Close modal on successful HTMX response
    document.body.addEventListener('htmx:beforeRequest', function (e) {
        const target = e.detail.target;
        if (target && target.id === 'modal-content') {
            // Show loading state
        }
    });
});

// Alpine.js modal component
function modal() {
    return {
        isOpen: false,
        loading: false,
        openModal(url) {
            this.isOpen = true;
            this.loading = true;
            const modalContent = document.getElementById('modal-content');
            modalContent.innerHTML = '<div class="p-6 text-center text-gray-500"><svg class="animate-spin h-8 w-8 mx-auto text-blue-500" fill="none" viewBox="0 0 24 24"><circle class="opacity-25" cx="12" cy="12" r="10" stroke="currentColor" stroke-width="4"></circle><path class="opacity-75" fill="currentColor" d="M4 12a8 8 0 018-8V0C5.373 0 0 5.373 0 12h4zm2 5.291A7.962 7.962 0 014 12H0c0 3.042 1.135 5.824 3 7.938l3-2.647z"></path></svg></div>';
            htmx.ajax('GET', url, '#modal-content');
        },
        closeModal() {
            this.isOpen = false;
            this.loading = false;
            const modalContent = document.getElementById('modal-content');
            if (modalContent) modalContent.innerHTML = '';
        }
    };
}

function matchesAssignmentChoices(choice, grade, year) {
    return Boolean(grade && year && choice.dataset.grade === grade &&
        (!choice.dataset.year || choice.dataset.year === year));
}

function teacherAssignmentChoices() {
    return {
        init() {
            this.updateChoices();
        },
        updateChoices() {
            const { grade, school_year: schoolYear, subject, section } = this.$root.elements;
            for (const select of [subject, section]) {
                select.disabled = !grade.value || !schoolYear.value;
                for (const option of select.options) {
                    if (!option.value) continue;
                    option.hidden = option.disabled = !matchesAssignmentChoices(option, grade.value, schoolYear.value);
                }
                if (select.selectedOptions[0]?.disabled) select.value = '';
                select.options[0].textContent = select.disabled
                    ? 'Choose school year and grade first'
                    : select === subject ? 'Choose a subject' : 'Choose a section';
            }
        },
    };
}

function studentSectionChoices() {
    return {
        allOptions: [],
        init() {
            const section = this.$root.elements.section;
            if (!section) return;
            this.allOptions = Array.from(section.options)
                .filter(option => option.value)
                .map(option => ({
                    value: option.value,
                    text: option.textContent,
                    year: option.dataset.year || '',
                    grade: option.dataset.grade || '',
                }));
            this.updateChoices();
        },
        updateChoices(event) {
            if (event && event.target && !['school_year', 'grade_level'].includes(event.target.name)) {
                return;
            }
            const { school_year: schoolYear, grade_level: gradeLevel, section } = this.$root.elements;
            if (!section || !schoolYear) return;

            const year = schoolYear.value;
            const grade = gradeLevel ? gradeLevel.value : '';
            const previousValue = section.value;

            const matching = year
                ? this.allOptions.filter(opt => opt.year === year && (!grade || opt.grade === grade))
                : [];

            section.innerHTML = '';
            const placeholder = document.createElement('option');
            placeholder.value = '';
            if (!year) {
                placeholder.textContent = 'Choose school year first';
            } else if (!matching.length) {
                placeholder.textContent = 'No sections available';
            } else {
                placeholder.textContent = 'Select section';
            }
            section.appendChild(placeholder);

            for (const opt of matching) {
                const el = document.createElement('option');
                el.value = opt.value;
                el.textContent = opt.text;
                el.dataset.year = opt.year;
                el.dataset.grade = opt.grade;
                section.appendChild(el);
            }

            section.disabled = !year || !matching.length;
            section.value = matching.some(opt => opt.value === previousValue) ? previousValue : '';
        },
    };
}

function assignmentScheduleBuilder(builder) {
    const dayOrder = ['Mon', 'Tue', 'Wed', 'Thu', 'Fri', 'Sat'];
    const rows = builder.querySelector('[data-slot-rows]');
    const template = builder.querySelector('[data-slot-template]');
    const empty = builder.querySelector('[data-empty-hint]');
    const fields = ['day', 'start', 'end', 'room'];
    const input = (row, field) => row.querySelector(`[data-slot-field="${field}"]`);
    const read = () => Array.from(rows.children, row => Object.fromEntries(
        fields.map(field => [field, input(row, field).value]),
    ));
    const sync = () => empty.classList.toggle('hidden', rows.children.length > 0);
    function add(slot) {
        const fragment = template.content.cloneNode(true);
        for (const field of fields) input(fragment, field).value = slot[field] || '';
        rows.appendChild(fragment);
        sync();
    }
    if (!builder.dataset.initialized) {
        builder.dataset.initialized = '1';
        builder.querySelector('[data-add-slot]').addEventListener('click', () => {
            const slots = read();
            const day = dayOrder.find(option => !slots.some(slot => slot.day === option)) || 'Mon';
            add({ ...slots.at(-1), day });
        });
        builder.querySelector('[data-fill-weekdays]').addEventListener('click', () => {
            const slots = read();
            const first = slots[0] || { start: '08:00', end: '09:00' };
            for (const day of dayOrder.slice(0, 5)) {
                if (!slots.some(slot => slot.day === day)) add({ ...first, day });
            }
        });
        rows.addEventListener('click', event => {
            const remove = event.target.closest('[data-remove-slot]');
            if (remove) {
                remove.closest('[data-slot-row]').remove();
                sync();
            }
        });
    }
    return {
        read,
        load(slots) {
            rows.replaceChildren();
            slots.forEach(add);
            sync();
        },
    };
}

function bulkTeacherAssignment() {
    let form;
    let groups;
    let occupied;
    let schedule;
    let drafts;
    let target;
    let currentPair = '';
    let scheduleContext;
    return {
        hasSelection: false,
        newCount: 0,
        alreadyAssigned: [],
        conflicts: [],
        get canSubmit() {
            return this.hasSelection && this.newCount > 0 && !this.conflicts.length;
        },
        get buttonLabel() {
            if (!this.newCount) return 'Create assignments';
            return `Create ${this.newCount} ${this.newCount === 1 ? 'assignment' : 'assignments'}`;
        },
        init() {
            form = this.$root.querySelector('form');
            schedule = assignmentScheduleBuilder(form.querySelector('[data-schedule-builder]'));
            target = form.querySelector('[data-schedule-target]');
            drafts = new Map(Object.entries(JSON.parse(this.$root.querySelector('#assignment-schedule-drafts').textContent)));
            const slots = JSON.parse(this.$root.querySelector('#bulk-assignment-slots').textContent);
            occupied = new Map(slots.map(([year, subject, section, teacher, name]) => [
                `${year}/${subject}/${section}`, { teacher: String(teacher), name },
            ]));
            groups = Array.from(form.querySelectorAll('[data-choice-group]')).map(group => ({
                group,
                choices: Array.from(group.querySelectorAll('[data-choice]')).map(row => ({
                    row, input: row.querySelector('input'), label: row.querySelector('[data-choice-label]').textContent,
                })),
            }));
            this.update();
        },
        chooseSchedule(pair) {
            if (pair === currentPair) return;
            if (currentPair) drafts.set(currentPair, schedule.read());
            currentPair = pair;
            schedule.load(drafts.get(pair) || []);
        },
        prepareSchedules() {
            if (currentPair) drafts.set(currentPair, schedule.read());
            const selected = Array.from(target.options, option => [option.value, drafts.get(option.value) || []]);
            form.elements.schedule_drafts.value = JSON.stringify(Object.fromEntries(selected));
        },
        toggleVisible(event) {
            const group = event.currentTarget.closest('[data-choice-group]');
            const visible = groups.find(item => item.group === group).choices.filter(choice => !choice.row.hidden);
            const checked = !visible.every(choice => choice.input.checked);
            visible.forEach(choice => { choice.input.checked = checked; });
            this.update();
        },
        update() {
            const { teacher, school_year: schoolYear, grade } = form.elements;
            const year = schoolYear.value;
            const context = `${teacher.value}/${year}`;
            if (scheduleContext !== undefined && context !== scheduleContext) {
                drafts.clear();
                currentPair = '';
                schedule.load([]);
            }
            scheduleContext = context;
            const [subjects, sections] = groups.map(({ group, choices }) => {
                choices.forEach(({ row, input }) => {
                    input.disabled = !matchesAssignmentChoices(input, grade.value, year);
                    if (input.disabled) input.checked = false;
                    row.hidden = input.disabled;
                });
                const selected = choices.filter(choice => choice.input.checked);
                const visible = choices.filter(choice => !choice.row.hidden);
                group.querySelector('[data-selected-count]').textContent = `${selected.length} selected`;
                const empty = group.querySelector('[data-no-choices]');
                empty.hidden = visible.length > 0;
                empty.textContent = grade.value && year
                    ? `No ${group.dataset.choiceGroup} available.`
                    : 'Choose a school year and grade first.';
                const toggle = group.querySelector('[data-toggle-visible]');
                toggle.hidden = !visible.length;
                toggle.textContent = visible.every(choice => choice.input.checked) ? 'Clear shown' : 'Select shown';
                return selected;
            });

            this.hasSelection = Boolean(teacher.value && subjects.length && sections.length);
            this.newCount = 0;
            this.alreadyAssigned = [];
            this.conflicts = [];
            const options = [];
            if (this.hasSelection) {
                for (const subject of subjects) {
                    for (const section of sections) {
                        const pair = `${subject.input.value}:${section.input.value}`;
                        const key = `${year}/${subject.input.value}/${section.input.value}`;
                        const existing = occupied.get(key);
                        const label = `${subject.label} · ${section.label}`;
                        if (!existing) options.push(new Option(label, pair));
                        else if (existing.teacher === teacher.value) this.alreadyAssigned.push({ key, label });
                        else this.conflicts.push({ key, label: `${label} — ${existing.name}` });
                    }
                }
            }
            this.newCount = options.length;
            target.replaceChildren(...options);
            if (options.some(option => option.value === currentPair)) target.value = currentPair;
            else this.chooseSchedule(target.value);
        },
    };
}

// Alpine.js section-list selection: row checkboxes bind to `selected`, the
// header checkbox selects every row on the current page, and the bulk bar opens
// the server-rendered confirmation modal for the chosen ids.
function sectionSelection() {
    return {
        selected: [],
        get pageIds() {
            return Array.from(this.$root.querySelectorAll('input[name="section_ids"]')).map(input => input.value);
        },
        get allSelected() {
            const ids = this.pageIds;
            return ids.length > 0 && ids.every(id => this.selected.includes(id));
        },
        toggleAll(checked) {
            this.selected = checked ? this.pageIds.slice() : [];
        },
        confirmDelete() {
            if (!this.selected.length) return;
            const url = this.$root.dataset.bulkDeleteUrl + '?ids=' + this.selected.join(',');
            window.dispatchEvent(new CustomEvent('open-modal', { detail: { url } }));
        },
    };
}

// Transmutation of the initial (weighted) grade into the official term grade,
// mirroring grades/models.py. Bounds are integer hundredths so the comparison is
// exact at the 2-decimal precision the initial grade is stored with.
const TRANSMUTATION_BANDS = [
    [9950, 100], [9832, 99], [9714, 98], [9596, 97], [9478, 96], [9360, 95],
    [9242, 94], [9124, 93], [9006, 92], [8888, 91], [8770, 90], [8652, 89],
    [8534, 88], [8416, 87], [8298, 86], [8180, 85], [8062, 84], [7944, 83],
    [7826, 82], [7708, 81], [7590, 80], [7472, 79], [7354, 78], [7236, 77],
    [7118, 76], [7000, 75], [6534, 74], [6067, 73], [5601, 72], [5134, 71],
    [4667, 70], [4201, 69], [3734, 68], [3268, 67], [2801, 66], [2335, 65],
    [1868, 64], [1401, 63], [935, 62], [468, 61], [0, 60],
];

const DESCRIPTOR_BANDS = [
    [90, 'Advancing'], [80, 'Benchmarking'], [75, 'Connecting'],
    [65, 'Developing'], [0, 'Emerging'],
];

function transmuteGrade(initial) {
    const hundredths = Math.max(0, Math.min(10000, Math.round(Number(initial) * 100)));
    for (const [min, term] of TRANSMUTATION_BANDS) {
        if (hundredths >= min) return term;
    }
    return 60;
}

function gradeDescriptor(term) {
    for (const [min, name] of DESCRIPTOR_BANDS) {
        if (term >= min) return name;
    }
    return 'Emerging';
}

// Domain shares of each category's weight, mirroring grades/models.py: Written
// Work splits 50/50 across Cognitive/Affective, Performance Tasks 20/20/60
// across Cognitive/Affective/Behavioral. A domain with no scores and no configured
// highest is unused; its share redistributes proportionally to the active ones.
const WW_DOMAIN_SHARES = { cognitive: 0.5, affective: 0.5 };
const PT_DOMAIN_SHARES = { cognitive: 0.2, affective: 0.2, behavioral: 0.6 };

function splitDomainWeights(domains, categoryWeight) {
    const out = {};
    domains.forEach(d => { out[d.name] = 0; });
    const weight = parseFloat(categoryWeight) || 0;
    const active = domains.filter(d => d.total > 0 || d.max > 0);
    if (!active.length || weight <= 0) return out;
    const shareTotal = active.reduce((s, d) => s + d.share, 0);
    active.forEach(d => { out[d.name] = weight * d.share / shareTotal; });
    return out;
}

// Alpine.js grade-entry row component: dynamic item-count (scored/highest) badge,
// live percentage & weighted score per category, the live initial (weighted)
// grade, and the term grade it transmutes to with its descriptor. `init` is
// { w: { v: [v1..v5] }, wa: { v: [v1..v5] }, p: { v: [v1..v3] }, pa: { v: [v1..v3] },
// pb: { v: [v1..v3] }, a: { v: [v1..v3] }, savedInitial } seeded from the saved
// grade (w/p/a are the cognitive domains and the assessment; wa/pa/pb are the
// affective/behavioral domains). The per-row numerator (raw total) is owned by the
// row; the denominator ("highest possible score") and the category weights (ww/pt/qa
// and wwMax/waMax/ptMax/paMax/pbMax/qaMax, teacher-configured once on the <table>
// scope) resolve through the Alpine prototype-chain scope, so every row's badge
// reflects the class-wide maximum rather than a hardcoded 100.
function gradeRow(init) {
    init = init || {};
    function cat(seed) {
        seed = seed || {};
        const vals = Array.isArray(seed.v) ? seed.v : [];
        return {
            // Fixed 5 slots so array-index x-model bindings stay reactive; extra
            // slots render as empty inputs (performance/assessment use 1-3).
            v: [0, 1, 2, 3, 4].map(i => (vals[i] != null && vals[i] !== '' ? vals[i] : '')),
            get total() { return this.v.reduce((s, x) => s + (parseFloat(x) || 0), 0); },
        };
    }
    function saved(value) {
        const n = Number(value);
        // Rows created but never encoded store 0, which is not a grade: show "-"
        // instead of transmuting an empty row to the table's floor of 60.
        return n > 0 ? n : null;
    }
    return {
        _w: cat(init.w),
        _wa: cat(init.wa),
        _p: cat(init.p),
        _pa: cat(init.pa),
        _pb: cat(init.pb),
        _a: cat(init.a),
        _savedInitial: saved(init.savedInitial),
        fmt(n) {
            if (!isFinite(n)) return '0';
            return String(Math.round(n * 100) / 100);
        },
        // ww/pt/qa (weights) and the *Max getters (class maxima) come from the
        // parent <table> Alpine scope (merged via the prototype chain); these
        // getters read them with safe DepEd defaults (20 / 50 / 30).
        get _ww() { return (this.ww !== undefined ? this.ww : 20) || 0; },
        get _pt() { return (this.pt !== undefined ? this.pt : 50) || 0; },
        get _qa() { return (this.qa !== undefined ? this.qa : 30) || 0; },
        get _wwWeights() {
            return splitDomainWeights([
                { name: 'cognitive', total: this._w.total, max: parseFloat(this.wwMax) || 0, share: WW_DOMAIN_SHARES.cognitive },
                { name: 'affective', total: this._wa.total, max: parseFloat(this.waMax) || 0, share: WW_DOMAIN_SHARES.affective },
            ], this._ww);
        },
        get _ptWeights() {
            return splitDomainWeights([
                { name: 'cognitive', total: this._p.total, max: parseFloat(this.ptMax) || 0, share: PT_DOMAIN_SHARES.cognitive },
                { name: 'affective', total: this._pa.total, max: parseFloat(this.paMax) || 0, share: PT_DOMAIN_SHARES.affective },
                { name: 'behavioral', total: this._pb.total, max: parseFloat(this.pbMax) || 0, share: PT_DOMAIN_SHARES.behavioral },
            ], this._pt);
        },
        get wwCogW() { return this._wwWeights.cognitive; },
        get wwAffW() { return this._wwWeights.affective; },
        get ptCogW() { return this._ptWeights.cognitive; },
        get ptAffW() { return this._ptWeights.affective; },
        get ptBehW() { return this._ptWeights.behavioral; },
        // Percentage score: raw total as a % of the class maximum (falls back to
        // treating the total as an already-percentage score when no max is set).
        ps(c, max) {
            const m = parseFloat(max);
            return (isFinite(m) && m > 0) ? c.total / m * 100 : c.total;
        },
        ws(c, weight, max) { return this.ps(c, max) * (weight || 0) / 100; },
        get liveQG() {
            const w = this._ww + this._pt + this._qa;
            if (w <= 0) return 0;
            const ww = this._wwWeights, pt = this._ptWeights;
            return (this.ps(this._w, this.wwMax) * ww.cognitive
                  + this.ps(this._wa, this.waMax) * ww.affective
                  + this.ps(this._p, this.ptMax) * pt.cognitive
                  + this.ps(this._pa, this.paMax) * pt.affective
                  + this.ps(this._pb, this.pbMax) * pt.behavioral
                  + this.ps(this._a, this.qaMax) * this._qa) / w;
        },
        // Initial grade: the weighted total at the 2-decimal precision it is stored
        // with, so the preview transmutes exactly like the server. Rows with nothing
        // entered fall back to their saved initial grade.
        get initialGrade() {
            const entered = [this._w, this._wa, this._p, this._pa, this._pb, this._a]
                .some(c => c.v.some(value => value !== '' && value !== null && value !== undefined));
            return entered ? Math.round(this.liveQG * 100) / 100 : this._savedInitial;
        },
        // Term grade: the initial grade run through the transmutation table.
        get termGrade() {
            return this.initialGrade === null ? null : transmuteGrade(this.initialGrade);
        },
        get description() {
            return this.termGrade === null ? '-' : gradeDescriptor(this.termGrade);
        },
        scoresMissing(c, maxItems, fallbackMax) {
            const required = (maxItems || []).map((m, i) => parseFloat(m) > 0 ? i : -1).filter(i => i >= 0);
            if (required.length) {
                return required.some(i => c.v[i] === '' || c.v[i] === null || c.v[i] === undefined);
            }
            if ((parseFloat(fallbackMax) || 0) > 0) {
                return c.v.every(x => x === '' || x === null || x === undefined) && c.total <= 0;
            }
            return false;
        },
        get hasMissingScores() {
            return this.scoresMissing(this._w, this.wwMaxItems, this.wwMax)
                || this.scoresMissing(this._p, this.ptMaxItems, this.ptMax)
                || this.scoresMissing(this._a, this.qaMaxItems, this.qaMax)
                || (this.esp && (
                    this.scoresMissing(this._wa, this.waMaxItems, this.waMax)
                    || this.scoresMissing(this._pa, this.paMaxItems, this.paMax)
                    || this.scoresMissing(this._pb, this.pbMaxItems, this.pbMax)
                ));
        },
        get remark() {
            if (this.hasMissingScores) return 'Incomplete';
            return this.termGrade === null ? '' : (this.termGrade >= 75 ? 'Passed' : 'Failed');
        },
    };
}

// Global function to close modal from HTMX responses
function closeModal() {
    window.dispatchEvent(new CustomEvent('close-modal'));
}

// ---------------------------------------------------------------------------
// Liquid glass sheen
// ---------------------------------------------------------------------------
// Glass surfaces carry a specular highlight. Tracking the pointer and feeding
// its position into the --mx / --my custom properties makes the highlight
// travel across the surface the way light behaves on real glass, which is
// what sells the material over a flat translucent panel.
//
// The pointer position is coalesced into a single animation frame so a fast
// mouse cannot flood the style engine, and the highlight is reset to its
// resting position when the pointer leaves the surface.
(function () {
    'use strict';

    var SHEEN_TARGETS = [
        '.glass', '.glass-panel', '.surface-card', '.stat-card',
        '.modal-card', '.toast', '.icon-tile',
        '.btn-secondary', '.formal-button-secondary'
    ].join(', ');

    var reduced = window.matchMedia('(prefers-reduced-motion: reduce)');
    var frame = null;
    var pending = null;
    var active = null;

    function reset(el) {
        if (!el) return;
        el.style.setProperty('--mx', '50%');
        el.style.setProperty('--my', '0%');
    }

    function paint() {
        frame = null;
        if (!pending) return;
        var el = pending.el;
        var rect = el.getBoundingClientRect();
        if (!rect.width || !rect.height) return;
        var x = ((pending.x - rect.left) / rect.width) * 100;
        var y = ((pending.y - rect.top) / rect.height) * 100;
        el.style.setProperty('--mx', x.toFixed(2) + '%');
        el.style.setProperty('--my', y.toFixed(2) + '%');
    }

    document.addEventListener('pointermove', function (e) {
        if (reduced.matches) return;
        var target = e.target;
        if (!target || typeof target.closest !== 'function') return;

        var el = target.closest(SHEEN_TARGETS);
        if (el !== active) {
            reset(active);
            active = el;
        }
        if (!el) return;

        pending = { el: el, x: e.clientX, y: e.clientY };
        if (frame === null) frame = requestAnimationFrame(paint);
    }, { passive: true });

    // Leaving the window should not strand a highlight mid-surface.
    window.addEventListener('pointerleave', function () {
        reset(active);
        active = null;
    });
})();
