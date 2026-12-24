from flask import Blueprint, flash, redirect, render_template, request, url_for

from routes.decorators import get_logged_in_user, normalize_role, roles_required
from services import (
    GRADE_SCALE,
    PARTNER_BANKS,
    cancel_student_krs,
    get_config,
    get_courses_grouped_by_semester,
    get_courses_list,
    get_equivalences,
    get_feature_window_state,
    get_programs,
    get_student_application,
    get_student_assessment_results,
    get_student_grades,
    get_student_grades_map,
    get_student_proposals,
    get_student_sks_rate,
    get_user_by_id,
    get_user_by_username,
    pay_student_invoice,
    reissue_expired_invoice,
    reset_expired_krs_for_reenrollment,
    submit_course_proposal,
    submit_student_krs,
)

mahasiswa_bp = Blueprint('mahasiswa', __name__)


def _resolve_student_id() -> int:
    user = get_logged_in_user()
    if user and normalize_role(user['role']) == 'mahasiswa':
        return user['id']
    default_student = get_user_by_username('1084729301')
    return default_student['id'] if default_student else 1


def _is_student_user() -> bool:
    user = get_logged_in_user()
    return bool(user and normalize_role(user['role']) == 'mahasiswa')


def _is_student_blocked_by_closure() -> bool:
    """Blokir akses form KRS / Usulan khusus untuk Mahasiswa saat periode SA ditutup oleh Prodi."""
    return _is_student_user() and get_config('registration_status', 'Buka') != 'Buka'


@mahasiswa_bp.route('/katalog')
@roles_required('mahasiswa')
def katalog():
    selected_prodi = request.args.get('prodi', '60')
    courses = get_courses_list(prodi_code=selected_prodi)
    grouped_courses = get_courses_grouped_by_semester(prodi_code=selected_prodi)
    programs = get_programs(active_only=True)
    return render_template(
        'mahasiswa_katalog.html',
        courses=courses,
        grouped_courses=grouped_courses,
        programs=programs,
        selected_prodi=selected_prodi,
        active_tab='katalog',
    )


@mahasiswa_bp.route('/usulan', methods=['GET', 'POST'])
@roles_required('mahasiswa')
def usulan():
    if _is_student_blocked_by_closure():
        flash("PERINGATAN: Bukan Periode Mengisi KRS Semester Antara.", "warning")
        return redirect(url_for('main.index'))

    proposal_state = get_feature_window_state('proposal')
    proposal_open = (proposal_state['status'] == 'Buka') or not _is_student_user()

    student_id = _resolve_student_id()
    student = get_user_by_id(student_id)
    programs = get_programs(active_only=True)

    if request.method == 'POST':
        if not proposal_open:
            if proposal_state['reason'] == 'not_started':
                flash(
                    f"PERINGATAN: Fitur Usulan MK Baru belum dibuka "
                    f"(dibuka mulai {proposal_state['auto_open_at'].replace('T', ' ')} WIB).",
                    "warning",
                )
            elif proposal_state['reason'] == 'ended':
                flash(
                    f"PERINGATAN: Periode Usulan MK Baru telah ditutup "
                    f"(berakhir pada {proposal_state['auto_close_at'].replace('T', ' ')} WIB).",
                    "warning",
                )
            else:
                flash("PERINGATAN: Fitur Usulan MK Baru sedang ditutup oleh Program Studi.", "warning")
            return redirect(url_for('mahasiswa.usulan'))

        is_cross_prodi = request.form.get('is_cross_prodi') == '1'
        target_prodi_code = (
            request.form.get('target_prodi_code', '55')
            if is_cross_prodi
            else (student['prodi_code'] or '60')
        )
        try:
            sks = int(request.form.get('sks', '3'))
        except (TypeError, ValueError):
            sks = 3
        try:
            semester_target = int(request.form.get('semester_target', '1'))
        except (TypeError, ValueError):
            semester_target = 1

        success, message = submit_course_proposal(
            student_id=student_id,
            target_prodi_code=target_prodi_code,
            course_code=request.form.get('course_code', ''),
            course_name=request.form.get('course_name', ''),
            sks=sks,
            semester_target=semester_target,
            is_cross_prodi=is_cross_prodi,
            origin_course_code=request.form.get('origin_course_code', ''),
            origin_course_name=request.form.get('origin_course_name', ''),
            syllabus_summary=request.form.get('syllabus_summary', ''),
            reason=request.form.get('reason', ''),
        )
        flash(message, 'success' if success else 'danger')
        return redirect(url_for('mahasiswa.usulan'))

    proposals = get_student_proposals(student_id)
    equivalences = get_equivalences()
    return render_template(
        'mahasiswa_usulan.html',
        student=student,
        programs=programs,
        proposals=proposals,
        equivalences=equivalences,
        proposal_open=proposal_open,
        proposal_state=proposal_state,
        active_tab='usulan',
    )


