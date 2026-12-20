import os
from flask import Blueprint, Response, abort, current_app, flash, redirect, render_template, request, send_from_directory, url_for

from routes.decorators import get_logged_in_user, login_required
from services import clear_user_avatar, decode_avatar_data_uri, get_user_by_id, update_user_avatar
from services.user_service import MAX_AVATAR_BYTES

profile_bp = Blueprint('profile', __name__)


@profile_bp.route('/profil')
@login_required
def index():
    user = get_logged_in_user()
    return render_template('profile.html', user=user, active_tab='profile')


@profile_bp.route('/profil/foto', methods=['POST'])
@login_required
def upload_avatar():
    user = get_logged_in_user()
    file_storage = request.files.get('avatar')
    if not file_storage or not file_storage.filename:
        flash("Pilih berkas gambar (PNG, JPG, GIF, atau WEBP) terlebih dahulu.", "danger")
        return redirect(url_for('profile.index'))

    raw_bytes = file_storage.read(MAX_AVATAR_BYTES + 1)
    success, message = update_user_avatar(user['id'], raw_bytes)
    flash(message, 'success' if success else 'danger')
    return redirect(url_for('profile.index'))


@profile_bp.route('/profil/foto/hapus', methods=['POST'])
@login_required
def delete_avatar():
    user = get_logged_in_user()
    success, message = clear_user_avatar(user['id'])
    flash(message, 'info' if success else 'danger')
    return redirect(url_for('profile.index'))


@profile_bp.route('/profil/foto/<int:user_id>')
@login_required
def avatar_image(user_id: int):
    target = get_user_by_id(user_id)
    avatar_val = target['avatar'] if target else None
    if not avatar_val:
        abort(404)

    decoded = decode_avatar_data_uri(avatar_val)
    if decoded:
        raw_bytes, mime = decoded
        return Response(
            raw_bytes,
            mimetype=mime,
            headers={'Cache-Control': 'no-store, max-age=0'},
        )

    # Safe fallback only if a plain filename exists inside static/img
    safe_name = os.path.basename(avatar_val)
    if safe_name != avatar_val or '..' in safe_name:
        abort(404)
    img_dir = os.path.join(current_app.static_folder or '', 'img')
    if not os.path.isfile(os.path.join(img_dir, safe_name)):
        abort(404)
    return send_from_directory(img_dir, safe_name)
