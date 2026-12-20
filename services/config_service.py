from datetime import datetime, timedelta, timezone

from database import get_db

WIB_TZ = timezone(timedelta(hours=7))
DATETIME_LOCAL_FMT = '%Y-%m-%dT%H:%M'


def now_wib(now: datetime | None = None) -> datetime:
    """Return current naive datetime in WIB (UTC+7)."""
    if now is None:
        return datetime.now(WIB_TZ).replace(tzinfo=None)
    if now.tzinfo is not None:
        return now.astimezone(WIB_TZ).replace(tzinfo=None)
    return now


def parse_wib_datetime(raw: str | None) -> datetime | None:
    clean = (raw or '').strip()
    if not clean:
        return None
    for fmt in (DATETIME_LOCAL_FMT, '%Y-%m-%d %H:%M', '%Y-%m-%dT%H:%M:%S', '%Y-%m-%d %H:%M:%S'):
        try:
            return datetime.strptime(clean, fmt).replace(second=0, microsecond=0)
        except ValueError:
            continue
    return None


def get_config(key: str, default: str | None = None) -> str | None:
    conn = get_db()
    try:
        row = conn.execute(
            "SELECT value FROM system_config WHERE key = ?",
            (key,),
        ).fetchone()
        return row['value'] if row else default
    finally:
        conn.close()


def get_all_configs() -> dict[str, str]:
    """Return all key-value pairs from system_config in a single query."""
    conn = get_db()
    try:
        rows = conn.execute("SELECT key, value FROM system_config").fetchall()
        return {row['key']: row['value'] for row in rows if row['value'] is not None}
    finally:
        conn.close()


def set_config(key: str, value: object) -> None:
    conn = get_db()
    try:
        conn.execute(
            """
            INSERT INTO system_config (key, value) VALUES (?, ?)
            ON CONFLICT (key) DO UPDATE SET value = excluded.value
            """,
            (key, str(value)),
        )
        conn.commit()
    finally:
        conn.close()


FEATURE_CONFIG_KEYS = {
    'registration': {
        'label': 'Periode Pendaftaran KRS SA',
        'status': 'registration_status',
        'mode': 'period_control_mode',
        'open_at': 'auto_open_at',
        'close_at': 'auto_close_at',
        'processed_for': 'auto_close_processed_for',
        'start_date': 'registration_start',
        'end_date': 'registration_end',
    },
    'proposal': {
        'label': 'Periode Usulan MK Baru',
        'status': 'proposal_status',
        'mode': 'proposal_control_mode',
        'open_at': 'proposal_auto_open_at',
        'close_at': 'proposal_auto_close_at',
        'processed_for': None,
        'start_date': 'proposal_start',
        'end_date': 'proposal_end',
    },
    'payment': {
        'label': 'Masa Pembayaran VA',
        'status': 'payment_status',
        'mode': 'payment_control_mode',
        'open_at': 'payment_auto_open_at',
        'close_at': 'payment_auto_close_at',
        'processed_for': None,
        'start_date': 'payment_start',
        'end_date': 'payment_end',
    },
}


def get_feature_window_state(feature: str, now: datetime | None = None) -> dict[str, str]:
    spec = FEATURE_CONFIG_KEYS[feature]
    keys = [spec['status'], spec['mode'], spec['open_at'], spec['close_at']]
    if spec['processed_for']:
        keys.append(spec['processed_for'])

    placeholders = ', '.join('?' for _ in keys)
    conn = get_db()
    try:
        rows = conn.execute(
            f"SELECT key, value FROM system_config WHERE key IN ({placeholders})",
            tuple(keys),
        ).fetchall()
        cfg = {r['key']: (r['value'] or '') for r in rows}
    finally:
        conn.close()

    status = cfg.get(spec['status']) or 'Buka'
    mode = cfg.get(spec['mode']) or 'manual'
    auto_open_at = cfg.get(spec['open_at']) or ''
    auto_close_at = cfg.get(spec['close_at']) or ''
    processed_for = cfg.get(spec['processed_for'], '') if spec['processed_for'] else ''

    reason = 'open'
    if status != 'Buka':
        if mode == 'auto' and auto_open_at and auto_close_at:
            open_dt = parse_wib_datetime(auto_open_at)
            close_dt = parse_wib_datetime(auto_close_at)
            current_wib = now_wib(now)
            if open_dt and current_wib < open_dt:
                reason = 'not_started'
            elif close_dt and current_wib >= close_dt:
                reason = 'ended'
            else:
                reason = 'manual_closed'
        else:
            reason = 'manual_closed'

    return {
        'feature': feature,
        'label': spec['label'],
        'status': status,
        'mode': mode,
        'auto_open_at': auto_open_at,
        'auto_close_at': auto_close_at,
        'processed_for': processed_for,
        'reason': reason,
    }


