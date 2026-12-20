import secrets
from flask import Blueprint, flash, redirect, render_template, request, session, url_for

from routes.decorators import get_logged_in_user
from services import authenticate_user

auth_bp = Blueprint('auth', __name__)


def _is_safe_next_url(target: str | None) -> bool:
    if not target:
        return False
    return target.startswith('/') and not target.startswith('//')


@auth_bp.route('/login', methods=['GET', 'POST'])
def login():
    if get_logged_in_user():
        return redirect(url_for('main.index'))

    next_url = request.args.get('next') or request.form.get('next') or ''

    if request.method == 'POST':
        nim_nip = request.form.get('nim_nip', '')
        password = request.form.get('password', '')
        user, error = authenticate_user(nim_nip, password)

        if error or not user:
            flash(error or "Login gagal.", "danger")
            return render_template(
                'login.html',
                next_url=next_url,
                last_nim=nim_nip,
            )

        session.clear()
        session['user_id'] = user['id']
        session['login_nonce'] = secrets.token_hex(8)
        session.permanent = True

        if _is_safe_next_url(next_url):
            return redirect(next_url)
        return redirect(url_for('main.index'))

    return render_template(
        'login.html',
        next_url=next_url,
        last_nim='',
    )


@auth_bp.route('/logout', methods=['GET', 'POST'])
def logout():
    session.clear()
    flash("Anda telah berhasil logout dari sistem.", "info")
    return redirect(url_for('auth.login'))