@mahasiswa_bp.route('/krs')
@roles_required('mahasiswa')
def krs():
    if _is_student_blocked_by_closure():
        flash("PERINGATAN: Bukan Periode Mengisi KRS Semester Antara.", "warning")
        return redirect(url_for('main.index'))

    student_id = _resolve_student_id()
    student = get_user_by_id(student_id)
    app_data, krs_items, invoice = get_student_application(student_id)
    courses = get_courses_list(prodi_code='ALL')
    grouped_courses = get_courses_grouped_by_semester(prodi_code='ALL')
    grades_map = get_student_grades_map(student_id)
    student_grades = get_student_grades(student_id)

    active_items = [item for item in krs_items if item['status'] == 'Aktif'] if krs_items else []
    current_selected_ids = [item['course_id'] for item in active_items]
    current_jenis_map = {item['course_id']: item['jenis_pengambilan'] for item in active_items}

    return render_template(
        'mahasiswa_krs.html',
        student=student,
        app=app_data,
        krs_items=krs_items,
        invoice=invoice,
        available_courses=courses,
        grouped_courses=grouped_courses,
        grades_map=grades_map,
        student_grades=student_grades,
        current_selected_ids=current_selected_ids,
        current_jenis_map=current_jenis_map,
        partner_banks=PARTNER_BANKS,
        active_tab='krs',
    )


@mahasiswa_bp.route('/krs/submit', methods=['POST'])
@roles_required('mahasiswa')
def krs_submit():
    if _is_student_blocked_by_closure():
        flash("PERINGATAN: Bukan Periode Mengisi KRS Semester Antara.", "warning")
        return redirect(url_for('main.index'))

    student_id = _resolve_student_id()
    course_ids = request.form.getlist('course_ids', type=int)
    preferred_bank = request.form.get('preferred_bank', 'Bank Mandiri')

    selections = []
    for cid in course_ids:
        jenis = request.form.get(f'jenis_{cid}')
        selections.append({'course_id': cid, 'jenis_pengambilan': jenis})

    success, message = submit_student_krs(student_id, selections, preferred_bank=preferred_bank)
    flash(message, 'success' if success else 'danger')
    return redirect(url_for('mahasiswa.krs'))


@mahasiswa_bp.route('/krs/cancel', methods=['POST'])
@roles_required('mahasiswa')
def krs_cancel():
    if _is_student_blocked_by_closure():
        flash("PERINGATAN: Bukan Periode Mengisi KRS Semester Antara.", "warning")
        return redirect(url_for('main.index'))

    student_id = _resolve_student_id()
    success, message = cancel_student_krs(student_id)
    flash(message, 'info' if success else 'danger')
    return redirect(url_for('mahasiswa.krs'))


@mahasiswa_bp.route('/hasil_penilaian')
@roles_required('mahasiswa')
def hasil_penilaian():
    student_id = _resolve_student_id()
    student = get_user_by_id(student_id)
    selected_prodi = request.args.get('prodi', student['prodi_code'] if student and student['prodi_code'] else '60')
    programs = get_programs(active_only=True)
    assessment = get_student_assessment_results(student_id, prodi_code=selected_prodi)

    return render_template(
        'mahasiswa_hasil_penilaian.html',
        student=student,
        programs=programs,
        selected_prodi=selected_prodi,
        sa_items=assessment['sa_items'],
        grouped_courses=assessment['grouped_courses'],
        semester_sa_counts=assessment['semester_sa_counts'],
        semester_graded_counts=assessment['semester_graded_counts'],
        summary=assessment['summary'],
        default_open_semester=assessment['default_open_semester'],
        grade_scale=GRADE_SCALE,
        active_tab='hasil_penilaian',
    )


