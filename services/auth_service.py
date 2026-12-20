import hmac
from werkzeug.security import check_password_hash

from database import get_db


def verify_password(stored_password: str, plain_password: str) -> bool:
    if not stored_password or plain_password is None:
        return False
    if stored_password.startswith(('scrypt:', 'pbkdf2:')):
        return check_password_hash(stored_password, plain_password)
    return hmac.compare_digest(stored_password, plain_password)


def authenticate_user(nim_nip: str, password: str):
    clean_nim = (nim_nip or '').strip()
    if not clean_nim or not password:
        return None, "NIM / NIP dan password wajib diisi."

    conn = get_db()
    try:
        user = conn.execute(
            '''
            SELECT * FROM users
            WHERE LOWER(TRIM(nim_nip)) = LOWER(?)
               OR (role IN ('dpa', 'dosen', 'prodi', 'keuangan', 'superadmin') AND LOWER(TRIM(username)) = LOWER(?))
            LIMIT 1
            ''',
            (clean_nim, clean_nim),
        ).fetchone()
    finally:
        conn.close()

    if not user or not verify_password(user['password'], password):
        return None, "NIM / NIP / Username atau password salah."

    if user['is_active'] == 0:
        return None, "Akun Anda sedang dinonaktifkan. Hubungi Super Admin."

    return user, None
