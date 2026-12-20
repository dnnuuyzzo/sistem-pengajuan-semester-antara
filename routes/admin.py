from flask import Blueprint, flash, redirect, render_template, request, url_for

from routes.decorators import ROLE_LABELS, get_logged_in_user, roles_required
from services import (
    VALID_ROLES,
    apply_avatar_form_action,
    create_user,
    delete_user,
    get_all_users,
    get_dpas,
    get_programs,
    update_user,
)

admin_bp = Blueprint('admin', __name__, url_prefix='/admin')


ADMIN_CREATABLE_ROLES = VALID_ROLES
ADMIN_ROLE_UNITS = {
    'keuangan': 'Biro Perencanaan & Keuangan',
    'superadmin': 'Universitas',
}


@admin_bp.route('/users')
@roles_required('superadmin')
def users_list():
    users = get_all_users()
    dpas = get_dpas()
    programs = get_programs(active_only=False)
    return render_template(
        'admin_users.html',
        users=users,
        dpas=dpas,
        programs=programs,
        valid_roles=VALID_ROLES,
        creatable_roles=ADMIN_CREATABLE_ROLES,
        role_labels=ROLE_LABELS,
        active_tab='admin_users',
    )


@admin_bp.route('/users/add', methods=['POST'])
@roles_required('superadmin')
def users_add():
    role = (request.form.get('role') or '').strip()
    if role not in VALID_ROLES:
        flash("Peran pengguna tidak valid.", "danger")
        return redirect(url_for('admin.users_list'))

    login_id = (request.form.get('nim_nip') or '').strip()
    prodi_code = (request.form.get('prodi_code') or '60').strip()
    unit_name = ADMIN_ROLE_UNITS.get(role) or (request.form.get('prodi') or '').strip()

    if role not in ADMIN_ROLE_UNITS:
        programs = get_programs(active_only=False)
        matched = next((p for p in programs if p['code'] == prodi_code), None)
        if matched:
            unit_name = matched['name']
        elif not unit_name:
            unit_name = 'Teknik Informatika'

    success, message = create_user(
        username=login_id,
        password=request.form.get('password', ''),
        name=request.form.get('name', ''),
        nim_nip=login_id,
        role=role,
        prodi=unit_name,
        email=request.form.get('email', ''),
        ipk=0.0,
        semester=4 if role == 'mahasiswa' else 0,
        dpa_id=None,
        prodi_code=None if role in ADMIN_ROLE_UNITS else prodi_code,
        status_sanksi='Aktif Bebas Sanksi',
    )
    flash(message, 'success' if success else 'danger')
    return redirect(url_for('admin.users_list'))


@admin_bp.route('/users/edit/<int:user_id>', methods=['POST'])
@roles_required('superadmin')
def users_edit(user_id: int):
    current = get_logged_in_user()
    is_active = 1 if request.form.get('is_active') == '1' else 0
    if current and current['id'] == user_id and is_active == 0:
        flash("Anda tidak dapat menonaktifkan akun Super Admin yang sedang login.", "danger")
        return redirect(url_for('admin.users_list'))

    role = (request.form.get('role') or '').strip() or None
    if current and current['id'] == user_id and role != 'superadmin':
        flash("Anda tidak dapat menurunkan peran akun Anda sendiri saat sedang login.", "danger")
        return redirect(url_for('admin.users_list'))

    if role in ADMIN_ROLE_UNITS:
        resolved_prodi = ADMIN_ROLE_UNITS[role]
    else:
        resolved_prodi = request.form.get('prodi', '')

    success, message = update_user(
        user_id=user_id,
        name=request.form.get('name', ''),
        nim_nip=request.form.get('nim_nip', ''),
        prodi=resolved_prodi,
        email=request.form.get('email', ''),
        role=role,
        new_password=request.form.get('new_password'),
        is_active=is_active,
        status_sanksi=request.form.get('status_sanksi'),
    )
    flash(message, 'success' if success else 'danger')
    if success:
        av_ok, av_msg = apply_avatar_form_action(
            user_id,
            file_storage=request.files.get('avatar'),
            clear_flag=request.form.get('clear_avatar') == '1',
        )
        if av_msg:
            flash(av_msg, 'success' if av_ok else 'danger')
    return redirect(url_for('admin.users_list'))


@admin_bp.route('/users/delete/<int:user_id>', methods=['POST'])
@roles_required('superadmin')
def users_delete(user_id: int):
    current = get_logged_in_user()
    if current and current['id'] == user_id:
        flash("Tidak dapat menghapus akun yang sedang login.", "danger")
        return redirect(url_for('admin.users_list'))

    success, message = delete_user(user_id)
    flash(message, 'warning' if success else 'danger')
    return redirect(url_for('admin.users_list'))
