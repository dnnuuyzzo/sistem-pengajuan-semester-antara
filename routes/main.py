from flask import Blueprint, current_app, jsonify, make_response, render_template, request

from database.connection import get_db_url
from routes.decorators import get_logged_in_user, login_required, normalize_role
from services import get_courses_grouped_by_semester, get_programs

main_bp = Blueprint('main', __name__)


@main_bp.route('/')
@login_required
def index():
    user = get_logged_in_user()
    role = normalize_role(user['role']) if user else ''

    grouped_courses = {}
    programs = []
    selected_prodi = request.args.get('prodi', '60')

    if role == 'mahasiswa':
        grouped_courses = get_courses_grouped_by_semester(prodi_code=selected_prodi)
        programs = get_programs(active_only=True)

    return render_template(
        'index.html',
        active_tab='home',
        grouped_courses=grouped_courses,
        programs=programs,
        selected_prodi=selected_prodi,
    )


@main_bp.route('/health')
def health():
    resp = make_response(jsonify({'status': 'ok'}), 200)
    resp.headers['X-DB-Backend'] = 'postgres' if get_db_url() else 'sqlite'
    resp.headers['X-App-Env'] = current_app.config.get('APP_ENV', 'development')
    return resp