def get_period_schedule_state() -> dict[str, str]:
    st = get_feature_window_state('registration')
    return {
        'registration_status': st['status'],
        'period_control_mode': st['mode'],
        'auto_open_at': st['auto_open_at'],
        'auto_close_at': st['auto_close_at'],
        'auto_close_processed_for': st['processed_for'],
    }


def sync_feature_schedule(feature: str, now: datetime | None = None) -> str:
    """Evaluate automatic WIB open/close schedule for a feature and sync its status if mode is 'auto'."""
    spec = FEATURE_CONFIG_KEYS[feature]
    state = get_feature_window_state(feature, now=now)
    current_status = state['status']
    if state['mode'] != 'auto':
        return current_status

    open_dt = parse_wib_datetime(state['auto_open_at'])
    close_dt = parse_wib_datetime(state['auto_close_at'])
    if not open_dt or not close_dt or close_dt <= open_dt:
        return current_status

    current_wib = now_wib(now)
    if open_dt <= current_wib < close_dt:
        if current_status != 'Buka':
            set_config(spec['status'], 'Buka')
        return 'Buka'

    if current_wib < open_dt:
        if current_status != 'Tutup':
            set_config(spec['status'], 'Tutup')
        return 'Tutup'

    # current_wib >= close_dt
    if feature == 'registration':
        if current_status != 'Tutup' or state['processed_for'] != state['auto_close_at']:
            from services.course_service import close_registration_and_mark_classes

            close_registration_and_mark_classes()
            set_config(spec['processed_for'], state['auto_close_at'])
    elif current_status != 'Tutup':
        set_config(spec['status'], 'Tutup')
    return 'Tutup'


def sync_registration_schedule(now: datetime | None = None) -> str:
    return sync_feature_schedule('registration', now=now)


def sync_all_feature_schedules(now: datetime | None = None) -> dict[str, str]:
    cfg = get_all_configs()
    results: dict[str, str] = {}
    for feat in ('registration', 'proposal', 'payment'):
        spec = FEATURE_CONFIG_KEYS[feat]
        if (cfg.get(spec['mode']) or 'manual') == 'auto':
            results[feat] = sync_feature_schedule(feat, now=now)
        else:
            results[feat] = cfg.get(spec['status']) or 'Buka'
    return results


def set_manual_feature_status(feature: str, status: str) -> tuple[int, int] | None:
    """Force-set a feature status ('Buka' or 'Tutup') and clear any active automatic schedule."""
    spec = FEATURE_CONFIG_KEYS[feature]
    set_config(spec['mode'], 'manual')
    set_config(spec['open_at'], '')
    set_config(spec['close_at'], '')
    if spec['processed_for']:
        set_config(spec['processed_for'], '')

    if feature == 'registration' and status == 'Tutup':
        from services.course_service import close_registration_and_mark_classes

        return close_registration_and_mark_classes()

    set_config(spec['status'], 'Tutup' if status == 'Tutup' else 'Buka')
    return None


def set_manual_registration_status(status: str) -> tuple[int, int] | None:
    return set_manual_feature_status('registration', status)


def save_auto_feature_schedule(
    feature: str,
    open_at: str,
    close_at: str,
    now: datetime | None = None,
) -> tuple[bool, str]:
    """Validate and activate automatic WIB open & close schedule for a feature (close_at must be > open_at)."""
    spec = FEATURE_CONFIG_KEYS[feature]
    open_dt = parse_wib_datetime(open_at)
    close_dt = parse_wib_datetime(close_at)
    if not open_dt or not close_dt:
        return False, f"Waktu buka otomatis dan waktu tutup otomatis {spec['label']} (WIB) wajib diisi keduanya."

    if close_dt <= open_dt:
        return (
            False,
            f"Peringatan: Waktu tutup otomatis {spec['label']} harus lebih dari waktu buka otomatis.",
        )

    norm_open = open_dt.strftime(DATETIME_LOCAL_FMT)
    norm_close = close_dt.strftime(DATETIME_LOCAL_FMT)
    set_config(spec['mode'], 'auto')
    set_config(spec['open_at'], norm_open)
    set_config(spec['close_at'], norm_close)
    if spec['processed_for']:
        set_config(spec['processed_for'], '')
    set_config(spec['start_date'], open_dt.strftime('%Y-%m-%d'))
    set_config(spec['end_date'], close_dt.strftime('%Y-%m-%d'))

    effective_status = sync_feature_schedule(feature, now=now)
    return (
        True,
        f"Jadwal otomatis {spec['label']} aktif (Buka: {open_dt.strftime('%d/%m/%Y %H:%M')} WIB, "
        f"Tutup: {close_dt.strftime('%d/%m/%Y %H:%M')} WIB). Status saat ini: {effective_status.upper()}.",
    )


def save_auto_registration_schedule(
    open_at: str,
    close_at: str,
    now: datetime | None = None,
) -> tuple[bool, str]:
    return save_auto_feature_schedule('registration', open_at, close_at, now=now)
