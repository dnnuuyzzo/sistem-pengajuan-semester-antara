import json
from flask import Blueprint, flash, redirect, render_template, request, url_for

from routes.decorators import roles_required
from services import (
    expire_invoice,
    get_all_invoices,
    get_config,
    process_expired_invoices,
    reconcile_manual_payment,
    set_config,
    sync_invoices_for_ready_applications,
)

keuangan_bp = Blueprint('keuangan', __name__, url_prefix='/keuangan')


def _get_custom_tariffs() -> list[dict]:
    raw = get_config('custom_rumpun_tariffs', '[]') or '[]'
    try:
        items = json.loads(raw)
        if isinstance(items, list):
            return [
                {'name': str(x.get('name', '')).strip(), 'rate': int(x.get('rate', 0))}
                for x in items
                if str(x.get('name', '')).strip()
            ]
    except (TypeError, ValueError):
        pass
    return []


@keuangan_bp.route('/tarif')
@roles_required('keuangan')
def tarif():
    return render_template(
        'keuangan_tarif.html',
        custom_tariffs=_get_custom_tariffs(),
        active_tab='keuangan_tarif',
    )


@keuangan_bp.route('/tarif/update', methods=['POST'])
@roles_required('keuangan')
def tarif_update():
    raw_reguler = request.form.get('sks_rate', '220000')
    raw_kesehatan = request.form.get('sks_rate_kesehatan', '850000')
    try:
        parsed_reguler = int(raw_reguler)
        parsed_kesehatan = int(raw_kesehatan)
    except (TypeError, ValueError):
        flash("Nominal tarif biaya per SKS harus berupa angka valid.", "danger")
        return redirect(url_for('keuangan.tarif'))

    if parsed_reguler < 0 or parsed_kesehatan < 0:
        flash("Nominal tarif biaya per SKS tidak boleh bernilai negatif.", "danger")
        return redirect(url_for('keuangan.tarif'))

    custom_tariffs = _get_custom_tariffs()
    updated_custom = []
    for idx, item in enumerate(custom_tariffs):
        raw_val = request.form.get(f'custom_rate_{idx}')
        if raw_val is not None:
            try:
                rate_val = int(raw_val)
            except (TypeError, ValueError):
                flash(f"Nominal tarif untuk {item['name']} harus berupa angka valid.", "danger")
                return redirect(url_for('keuangan.tarif'))
            if rate_val < 0:
                flash("Nominal tarif tidak boleh bernilai negatif.", "danger")
                return redirect(url_for('keuangan.tarif'))
            updated_custom.append({'name': item['name'], 'rate': rate_val})
        else:
            updated_custom.append(item)

    set_config('sks_rate', parsed_reguler)
    set_config('sks_rate_kesehatan', parsed_kesehatan)
    set_config('custom_rumpun_tariffs', json.dumps(updated_custom))
    flash("Tarif biaya per SKS berhasil diperbarui.", "success")
    return redirect(url_for('keuangan.tarif'))


@keuangan_bp.route('/tarif/add', methods=['POST'])
@roles_required('keuangan')
def tarif_add():
    name = (request.form.get('rumpun_name') or '').strip()
    raw_rate = request.form.get('rumpun_rate', '0')
    if not name:
        flash("Nama rumpun wajib diisi.", "danger")
        return redirect(url_for('keuangan.tarif'))
    try:
        rate = int(raw_rate)
    except (TypeError, ValueError):
        flash("Nominal tarif harus berupa angka valid.", "danger")
        return redirect(url_for('keuangan.tarif'))
    if rate < 0:
        flash("Nominal tarif tidak boleh bernilai negatif.", "danger")
        return redirect(url_for('keuangan.tarif'))

    custom_tariffs = _get_custom_tariffs()
    custom_tariffs.append({'name': name, 'rate': rate})
    set_config('custom_rumpun_tariffs', json.dumps(custom_tariffs))
    flash(f"Rumpun '{name}' berhasil ditambahkan.", "success")
    return redirect(url_for('keuangan.tarif'))


@keuangan_bp.route('/tarif/delete/<int:idx>', methods=['POST'])
@roles_required('keuangan')
def tarif_delete(idx: int):
    custom_tariffs = _get_custom_tariffs()
    if 0 <= idx < len(custom_tariffs):
        removed = custom_tariffs.pop(idx)
        set_config('custom_rumpun_tariffs', json.dumps(custom_tariffs))
        flash(f"Rumpun '{removed['name']}' dihapus.", "warning")
    return redirect(url_for('keuangan.tarif'))


@keuangan_bp.route('/pembayaran')
@roles_required('keuangan')
def pembayaran():
    invoices = get_all_invoices()
    return render_template('keuangan_pembayaran.html', invoices=invoices, active_tab='keuangan_pembayaran')


@keuangan_bp.route('/sync_va', methods=['POST'])
@roles_required('keuangan')
def sync_va():
    issued_count = sync_invoices_for_ready_applications()
    if issued_count:
        flash(
            f"Berhasil menerbitkan {issued_count} tagihan Virtual Account untuk pengajuan Disetujui DPA pada kelas yang resmi dibuka.",
            "success",
        )
    else:
        flash(
            "Tidak ada tagihan baru yang perlu diterbitkan. Pastikan pendaftaran sudah ditutup dan status kelas telah ditetapkan Dibuka / Dispensasi Buka.",
            "info",
        )
    return redirect(url_for('keuangan.pembayaran'))


@keuangan_bp.route('/rekonsiliasi/<int:invoice_id>', methods=['POST'])
@roles_required('keuangan')
def rekonsiliasi(invoice_id: int):
    ref_no = (request.form.get('ref_no') or '').strip() or 'REF-MANUAL-BANK'
    notes = (request.form.get('notes') or '').strip() or 'Rekonsiliasi Manual'
    success, message = reconcile_manual_payment(invoice_id, ref_no, notes)
    flash(message, 'success' if success else 'danger')
    return redirect(url_for('keuangan.pembayaran'))


@keuangan_bp.route('/check_expired', methods=['POST'])
@roles_required('keuangan')
def check_expired():
    _, message = process_expired_invoices()
    flash(message, 'info')
    return redirect(url_for('keuangan.pembayaran'))


@keuangan_bp.route('/expire/<int:invoice_id>', methods=['POST'])
@roles_required('keuangan')
def mark_expired(invoice_id: int):
    success, message = expire_invoice(invoice_id)
    flash(message, 'warning' if success else 'danger')
    return redirect(url_for('keuangan.pembayaran'))
