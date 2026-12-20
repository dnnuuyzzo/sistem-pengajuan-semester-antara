import os
import warnings
from datetime import timedelta
from urllib.parse import parse_qsl, quote, urlencode, urlsplit, urlunsplit

try:
    from dotenv import load_dotenv
    load_dotenv()
except ImportError:
    pass

BASE_DIR = os.path.dirname(os.path.abspath(__file__))

# Standard libpq URI query parameters accepted by psycopg v3.
# Non-libpq parameters added by ORM/cloud integrations (e.g. Supabase `supa=`,
# Prisma `pgbouncer=`, `connection_limit=`, `schema=`) cause psycopg.ProgrammingError
# if passed through verbatim.
_LIBPQ_QUERY_PARAMS = frozenset({
    'application_name', 'channel_binding', 'client_encoding', 'connect_timeout',
    'dbname', 'fallback_application_name', 'gssdelegation', 'gssencmode', 'gsslib',
    'host', 'hostaddr', 'keepalives', 'keepalives_count', 'keepalives_idle',
    'keepalives_interval', 'krbsrvname', 'load_balance_hosts', 'max_protocol_version',
    'min_protocol_version', 'options', 'passfile', 'password', 'port', 'replication',
    'require_auth', 'requirepeer', 'requiressl', 'service', 'ssl_max_protocol_version',
    'ssl_min_protocol_version', 'sslcert', 'sslcertmode', 'sslcompression', 'sslcrl',
    'sslcrldir', 'sslkey', 'sslmode', 'sslnegotiation', 'sslpassword', 'sslrootcert',
    'sslsni', 'target_session_attrs', 'tcp_user_timeout', 'user',
})


def is_vercel_runtime() -> bool:
    return bool(
        os.environ.get('VERCEL')
        or os.environ.get('VERCEL_ENV')
        or BASE_DIR.startswith('/var/task')
    )


def normalize_database_url(raw_url: str | None) -> str | None:
    if not raw_url:
        return None
    cleaned = raw_url.strip()
    if len(cleaned) >= 2 and cleaned[0] == cleaned[-1] and cleaned[0] in ('"', "'"):
        cleaned = cleaned[1:-1].strip()
    if not cleaned:
        return None

    for prefix in ('postgres://', 'postgresql+psycopg://', 'postgresql+psycopg2://'):
        if cleaned.startswith(prefix):
            cleaned = 'postgresql://' + cleaned[len(prefix):]
            break

    if cleaned.startswith('postgresql://'):
        parts = urlsplit(cleaned)
        if parts.query:
            filtered_pairs = [
                (k, v)
                for k, v in parse_qsl(parts.query, keep_blank_values=True)
                if k.lower() in _LIBPQ_QUERY_PARAMS
            ]
            cleaned = urlunsplit((
                parts.scheme,
                parts.netloc,
                parts.path,
                urlencode(filtered_pairs),
                parts.fragment,
            ))

    return cleaned


def _resolve_db_url() -> str | None:
    for env_key in (
        'DATABASE_URL',
        'POSTGRES_URL',
        'POSTGRES_PRISMA_URL',
        'POSTGRES_URL_NON_POOLING',
        'DATABASE_URL_UNPOOLED',
        'PRISMA_DATABASE_URL',
        'STORAGE_DATABASE_URL',
        'STORAGE_POSTGRES_URL',
        'STORAGE_URL',
        'NEON_DATABASE_URL',
        'NEON_POSTGRES_URL',
        'SUPABASE_POSTGRES_URL',
        'SUPABASE_DB_URL',
    ):
        val = normalize_database_url(os.environ.get(env_key))
        if val and val.startswith('postgresql://'):
            return val

    # Dynamically detect custom-prefixed Vercel Marketplace Postgres integrations
    # (e.g. MYAPP_DATABASE_URL, SA_POSTGRES_URL, DB_POSTGRES_URL_NON_POOLING).
    candidates: list[tuple[int, str, str]] = []
    for env_key, raw_val in os.environ.items():
        val = normalize_database_url(raw_val)
        if not val or not val.startswith('postgresql://'):
            continue
        upper = env_key.upper()
        if upper.endswith('_NO_SSL'):
            rank = 4
        elif upper.endswith(('_DATABASE_URL', '_POSTGRES_URL')):
            rank = 1
        elif upper.endswith(('_POSTGRES_PRISMA_URL', '_POSTGRES_URL_NON_POOLING', '_DATABASE_URL_UNPOOLED')):
            rank = 2
        else:
            rank = 3
        candidates.append((rank, upper, val))

    if candidates:
        candidates.sort(key=lambda item: (item[0], item[1]))
        return candidates[0][2]

    # Final fallback: discrete libpq/Vercel Postgres env vars (POSTGRES_HOST / PGHOST)
    for prefix in ('POSTGRES_', 'PG'):
        host = (os.environ.get(f'{prefix}HOST') or '').strip()
        user = (os.environ.get(f'{prefix}USER') or '').strip()
        password = (os.environ.get(f'{prefix}PASSWORD') or '').strip()
        dbname = (
            os.environ.get(f'{prefix}DATABASE')
            or os.environ.get(f'{prefix}DB')
            or ''
        ).strip()
        port = (os.environ.get(f'{prefix}PORT') or '5432').strip()
        if host and user and dbname:
            auth = f"{quote(user, safe='')}:{quote(password, safe='')}" if password else quote(user, safe='')
            ssl_q = '?sslmode=require' if is_vercel_runtime() and host not in ('localhost', '127.0.0.1') else ''
            return f"postgresql://{auth}@{host}:{port}/{quote(dbname, safe='')}{ssl_q}"

    return None


def _resolve_db_path() -> str:
    raw_path = os.environ.get('DATABASE_PATH', '').strip()
    if is_vercel_runtime():
        if raw_path and raw_path.startswith('/tmp/'):
            return raw_path
        return '/tmp/academic.db'
    if not raw_path:
        return os.path.join(BASE_DIR, 'instance', 'academic.db')
    if os.path.isabs(raw_path):
        return raw_path
    return os.path.join(BASE_DIR, raw_path)


class Config:
    _DEFAULT_SECRET_KEY = 'uin-semesta-semester-antara-secret-key-2026'
    SECRET_KEY = os.environ.get('SECRET_KEY') or _DEFAULT_SECRET_KEY
    DATABASE_URL = _resolve_db_url()
    DATABASE_PATH = _resolve_db_path()
    HOST = os.environ.get('HOST', '127.0.0.1')
    PORT = int(os.environ.get('PORT', '5000'))
    DEBUG = os.environ.get('FLASK_DEBUG', '0').lower() in ('1', 'true', 'yes')

    if is_vercel_runtime() and SECRET_KEY == _DEFAULT_SECRET_KEY:
        warnings.warn(
            "SECRET_KEY environment variable is not set; using insecure default fallback.",
            RuntimeWarning,
            stacklevel=2,
        )

    # Session hardening for Flask cookies (local & Vercel HTTPS)
    SESSION_COOKIE_HTTPONLY = True
    SESSION_COOKIE_SAMESITE = 'Lax'
    SESSION_COOKIE_SECURE = (
        is_vercel_runtime()
        or os.environ.get('SESSION_COOKIE_SECURE', '0').lower() in ('1', 'true', 'yes')
    )
    PERMANENT_SESSION_LIFETIME = timedelta(hours=8)