@mahasiswa_bp.route('/tagihan')
@roles_required('mahasiswa')
def tagihan():
    student_id = _resolve_student_id()
    student = get_user_by_id(student_id)
    app_data, krs_items, invoice = get_student_application(student_id)
    rumpun = (student['rumpun_ilmu'] if student else 'Sarjana Reguler') or 'Sarjana Reguler'
    student_rate = get_student_sks_rate(student_id)

    payment_state = get_feature_window_state('payment')
    payment_open = (payment_state['status'] == 'Buka') or not _is_student_user()

    return render_template(
        'mahasiswa_tagihan.html',
        student=student,
        app=app_data,
        invoice=invoice,
        items=krs_items,
        student_rate=student_rate,
        student_rumpun=rumpun,
        payment_open=payment_open,
        payment_state=payment_state,
        active_tab='tagihan',
    )


@mahasiswa_bp.route('/tagihan/bayar/<int:invoice_id>', methods=['POST'])
@roles_required('mahasiswa')
def tagihan_bayar(invoice_id: int):
    payment_state = get_feature_window_state('payment')
    if _is_student_user() and payment_state['status'] != 'Buka':
        flash("PERINGATAN: Masa Pembayaran VA sedang ditutup sehingga pembayaran belum dapat diproses.", "warning")
        return redirect(url_for('mahasiswa.tagihan'))

    student_id = _resolve_student_id()
    success, message = pay_student_invoice(invoice_id, student_id)
    flash(message, 'success' if success else 'danger')
    return redirect(url_for('mahasiswa.tagihan'))


@mahasiswa_bp.route('/tagihan/buat-va-ulang/<int:invoice_id>', methods=['POST'])
@roles_required('mahasiswa')
def tagihan_buat_va_ulang(invoice_id: int):
    payment_state = get_feature_window_state('payment')
    if _is_student_user() and payment_state['status'] != 'Buka':
        flash("PERINGATAN: Masa Pembayaran VA sedang ditutup sehingga VA belum dapat diterbitkan ulang.", "warning")
        return redirect(url_for('mahasiswa.tagihan'))

    student_id = _resolve_student_id()
    success, message = reissue_expired_invoice(invoice_id, student_id)
    flash(message, 'success' if success else 'danger')
    return redirect(url_for('mahasiswa.tagihan'))


@mahasiswa_bp.route('/krs/ulang-expired', methods=['POST'])
@roles_required('mahasiswa')
def krs_ulang_expired():
    if _is_student_blocked_by_closure():
        flash("PERINGATAN: Bukan Periode Mengisi KRS Semester Antara.", "warning")
        return redirect(url_for('main.index'))

    student_id = _resolve_student_id()
    success, message = reset_expired_krs_for_reenrollment(student_id)
    flash(message, 'info' if success else 'danger')
    return redirect(url_for('mahasiswa.krs'))


@mahasiswa_bp.route('/cetak_krs')
@roles_required('mahasiswa')
def cetak_krs():
    student_id = _resolve_student_id()
    student = get_user_by_id(student_id)
    app_data, krs_items, invoice = get_student_application(student_id)

    if not app_data or app_data['status'] != 'Lunas':
        flash(
            "Pencetakan Kartu Rencana Studi hanya dapat dilakukan setelah status pembayaran lunas.",
            "warning",
        )
        return redirect(url_for('mahasiswa.tagihan'))

    active_items = [item for item in krs_items if item['status'] == 'Aktif']
    return render_template(
        'mahasiswa_cetak_krs.html',
        student=student,
        app=app_data,
        items=active_items,
        invoice=invoice,
    )
