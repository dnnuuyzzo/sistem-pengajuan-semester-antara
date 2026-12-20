from flask import Blueprint, flash, redirect, render_template, request, url_for

from routes.decorators import get_logged_in_user, normalize_role, roles_required
from services import (
    GRADE_SCALE,
    confirm_lecturer_dispensation,
    confirm_lecturer_teaching,
    get_course_by_id,
    get_courses_list,
    get_lecturer_official_roster,
    submit_course_grade,
)

dosen_bp = Blueprint('dosen', __name__)


def _resolve_lecturer_scope():
    user = get_logged_in_user()
    if user and normalize_role(user['role']) == 'superadmin':
        return user['id'], True
    return user['id'], False


@dosen_bp.route('/dosen')
@roles_required('dosen')
def dashboard():
    lecturer_id, allow_any = _resolve_lecturer_scope()
    courses = get_courses_list(prodi_code='ALL')
    my_courses = courses if allow_any else [c for c in courses if c['lecturer_id'] == lecturer_id]

    return render_template(
        'dosen_dashboard.html',
        courses=my_courses,
        active_tab='dosen',
    )


@dosen_bp.route('/dosen/peserta')
@roles_required('dosen')
def peserta():
    lecturer_id, allow_any = _resolve_lecturer_scope()
    official_roster = get_lecturer_official_roster(None if allow_any else lecturer_id)

    course_map = {}
    for r in official_roster:
        cid = r['course_id']
        if cid not in course_map:
            course_map[cid] = {
                'course_id': cid,
                'course_code': r['course_code'],
                'course_name': r['course_name'],
                'sks': r['sks'],
                'schedule_day': r['schedule_day'],
                'schedule_time': r['schedule_time'],
                'room': r['room'],
                'class_status': r['class_status'],
                'student_count': 0,
            }
        course_map[cid]['student_count'] += 1

    return render_template(
        'dosen_peserta.html',
        schedule_courses=list(course_map.values()),
        active_tab='dosen_peserta',
    )


@dosen_bp.route('/dosen/peserta/<int:course_id>')
@roles_required('dosen')
def peserta_detail(course_id: int):
    lecturer_id, allow_any = _resolve_lecturer_scope()
    course = get_course_by_id(course_id)
    if not course or (not allow_any and course['lecturer_id'] != lecturer_id):
        flash("Anda tidak berwenang melihat daftar mahasiswa pada mata kuliah tersebut.", "danger")
        return redirect(url_for('dosen.peserta'))

    official_roster = get_lecturer_official_roster(None if allow_any else lecturer_id)
    students = [r for r in official_roster if r['course_id'] == course_id]

    return render_template(
        'dosen_peserta_detail.html',
        course=course,
        students=students,
        active_tab='dosen_peserta',
    )


@dosen_bp.route('/dosen/penilaian')
@roles_required('dosen')
def penilaian():
    lecturer_id, allow_any = _resolve_lecturer_scope()
    roster = get_lecturer_official_roster(None if allow_any else lecturer_id)
    selected_course = request.args.get('course', 'ALL')
    if selected_course != 'ALL':
        filtered_roster = [r for r in roster if r['course_code'] == selected_course]
    else:
        filtered_roster = roster

    distinct_courses = []
    seen_codes = set()
    for r in roster:
        if r['course_code'] not in seen_codes:
            seen_codes.add(r['course_code'])
            distinct_courses.append({
                'code': r['course_code'],
                'name': r['course_name'],
            })

    total_cnt = len(roster)
    graded_cnt = sum(1 for r in roster if r['final_grade'])
    passed_cnt = sum(1 for r in roster if r['pass_status'] == 'Lulus')
    failed_cnt = sum(1 for r in roster if r['pass_status'] == 'Tidak Lulus')

    return render_template(
        'dosen_penilaian.html',
        roster=filtered_roster,
        distinct_courses=distinct_courses,
        selected_course=selected_course,
        grade_scale=GRADE_SCALE,
        stats={
            'total': total_cnt,
            'graded': graded_cnt,
            'passed': passed_cnt,
            'failed': failed_cnt,
            'pending': total_cnt - graded_cnt,
        },
        active_tab='dosen_penilaian',
    )


@dosen_bp.route('/dosen/penilaian/simpan/<int:item_id>', methods=['POST'])
@roles_required('dosen')
def penilaian_simpan(item_id: int):
    lecturer_id, allow_any = _resolve_lecturer_scope()
    success, message = submit_course_grade(
        item_id=item_id,
        lecturer_id=lecturer_id,
        allow_any=allow_any,
        numeric_score_raw=request.form.get('numeric_score'),
        grade_notes=request.form.get('grade_notes', ''),
    )
    flash(message, 'success' if success else 'danger')
    selected_course = request.form.get('selected_course', 'ALL')
    if selected_course and selected_course != 'ALL':
        return redirect(url_for('dosen.penilaian', course=selected_course))
    return redirect(url_for('dosen.penilaian'))


@dosen_bp.route('/dosen/confirm/<int:course_id>', methods=['POST'])
@roles_required('dosen')
def confirm(course_id: int):
    lecturer_id, allow_any = _resolve_lecturer_scope()
    course = get_course_by_id(course_id)
    if not course or (not allow_any and course['lecturer_id'] != lecturer_id):
        flash("Anda tidak berwenang mengonfirmasi mata kuliah tersebut.", "danger")
        return redirect(url_for('dosen.dashboard'))

    agreed = request.form.get('agreed') == '1'
    confirm_lecturer_teaching(course_id, agreed)
    status_str = "BERSEDIA MENGAJAR" if agreed else "MENOLAK MENGAJAR"
    flash(f"Konfirmasi mengajar berhasil disimpan: {status_str}.", "success")
    return redirect(url_for('dosen.dashboard'))


@dosen_bp.route('/dosen/dispensasi/<int:course_id>', methods=['POST'])
@roles_required('dosen')
def dispensasi(course_id: int):
    lecturer_id, allow_any = _resolve_lecturer_scope()
    course = get_course_by_id(course_id)
    if not course or (not allow_any and course['lecturer_id'] != lecturer_id):
        flash("Anda tidak berwenang mengonfirmasi kelas dispensasi untuk mata kuliah tersebut.", "danger")
        return redirect(url_for('dosen.dashboard'))

    agreed = request.form.get('agreed') == '1'
    confirm_lecturer_dispensation(course_id, agreed)
    status_str = "BERSEDIA MENGAJAR KELAS DISPENSASI" if agreed else "TIDAK BERSEDIA MENGAJAR KELAS DISPENSASI"
    flash(
        f"Konfirmasi kelas dispensasi berhasil dikirim ke Program Studi: {status_str}.",
        "info",
    )
    return redirect(url_for('dosen.dashboard'))
