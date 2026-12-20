import threading
import zlib
from flask import Flask, current_app, flash, redirect, request, session, url_for
from werkzeug.middleware.proxy_fix import ProxyFix

from config import Config, is_vercel_runtime
from database import init_db
from routes import register_blueprints
from routes.decorators import ROLE_LABELS, get_logged_in_user, normalize_role
from services import (
    PARTNER_BANKS,
    get_all_configs,
    get_student_krs_notice,
    sync_all_feature_schedules,
)

PUBLIC_ENDPOINTS = {'auth.login', 'auth.logout', 'main.health', 'static'}


def create_app(config_overrides: dict | None = None) -> Flask:
    flask_app = Flask(
        __name__,
        static_folder='public/static',
        static_url_path='/static',
        template_folder='templates',
    )
    flask_app.config.from_object(Config)
    if config_overrides:
        flask_app.config.update(config_overrides)

    # Support reverse proxies on PaaS hosting (Vercel, Render, Railway, Nginx, etc.)
    flask_app.wsgi_app = ProxyFix(flask_app.wsgi_app, x_for=1, x_proto=1, x_host=1, x_prefix=1)

    db_init_lock = threading.Lock()
    flask_app.config['_DB_INITIALIZED'] = False

    def ensure_db_initialized() -> None:
        if flask_app.config.get('_DB_INITIALIZED'):
            return
        with db_init_lock:
            if flask_app.config.get('_DB_INITIALIZED'):
                return
            init_db(
                db_path=flask_app.config.get('DATABASE_PATH'),
                database_url=flask_app.config.get('DATABASE_URL'),
            )
            flask_app.config['_DB_INITIALIZED'] = True

    # Defer DB init on Vercel serverless cold start so module import stays well below
    # Vercel's ~10s initialization timeout; first non-health request runs it within maxDuration.
    if not is_vercel_runtime() or flask_app.config.get('TESTING'):
        with flask_app.app_context():
            ensure_db_initialized()

    @flask_app.before_request
    def enforce_authentication():
        if request.endpoint == 'main.health' or request.path.startswith('/static/'):
            return None
        ensure_db_initialized()
        if request.endpoint in PUBLIC_ENDPOINTS:
            return None
        sync_all_feature_schedules()
        if not get_logged_in_user():
            session.pop('user_id', None)
            flash("Silakan login terlebih dahulu untuk mengakses sistem.", "warning")
            return redirect(url_for('auth.login', next=request.path))
        return None

    @flask_app.context_processor
    def inject_global_vars():
        user = get_logged_in_user()
        role = normalize_role(user['role']) if user else ''
        student_krs_notice = (
            get_student_krs_notice(user['id'])
            if user and role == 'mahasiswa'
            else None
        )
        cfg = get_all_configs()
        app_env = current_app.config.get('APP_ENV', 'development')
        return {
            'app_env': app_env,
            'is_staging': app_env == 'staging',
            'current_user': user,
            'current_role': role,
            'current_role_label': ROLE_LABELS.get(role, role),
            'role_labels': ROLE_LABELS,
            'partner_banks': PARTNER_BANKS,
            'student_krs_notice': student_krs_notice,
            'avatar_version': lambda av: format(zlib.adler32((av or '').encode('utf-8')), 'x'),
            'active_semester': cfg.get('active_semester', 'Semester Antara 2026/2027'),
            'reg_status': cfg.get('registration_status', 'Buka'),
            'proposal_status': cfg.get('proposal_status', 'Buka'),
            'payment_status': cfg.get('payment_status', 'Buka'),
            'proposal_start': cfg.get('proposal_start', '2026-06-20'),
            'proposal_end': cfg.get('proposal_end', '2026-06-30'),
            'reg_start': cfg.get('registration_start', '2026-07-01'),
            'reg_end': cfg.get('registration_end', '2026-07-25'),
            'payment_start': cfg.get('payment_start', '2026-07-26'),
            'payment_end': cfg.get('payment_end', '2026-08-05'),
            'sks_rate': int(cfg.get('sks_rate') or 220000),
            'sks_rate_kesehatan': int(cfg.get('sks_rate_kesehatan') or 850000),
            'max_sks': int(cfg.get('max_sks') or 9),
            'min_quota': int(cfg.get('min_quota') or 10),
        }

    register_blueprints(flask_app)
    return flask_app


app = create_app()


if __name__ == '__main__':
    app.run(
        host=app.config.get('HOST', '127.0.0.1'),
        port=app.config.get('PORT', 5000),
        debug=app.config.get('DEBUG', False),
    )
