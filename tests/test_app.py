import datetime
import io
import os
import sqlite3
import tempfile
import unittest
from unittest.mock import MagicMock, patch

from flask import render_template

from app import create_app
from config import _resolve_db_path, normalize_database_url
from database import get_db, init_db, translate_placeholders
from services import (
    create_program,
    create_user,
    get_courses_list,
    get_user_by_username,
    submit_course_proposal,
    submit_student_krs,
    sync_invoices_for_ready_applications,
)


class SemesterAntaraPdfWorkflowTestCase(unittest.TestCase):
    def setUp(self):
        self.db_fd, self.db_path = tempfile.mkstemp(suffix='.db')
        self.app = create_app({
            'TESTING': True,
            'DATABASE_URL': None,
            'DATABASE_PATH': self.db_path,
            'SECRET_KEY': 'test-secret-key',
        })
        self.client = self.app.test_client()

    def tearDown(self):
        os.close(self.db_fd)
        for ext in ('', '-wal', '-shm'):
            path = f'{self.db_path}{ext}'
            if os.path.exists(path):
                os.unlink(path)

    def _login(self, nim_nip: str, password: str):
        return self.client.post(
            '/login',
            data={'nim_nip': nim_nip, 'password': password},
            follow_redirects=True,
        )

    def _logout(self):
        return self.client.get('/logout', follow_redirects=True)

    def test_postgres_helpers_and_vercel_tmp_fallback(self):
        from config import _resolve_db_url

        self.assertEqual(
            normalize_database_url('postgres://user:pass@host/db?sslmode=require'),
            'postgresql://user:pass@host/db?sslmode=require',
        )
        self.assertEqual(
            normalize_database_url(
                '"postgres://postgres.abc:secret@pooler.supabase.com:6543/postgres?sslmode=require&supa=base-pooler.x&pgbouncer=true"'
            ),
            'postgresql://postgres.abc:secret@pooler.supabase.com:6543/postgres?sslmode=require',
        )
        self.assertEqual(
            normalize_database_url('postgresql+psycopg://user:pass@host/db?connect_timeout=15&schema=public'),
            'postgresql://user:pass@host/db?connect_timeout=15',
        )
        self.assertIsNone(normalize_database_url('   '))

        with patch.dict(
            os.environ,
            {
                'DATABASE_URL': '',
                'POSTGRES_URL': '',
                'PRISMA_DATABASE_URL': 'prisma+postgres://accelerate.prisma-data.net/?api_key=xyz',
                'SA_CUSTOM_POSTGRES_URL': 'postgres://u:p@ep-test.neon.tech/neondb?sslmode=require&pgbouncer=true',
                'SA_CUSTOM_POSTGRES_URL_NO_SSL': 'postgres://u:p@ep-test.neon.tech/neondb',
            },
            clear=True,
        ):
            self.assertEqual(
                _resolve_db_url(),
                'postgresql://u:p@ep-test.neon.tech/neondb?sslmode=require',
            )

        with patch.dict(
            os.environ,
            {
                'VERCEL': '1',
                'POSTGRES_HOST': 'ep-demo.neon.tech',
                'POSTGRES_USER': 'neondb_owner',
                'POSTGRES_PASSWORD': 'p@ss/word',
                'POSTGRES_DATABASE': 'neondb',
            },
            clear=True,
        ):
            self.assertEqual(
                _resolve_db_url(),
                'postgresql://neondb_owner:p%40ss%2Fword@ep-demo.neon.tech:5432/neondb?sslmode=require',
            )

        sql = "SELECT * FROM users WHERE username = ? AND username LIKE '1251420%' AND note = 'kenapa?'"
        self.assertEqual(
            translate_placeholders(sql),
            "SELECT * FROM users WHERE username = %s AND username LIKE '1251420%%' AND note = 'kenapa?'",
        )

        with patch.dict(os.environ, {'VERCEL': '1', 'DATABASE_PATH': ''}, clear=False):
            self.assertEqual(_resolve_db_path(), '/tmp/academic.db')

    def test_cetak_krs_handles_postgres_datetime_objects(self):
        with self.app.test_request_context('/cetak_krs'):
            html = render_template(
                'mahasiswa_cetak_krs.html',
                student={
                    'nim_nip': '1084729301',
                    'name': 'IHSAN',
                    'prodi': 'Teknik Informatika',
                    'semester': 6,
                    'ipk': 3.75,
                    'dpa_name': 'Anif Hanifa Setianingrum, M.Si.',
                    'dpa_nip': '197904102006042001',
                },
                app={
                    'id': 1,
                    'total_sks': 3,
                    'submitted_at': datetime.datetime(2026, 11, 26, 8, 30, 0),
                    'verified_at': datetime.datetime(2026, 11, 26, 9, 0, 0),
                },
                items=[],
                invoice={'va_number': '8871729301123456', 'bank_name': 'BSI'},
            )
        self.assertIn('Ciputat, 2026-11-26', html)
        self.assertIn('Anif Hanifa Setianingrum, M.Si.', html)

    def test_compat_connection_postgres_mode_translates_queries_and_returning(self):
        from database.connection import CompatConnection

        mock_raw = MagicMock()
        mock_raw.execute.return_value.fetchone.return_value = {'id': 42}
        conn = CompatConnection(mock_raw, backend='postgres')

        inserted_id = conn.insert_returning_id(
            "INSERT INTO krs_applications (student_id, semester_period, total_sks, status) VALUES (?, ?, ?, 'Diajukan')",
            (1, '2026', 3),
        )
        self.assertEqual(inserted_id, 42)
        called_sql = mock_raw.execute.call_args[0][0]
        self.assertIn('%s', called_sql)
        self.assertIn('RETURNING id', called_sql)

    def test_unauthenticated_protection_and_clean_login_page(self):
        with self.client.get('/health') as res_health:
            self.assertEqual(res_health.status_code, 200)
            self.assertEqual(res_health.get_json(), {'status': 'ok'})

        with self.client.get('/login') as res_login:
            self.assertEqual(res_login.status_code, 200)
            self.assertIn(b'Masuk ke Sistem', res_login.data)
            self.assertIn(b'name="nim_nip"', res_login.data)
            self.assertNotIn(b'name="identifier"', res_login.data)
            self.assertIn(b'name="password"', res_login.data)
            # Production-clean login page must NOT expose demo credentials/passwords
            for secret_marker in (
                b'mhs123', b'dpa123', b'dosen123',
                b'prodi123', b'keuangan123', b'superadmin123',
                b'Daftar Akun Demo',
            ):
                self.assertNotIn(secret_marker, res_login.data)

        for static_path, mime_fragment in {
            '/static/css/app.css': 'text/css',
            '/static/js/bootstrap.min.js': 'javascript',
            '/static/img/logo_client.png': 'image/png',
        }.items():
            with self.client.get(static_path) as res_static:
                self.assertEqual(res_static.status_code, 200)
                self.assertIn(mime_fragment, res_static.content_type)

        for protected_path in (
            '/', '/katalog', '/usulan', '/krs', '/tagihan',
            '/dpa', '/dosen',
            '/prodi/periode', '/prodi/usulan',
            '/prodi/katalog', '/prodi/monitoring', '/prodi/rekap',
            '/keuangan/tarif', '/keuangan/pembayaran',
            '/master/mahasiswa', '/master/prodi', '/admin/users',
        ):
            res = self.client.get(protected_path)
            self.assertEqual(res.status_code, 302, f'Expected redirect on {protected_path}')
            self.assertIn('/login', res.headers['Location'])

    def test_login_by_nim_nip_only_wrong_password_and_logout(self):
        res_bad = self._login('1084729301', 'salah')
        self.assertIn(b'NIM / NIP / Username atau password salah', res_bad.data)
        self.assertEqual(self.client.get('/').status_code, 302)

        # Email must NOT work (only NIM / NIP, plus username for staff/dosen/admin roles)
        for rejected_id, pw in (
            ('dpa@uinjkt.ac.id', 'dpa123'),
            ('prodi@uinjkt.ac.id', 'prodi123'),
            ('mahasiswa@uinjkt.ac.id', 'mhs123'),
        ):
            res_rej = self._login(rejected_id, pw)
            self.assertIn(b'NIM / NIP / Username atau password salah', res_rej.data)
            self.assertEqual(self.client.get('/').status_code, 302)

        # DPA, Dosen, Prodi, Keuangan, & Super Admin can login using username
        for staff_username, pw, expected_path in (
            ('dpa1', 'dpa123', '/dpa'),
            ('dosen1', 'dosen123', '/dosen'),
            ('prodi', 'prodi123', '/prodi/monitoring'),
            ('keuangan', 'keuangan123', '/keuangan/pembayaran'),
            ('superadmin', 'superadmin123', '/admin/users'),
        ):
            res_staff = self._login(staff_username, pw)
            self.assertEqual(res_staff.status_code, 200)
            self.assertEqual(self.client.get(expected_path).status_code, 200, f'{staff_username} failed on {expected_path}')
            self._logout()

        # DPA login using NIP still works
        res_dpa = self._login('197904102006042001', 'dpa123')
        self.assertEqual(res_dpa.status_code, 200)
        self.assertIn(b'Dosen Pembimbing Akademik', res_dpa.data)

        res_out = self._logout()
        self.assertIn(b'berhasil logout', res_out.data)
        self.assertEqual(self.client.get('/').status_code, 302)

        res_open = self.client.post(
            '/login',
            data={'nim_nip': '197805122005012001', 'password': 'prodi123', 'next': '//evil.com'},
        )
        self.assertEqual(res_open.status_code, 302)
        self.assertFalse(res_open.headers['Location'].startswith('//evil.com'))

    def test_rbac_menu_and_direct_url_boundaries_for_all_6_roles(self):
        # 1. Mahasiswa
        self._login('1084729301', 'mhs123')
        for allowed in ('/', '/katalog', '/usulan', '/krs', '/tagihan'):
            self.assertEqual(self.client.get(allowed).status_code, 200)
        for forbidden in ('/dpa', '/dosen', '/prodi/monitoring', '/prodi/katalog', '/keuangan/pembayaran', '/master/mahasiswa', '/admin/users'):
            res = self.client.get(forbidden, follow_redirects=True)
            self.assertIn(b'Akses ditolak', res.data, f'Mahasiswa should be blocked from {forbidden}')
        self._logout()

        # 2. DPA (Dosen Pembimbing Akademik)
        self._login('197904102006042001', 'dpa123')
        self.assertEqual(self.client.get('/dpa').status_code, 200)
        for forbidden in ('/krs', '/usulan', '/dosen', '/prodi/monitoring', '/keuangan/pembayaran', '/master/mahasiswa', '/admin/users'):
            res = self.client.get(forbidden, follow_redirects=True)
            self.assertIn(b'Akses ditolak', res.data, f'DPA should be blocked from {forbidden}')
        self._logout()

        # 3. Dosen Pengampu
        self._login('198003152006042002', 'dosen123')
        self.assertEqual(self.client.get('/dosen').status_code, 200)
        for forbidden in ('/krs', '/dpa', '/prodi/monitoring', '/prodi/katalog', '/keuangan/pembayaran', '/admin/users'):
            res = self.client.get(forbidden, follow_redirects=True)
            self.assertIn(b'Akses ditolak', res.data, f'Dosen should be blocked from {forbidden}')
        self._logout()

        # 4. Program Studi / Admin Prodi
        self._login('197805122005012001', 'prodi123')
        for allowed in ('/prodi/periode', '/prodi/usulan', '/prodi/katalog', '/prodi/jadwal_ruang', '/prodi/monitoring', '/prodi/rekap'):
            self.assertEqual(self.client.get(allowed).status_code, 200, f'Prodi failed on {allowed}')
        self.assertEqual(self.client.get('/prodi/pengumuman').status_code, 404)
        prodi_home = self.client.get('/').data.decode('utf-8')
        self.assertNotIn('/prodi/pengumuman', prodi_home)
        for forbidden in ('/krs', '/dpa', '/dosen', '/keuangan/tarif', '/keuangan/pembayaran', '/master/mahasiswa', '/admin/users'):
            res = self.client.get(forbidden, follow_redirects=True)
            self.assertIn(b'Akses ditolak', res.data, f'Prodi should be blocked from {forbidden}')
        self._logout()

        # 5. Bagian Keuangan
        self._login('KEUANGAN-BPK-01', 'keuangan123')
        for allowed in ('/keuangan/tarif', '/keuangan/pembayaran'):
            self.assertEqual(self.client.get(allowed).status_code, 200)
        for forbidden in ('/krs', '/dpa', '/dosen', '/prodi/katalog', '/prodi/monitoring', '/master/mahasiswa', '/admin/users'):
            res = self.client.get(forbidden, follow_redirects=True)
            self.assertIn(b'Akses ditolak', res.data, f'Keuangan should be blocked from {forbidden}')
        self._logout()

        # 6. Super Admin (supports both username 'superadmin' and NIP 'SUPERADMIN-01')
        res_super_user = self._login('superadmin', 'superadmin123')
        self.assertEqual(res_super_user.status_code, 200)
        self.assertEqual(self.client.get('/admin/users').status_code, 200)
        self._logout()

        self._login('SUPERADMIN-01', 'superadmin123')
        for allowed in (
            '/', '/katalog', '/usulan', '/krs', '/dpa', '/dosen',
            '/prodi/periode', '/prodi/usulan', '/prodi/katalog',
            '/prodi/monitoring', '/prodi/rekap',
            '/keuangan/tarif', '/keuangan/pembayaran',
            '/master/mahasiswa', '/master/dosen', '/master/prodi', '/admin/users',
        ):
            self.assertEqual(self.client.get(allowed).status_code, 200, f'Superadmin failed on {allowed}')
        self.assertEqual(self.client.get('/prodi/pengumuman').status_code, 404)
        self._logout()

    def test_seeded_catalog_programs_and_10_quota_ready_classes(self):
        with self.app.app_context():
            ti_courses = get_courses_list(prodi_code='60')
            all_courses = get_courses_list(prodi_code='ALL')
            by_code = {c['code']: c for c in all_courses}

        self.assertEqual(len(ti_courses), 45)
        self.assertGreaterEqual(len(all_courses), 49)
        self.assertEqual(by_code['FST6091108']['approved_count'], 10)
        self.assertEqual(by_code['FST6091103']['approved_count'], 10)

    def test_sk_rektor_686_validation_and_fr06_edit_cancel(self):
        with self.app.app_context():
            courses = get_courses_list(prodi_code='ALL')
            by_code = {c['code']: c for c in courses}
            ihsan = get_user_by_username('1084729301')
            bagas = get_user_by_username('1072918463')  # IPK 2.85 < 3.00

            # Semester < 4 rejected
            create_user('1011223344', 'mhs123', 'MABA SEM 2', '1011223344', 'mahasiswa', 'Teknik Informatika', semester=2, ipk=3.80)
            maba = get_user_by_username('1011223344')
            ok, msg = submit_student_krs(maba['id'], [{'course_id': by_code['FST6091101']['id'], 'jenis_pengambilan': 'Mata Kuliah Baru'}])
            self.assertFalse(ok)
            self.assertIn('Semester 4', msg)

            # Sanksi akademik rejected
            create_user('1011223355', 'mhs123', 'MHS SANKSI', '1011223355', 'mahasiswa', 'Teknik Informatika', semester=6, ipk=3.80, status_sanksi='Sedang Sanksi')
            sanksi = get_user_by_username('1011223355')
            ok, msg = submit_student_krs(sanksi['id'], [{'course_id': by_code['FST6091101']['id'], 'jenis_pengambilan': 'Mata Kuliah Baru'}])
            self.assertFalse(ok)
            self.assertIn('sanksi akademik', msg)

            # Perbaikan on grade A rejected (Auto-Check 1 / Alur Eksepsi 6a.d)
            ok, msg = submit_student_krs(
                ihsan['id'],
                [{'course_id': by_code['UIN6014203']['id'], 'jenis_pengambilan': 'Perbaikan Nilai'}],
            )
            self.assertFalse(ok)
            self.assertIn('C+, C, C-, D, atau E', msg)

            # MK Baru with IPK < 3.00 rejected (Bagas IPK 2.85)
            ok, msg = submit_student_krs(
                bagas['id'],
                [{'course_id': by_code['FST6091102']['id'], 'jenis_pengambilan': 'Mata Kuliah Baru'}],
            )
            self.assertFalse(ok)
            self.assertIn('IPK minimal 3,00', msg)

            # Bagas CAN still take Perbaikan Nilai (grade D in FST6091101)
            ok, msg = submit_student_krs(
                bagas['id'],
                [{'course_id': by_code['FST6091101']['id'], 'jenis_pengambilan': 'Perbaikan Nilai'}],
            )
            self.assertTrue(ok, msg)

        # FR-06: IHSAN submits KRS, modifies choice before closure, then cancels cleanly
        self._login('1084729301', 'mhs123')
        c1 = by_code['FST6091101']['id']
        c2 = by_code['FST6091125']['id']
        res1 = self.client.post('/krs/submit', data={'course_ids': [c1], f'jenis_{c1}': 'Perbaikan Nilai', 'preferred_bank': 'BNI'}, follow_redirects=True)
        self.assertIn(b'berhasil dikirim', res1.data)

        # Modify while still 'Buka' (FR-06)
        res2 = self.client.post('/krs/submit', data={'course_ids': [c1, c2], f'jenis_{c1}': 'Perbaikan Nilai', f'jenis_{c2}': 'Perbaikan Nilai', 'preferred_bank': 'BSI'}, follow_redirects=True)
        self.assertIn(b'berhasil dikirim', res2.data)

        # Cancel while 'Buka' (FR-06)
        res_cancel = self.client.post('/krs/cancel', follow_redirects=True)
        self.assertIn(b'berhasil dibatalkan', res_cancel.data)

    def test_full_pdf_workflow_dpa_prodi_dosen_dispensasi_keuangan_and_expired(self):
        with self.app.app_context():
            courses = get_courses_list(prodi_code='ALL')
            by_code = {c['code']: c for c in courses}
            ihsan = get_user_by_username('1084729301')

        # 1. Mahasiswa submits cross-prodi proposal (AD-01) and submits KRS (6 SKS: FST6091108 >=10, FST6091101 <10)
        self._login('1084729301', 'mhs123')
        res_prop = self.client.post(
            '/usulan',
            data={
                'is_cross_prodi': '1',
                'target_prodi_code': '55',
                'course_code': 'SIS6091999',
                'course_name': 'Big Data Enterprise',
                'sks': '3',
                'semester_target': '5',
                'origin_course_code': 'FST6091912',
                'origin_course_name': 'Data Science',
                'syllabus_summary': 'Spark, Hadoop, data lake architecture 16 pertemuan.',
                'reason': 'Ekuivalensi pilihan peminatan data.',
            },
            follow_redirects=True,
        )
        self.assertIn(b'berhasil dikirim ke Program Studi', res_prop.data)

        c_big = by_code['FST6091108']['id']    # 10 DPA-approved -> >= 10 quota (Senin 08.00)
        c_small = by_code['FST6091106']['id']  # < 10 quota, taught by dosen1 (Kamis 13.00), total 7 SKS
        res_krs = self.client.post(
            '/krs/submit',
            data={
                'course_ids': [c_big, c_small],
                f'jenis_{c_big}': 'Perbaikan Nilai',
                f'jenis_{c_small}': 'Perbaikan Nilai',
                'preferred_bank': 'BSI',
            },
            follow_redirects=True,
        )
        self.assertIn(b'verifikasi Dosen Pembimbing Akademik', res_krs.data)

        with self.app.app_context():
            conn = get_db()
            try:
                app_row = conn.execute("SELECT * FROM krs_applications WHERE student_id = ?", (ihsan['id'],)).fetchone()
                prop_row = conn.execute("SELECT * FROM course_proposals WHERE course_code = 'SIS6091999'").fetchone()
            finally:
                conn.close()
        app_id = app_row['id']
        self._logout()

        # 2. DPA (dpa1) rejects first (BR-04), IHSAN re-submits, then DPA approves WITHOUT creating premature VA (BR-08)!
        self._login('197904102006042001', 'dpa123')
        res_dpa_list = self.client.get('/dpa')
        self.assertIn(b'IHSAN MUBAROK', res_dpa_list.data)
        self.assertIn(b'DANUARDI SAPUTRO', res_dpa_list.data)
        res_reject = self.client.post(f'/dpa/reject/{app_id}', data={'notes': 'Silakan konsultasi SKS terlebih dahulu.'}, follow_redirects=True)
        self.assertIn(b'DITOLAK DPA', res_reject.data)
        self._logout()

        # Mahasiswa revises & resubmits (FR-05)
        self._login('1084729301', 'mhs123')
        self.client.post(
            '/krs/submit',
            data={
                'course_ids': [c_big, c_small],
                f'jenis_{c_big}': 'Perbaikan Nilai',
                f'jenis_{c_small}': 'Perbaikan Nilai',
                'preferred_bank': 'BSI',
            },
            follow_redirects=True,
        )
        self._logout()

        # DPA approves -> BR-08: NO invoice yet because registration is still open & classes not finalized!
        self._login('197904102006042001', 'dpa123')
        res_acc = self.client.post(f'/dpa/approve/{app_id}', follow_redirects=True)
        self.assertIn(b'Disetujui', res_acc.data)
        self.assertIn(b'disetujui. Tagihan VA', res_acc.data)
        with self.app.app_context():
            conn = get_db()
            try:
                inv_early = conn.execute("SELECT * FROM invoices WHERE application_id = ?", (app_id,)).fetchone()
            finally:
                conn.close()
        self.assertIsNone(inv_early, 'BR-08 violated: invoice should NOT exist before registration close & class confirmation!')
        self._logout()

        # 3. Prodi approves proposal, tests UC-PRD-07 Eksepsi 1a lock before closure, then closes registration
        self._login('197805122005012001', 'prodi123')
        with self.app.app_context():
            dosen1 = get_user_by_username('dosen1')
        res_rev_prop = self.client.post(
            f"/prodi/usulan/review/{prop_row['id']}",
            data={'decision': 'approve', 'publish_to_catalog': '1', 'lecturer_id': dosen1['id'], 'admin_notes': 'Ekuivalen disetujui'},
            follow_redirects=True,
        )
        self.assertIn(b'diterbitkan ke Katalog Resmi', res_rev_prop.data)

        # Close registration (Auto-Check 3) -> < 10 becomes 'Dibuka' by default (can be adjusted in Monitoring)
        res_tutup = self.client.post('/prodi/tutup', follow_redirects=True)
        self.assertIn(b'resmi DITUTUP', res_tutup.data)

        # Open regular >= 10 class FST6091108 -> 'Dibuka'
        res_open_big = self.client.post(f'/prodi/status/{c_big}', data={'status': 'Dibuka'}, follow_redirects=True)
        self.assertIn(b'berhasil ditetapkan menjadi: Dibuka', res_open_big.data)

        # Request dispensation for small class FST6091106 (< 10) -> sent to lecturer dashboard
        res_req_disp = self.client.post(f'/prodi/dispensasi/request/{c_small}', follow_redirects=True)
        self.assertIn(b'dikirim ke dasbor Dosen Pengampu', res_req_disp.data)
        self._logout()

        # 4. Dosen Pengampu confirms FR-10 regular class (TIF3104) & FR-11 dispensation (FST6091106)
        self._login('198003152006042002', 'dosen123')
        self.client.post(f"/dosen/confirm/{by_code['TIF3104']['id']}", data={'agreed': '1'}, follow_redirects=True)
        res_disp_acc = self.client.post(f'/dosen/dispensasi/{c_small}', data={'agreed': '1'}, follow_redirects=True)
        self.assertIn(b'BERSEDIA MENGAJAR KELAS DISPENSASI', res_disp_acc.data)
        self._logout()

        # 5. Prodi finalizes Dispensasi Buka -> BR-08 immediately issues VA for IHSAN (7 SKS * 220000 = 1.540.000, BSI)!
        self._login('197805122005012001', 'prodi123')
        res_disp_open = self.client.post(f'/prodi/status/{c_small}', data={'status': 'Dispensasi Buka'}, follow_redirects=True)
        self.assertIn(b'Dispensasi Buka', res_disp_open.data)

        with self.app.app_context():
            conn = get_db()
            try:
                inv = conn.execute("SELECT * FROM invoices WHERE application_id = ?", (app_id,)).fetchone()
            finally:
                conn.close()
        self.assertIsNotNone(inv)
        self.assertEqual(inv['bank_name'], 'BSI')
        self.assertEqual(inv['amount'], 7 * 220000)
        self._logout()

        # 6. Bagian Keuangan reconciles payment to Lunas (Auto-Check 4)
        self._login('KEUANGAN-BPK-01', 'keuangan123')
        res_pay = self.client.post(
            f"/keuangan/rekonsiliasi/{inv['id']}",
            data={'ref_no': 'BSI-REF-2026-01', 'notes': 'Lunas test'},
            follow_redirects=True,
        )
        self.assertIn(b'DIREKONSILIASI LUNAS', res_pay.data)

        # Also open FST6091103 & test BR-10 Expired on one of the 10 seeded approved students
        self._logout()
        self._login('197805122005012001', 'prodi123')
        c_sbd = by_code['FST6091103']['id']
        self.client.post(f'/prodi/status/{c_sbd}', data={'status': 'Dibuka'}, follow_redirects=True)
        self._logout()

        self._login('KEUANGAN-BPK-01', 'keuangan123')
        self.client.post('/keuangan/sync_va', follow_redirects=True)
        with self.app.app_context():
            stu1 = get_user_by_username('1051900001')
            conn = get_db()
            try:
                stu1_inv = conn.execute("SELECT * FROM invoices WHERE student_id = ?", (stu1['id'],)).fetchone()
            finally:
                conn.close()
        self.assertIsNotNone(stu1_inv)
        res_exp = self.client.post(f"/keuangan/expire/{stu1_inv['id']}", follow_redirects=True)
        self.assertIn(b'EXPIRED', res_exp.data)
        self._logout()

        # 7. Dosen Pengampu now sees IHSAN as official paid participant (FR-12)
        self._login('198003152006042002', 'dosen123')
        dosen_html = self.client.get(f'/dosen/peserta/{c_big}').data.decode('utf-8')
        self.assertIn('IHSAN MUBAROK', dosen_html)
        self._logout()

        # 8. Mahasiswa prints Official KRS showing dynamic DPA signature!
        self._login('1084729301', 'mhs123')
        res_print = self.client.get('/cetak_krs')
        self.assertEqual(res_print.status_code, 200)
        self.assertIn(b'KARTU RENCANA STUDI (KRS) &mdash; SEMESTER ANTARA', res_print.data)
        self.assertIn(b'Anif Hanifa Setianingrum, M.Si.', res_print.data)

    def test_ilmu_kesehatan_rate_and_superadmin_master_crud(self):
        with self.app.app_context():
            create_user('1070000001', 'mhs123', 'MHS KEDOKTERAN', '1070000001', 'mahasiswa', 'Pendidikan Dokter', prodi_code='70', ipk=3.60, semester=6)
            med_stu = get_user_by_username('1070000001')
            med_course = [c for c in get_courses_list(prodi_code='70')][0]
            ok, msg = submit_student_krs(med_stu['id'], [{'course_id': med_course['id'], 'jenis_pengambilan': 'Mata Kuliah Baru'}])
            self.assertTrue(ok, msg)

        self._login('197904102006042001', 'dpa123')
        with self.app.app_context():
            conn = get_db()
            try:
                med_app = conn.execute("SELECT id FROM krs_applications WHERE student_id = ?", (med_stu['id'],)).fetchone()
            finally:
                conn.close()
        self.client.post(f"/dpa/approve/{med_app['id']}", follow_redirects=True)
        self._logout()

        self._login('197805122005012001', 'prodi123')
        self.client.post('/prodi/tutup', follow_redirects=True)
        self._logout()

        self._login('198003152006042002', 'dosen123')
        # Set lecturer_id temporarily not needed if prodi requests after assigning, test dispensasi via superadmin
        self._logout()

        self._login('SUPERADMIN-01', 'superadmin123')
        self.client.post(f"/dosen/dispensasi/{med_course['id']}", data={'agreed': '1'}, follow_redirects=True)
        self.client.post(f"/prodi/status/{med_course['id']}", data={'status': 'Dispensasi Buka'}, follow_redirects=True)
        with self.app.app_context():
            sync_invoices_for_ready_applications()
            conn = get_db()
            try:
                med_inv = conn.execute("SELECT * FROM invoices WHERE application_id = ?", (med_app['id'],)).fetchone()
            finally:
                conn.close()
        self.assertIsNotNone(med_inv)
        self.assertEqual(med_inv['amount'], 3 * 850000)

        # Super Admin manages master prodi & grades
        res_prodi = self.client.post(
            '/master/prodi/add',
            data={'code': '81', 'name': 'Farmasi', 'faculty': 'FIKES', 'rumpun_ilmu': 'Ilmu Kesehatan', 'status_buka_sa': 'Menyelenggarakan'},
            follow_redirects=True,
        )
        self.assertIn(b'berhasil ditambahkan', res_prodi.data)

    def test_legacy_db_upgrades_to_6_roles_and_pdf_schema(self):
        legacy_fd, legacy_path = tempfile.mkstemp(suffix='.db')
        os.close(legacy_fd)
        try:
            raw = sqlite3.connect(legacy_path)
            raw.execute('''
            CREATE TABLE users (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                username TEXT UNIQUE NOT NULL,
                password TEXT NOT NULL,
                name TEXT NOT NULL,
                nim_nip TEXT NOT NULL,
                role TEXT NOT NULL,
                prodi TEXT NOT NULL,
                ipk REAL DEFAULT 0.0,
                semester INTEGER DEFAULT 1,
                dpa_id INTEGER,
                avatar TEXT
            )
            ''')
            raw.execute('''
            INSERT INTO users (username, password, name, nim_nip, role, prodi, ipk, semester)
            VALUES ('1251420999', '123456', 'IHSAN MUBAROK', '1251420999', 'mahasiswa', 'TI', 3.75, 6)
            ''')
            raw.commit()
            raw.close()

            init_db(db_path=legacy_path, database_url=None)
            legacy_app = create_app({'TESTING': True, 'DATABASE_URL': None, 'DATABASE_PATH': legacy_path, 'SECRET_KEY': 'k'})
            client = legacy_app.test_client()
            for nim_nip, pw, marker in (
                ('197904102006042001', 'dpa123', b'Dosen Pembimbing Akademik'),
                ('197805122005012001', 'prodi123', b'Program Studi'),
                ('KEUANGAN-BPK-01', 'keuangan123', b'Bagian Keuangan'),
                ('1084729301', 'mhs123', b'IHSAN MUBAROK'),
            ):
                res = client.post('/login', data={'nim_nip': nim_nip, 'password': pw}, follow_redirects=True)
                self.assertIn(marker, res.data)
                client.get('/logout')
        finally:
            for ext in ('', '-wal', '-shm'):
                p = f'{legacy_path}{ext}'
                if os.path.exists(p):
                    os.unlink(p)

    def test_no_popout_announcements_spec_codes_or_siap_badge_on_ui(self):
        import re

        self._login('1084729301', 'mhs123')
        for path in ('/', '/krs', '/katalog', '/usulan', '/tagihan'):
            html = self.client.get(path).data.decode('utf-8')
            self.assertNotIn('id="saRulesModal"', html, f'Popout modal leaked on {path}')
            self.assertNotIn('Lihat Aturan SA', html, f'Aturan button leaked on {path}')
            self.assertIsNone(
                re.search(r'\b(?:FR|NFR|UC|BR|SD|AD)-\d+|Auto-Check\b', html),
                f'Spec code leaked on {path}',
            )
        home_html = self.client.get('/').data.decode('utf-8')
        self.assertNotIn('Pengumuman Resmi Program Studi', home_html)
        self.assertNotIn('> Siap<', home_html)
        self.assertNotIn('</i> Siap</span>', home_html)
        self._logout()

        for nim_nip, pw in (
            ('197904102006042001', 'dpa123'),
            ('198003152006042002', 'dosen123'),
            ('197805122005012001', 'prodi123'),
            ('KEUANGAN-BPK-01', 'keuangan123'),
            ('SUPERADMIN-01', 'superadmin123'),
        ):
            self._login(nim_nip, pw)
            html = self.client.get('/').data.decode('utf-8')
            self.assertNotIn('id="saRulesModal"', html, f'Modal leaked to {nim_nip}')
            self.assertIsNone(
                re.search(r'\b(?:FR|NFR|UC|BR|SD|AD)-\d+|Auto-Check\b', html),
                f'Spec code leaked to {nim_nip}',
            )
            self._logout()

    def test_mahasiswa_home_shows_filtered_catalog_instead_of_module_table(self):
        self._login('1084729301', 'mhs123')
        home_res = self.client.get('/')
        self.assertEqual(home_res.status_code, 200)
        home_html = home_res.data.decode('utf-8')
        self.assertNotIn('Pengumuman Resmi Program Studi', home_html)
        self.assertIn('Informasi Matakuliah Ditawarkan', home_html)
        self.assertIn('Paket Semester 1', home_html)
        self.assertNotIn('Daftar Modul &amp; Layanan Tersedia', home_html)
        self.assertNotIn('Daftar Modul & Layanan Tersedia', home_html)

        # Real Prodi filter works: prodi=55 shows Sistem Informasi cross-prodi course
        filtered_html = self.client.get('/?prodi=55').data.decode('utf-8')
        self.assertRegex(filtered_html, r'<option[^>]*value="55"[^>]*selected')
        self.assertIn('SIS6091103', filtered_html)
        self.assertNotIn('FST6091101', filtered_html)
        self._logout()

        for nim_nip, password in [
            ('197904102006042001', 'dpa123'),
            ('198003152006042002', 'dosen123'),
            ('197805122005012001', 'prodi123'),
            ('KEUANGAN-BPK-01', 'keuangan123'),
            ('SUPERADMIN-01', 'superadmin123'),
        ]:
            self._login(nim_nip, password)
            role_home = self.client.get('/').data.decode('utf-8')
            self.assertIn('Daftar Modul', role_home, f'Module table missing for {nim_nip}')
            self.assertNotIn('Informasi Matakuliah Ditawarkan', role_home)
            self._logout()

    def test_post_sa_lecturer_grading_and_student_assessment_results_sheet(self):
        from services import convert_score_to_grade, get_lecturer_official_roster

        # 1. Verify conversion scale (80-100 = A, 70-74 = B, etc.)
        self.assertEqual(convert_score_to_grade(88)[0::2], ('A', 'Lulus'))
        self.assertEqual(convert_score_to_grade(80)[0::2], ('A', 'Lulus'))
        self.assertEqual(convert_score_to_grade(76)[0::2], ('B+', 'Lulus'))
        self.assertEqual(convert_score_to_grade(72)[0::2], ('B', 'Lulus'))
        self.assertEqual(convert_score_to_grade(67)[0::2], ('B-', 'Lulus'))
        self.assertEqual(convert_score_to_grade(62)[0::2], ('C+', 'Lulus'))
        self.assertEqual(convert_score_to_grade(56)[0::2], ('C', 'Lulus'))
        self.assertEqual(convert_score_to_grade(52)[0::2], ('C-', 'Tidak Lulus'))
        self.assertEqual(convert_score_to_grade(45)[0::2], ('D', 'Tidak Lulus'))
        self.assertEqual(convert_score_to_grade(25)[0::2], ('E', 'Tidak Lulus'))

        # 2. RBAC: Mahasiswa cannot open /dosen/penilaian
        self._login('1065829174', 'mhs123')
        res_mhs_forbid = self.client.get('/dosen/penilaian')
        self.assertEqual(res_mhs_forbid.status_code, 302)
        self._logout()

        # 3. Dosen Pengampu (dosen1) grades seeded official paid student REVAND (FST6091501) -> Lulus (A)
        self._login('198003152006042002', 'dosen123')
        res_sheet = self.client.get('/dosen/penilaian')
        self.assertEqual(res_sheet.status_code, 200)
        sheet_html = res_sheet.data.decode('utf-8')
        self.assertIn('REVAND RADITIYA D', sheet_html)
        self.assertIn('FST6091501', sheet_html)

        with self.app.app_context():
            dosen1 = get_user_by_username('dosen1')
            roster = get_lecturer_official_roster(dosen1['id'])
        revand_item = next(r for r in roster if r['nim_nip'] == '1065829174' and r['course_code'] == 'FST6091501')

        # 3b. Verify /dosen/penilaian does NOT expose manual decision dropdown & ignores manual override
        penilaian_html = self.client.get('/dosen/penilaian').data.decode('utf-8')
        self.assertNotIn('name="decision"', penilaian_html)

        res_override_ignored = self.client.post(
            f"/dosen/penilaian/simpan/{revand_item['item_id']}",
            data={
                'numeric_score': '100',
                'decision': 'Tidak Lulus',
                'grade_notes': 'Uji abai override manual.',
            },
            follow_redirects=True,
        )
        self.assertEqual(res_override_ignored.status_code, 200)
        self.assertIn(b'berhasil dikirim: 100 (A', res_override_ignored.data)
        self.assertIn(b'Lulus', res_override_ignored.data)

        res_pass = self.client.post(
            f"/dosen/penilaian/simpan/{revand_item['item_id']}",
            data={
                'numeric_score': '86',
                'grade_notes': 'Hadir lengkap 16 pertemuan & lulus UAS.',
            },
            follow_redirects=True,
        )
        self.assertEqual(res_pass.status_code, 200)
        self.assertIn(b'berhasil dikirim: 86 (A', res_pass.data)
        self.assertIn(b'Lulus', res_pass.data)
        self._logout()

        # 4. REVAND opens /hasil_penilaian and sees grade A (86.0) + semester roll-down/roll-up catalog
        self._login('1065829174', 'mhs123')
        res_mhs_val = self.client.get('/hasil_penilaian')
        self.assertEqual(res_mhs_val.status_code, 200)
        val_html = res_mhs_val.data.decode('utf-8')
        self.assertIn('Lembar Hasil Penilaian', val_html)
        self.assertIn('Paket Semester 5', val_html)
        self.assertIn('FST6091501', val_html)
        self.assertIn('86.0', val_html)
        self.assertIn('Lulus (Nilai SA)', val_html)
        self.assertIn('Hadir lengkap 16 pertemuan &amp; lulus UAS.', val_html)
        self._logout()

        # 5. Failing numeric score (< 55) automatically produces Tidak Lulus (D)
        self._login('198003152006042002', 'dosen123')
        res_fail = self.client.post(
            f"/dosen/penilaian/simpan/{revand_item['item_id']}",
            data={
                'numeric_score': '42',
                'grade_notes': 'Terkendala kehadiran kurang dari 75% dan tidak ikut UAS.',
            },
            follow_redirects=True,
        )
        self.assertEqual(res_fail.status_code, 200)
        self.assertIn(b'Tidak Lulus', res_fail.data)
        self._logout()

        self._login('1065829174', 'mhs123')
        fail_html = self.client.get('/hasil_penilaian').data.decode('utf-8')
        self.assertIn('42.0', fail_html)
        self.assertIn('Tidak Lulus (Nilai SA)', fail_html)
        self.assertIn('Terkendala kehadiran kurang dari 75%', fail_html)
        self._logout()

    def test_closed_sa_blocks_student_krs_and_shows_warning_banner_with_catalog_only(self):
        # 1. Mahasiswa cannot close registration directly
        self._login('1084729301', 'mhs123')
        res_mhs_close = self.client.post('/prodi/tutup')
        self.assertEqual(res_mhs_close.status_code, 302)
        self._logout()

        # 2. Prodi closes registration
        self._login('197805122005012001', 'prodi123')
        res_tutup = self.client.post('/prodi/tutup', follow_redirects=True)
        self.assertIn(b'resmi DITUTUP', res_tutup.data)
        self._logout()

        # 3. Mahasiswa visiting / sees exact warning box above offered courses, no KRS link/button
        self._login('1084729301', 'mhs123')
        home_html = self.client.get('/').data.decode('utf-8')
        self.assertIn('id="closedKrsWarningBox"', home_html)
        self.assertIn('PERINGATAN', home_html)
        self.assertIn('Bukan Periode Mengisi KRS Semester Antara.', home_html)
        self.assertIn('Informasi Matakuliah Ditawarkan', home_html)
        self.assertNotIn('ISI KRS', home_html)
        self.assertNotIn('Selamat Datang,', home_html)
        self.assertNotIn('href="/krs"', home_html)
        self.assertNotIn('href="/usulan"', home_html)

        # Warning box must appear right above the catalog section
        self.assertLess(home_html.index('id="closedKrsWarningBox"'), home_html.index('Informasi Matakuliah Ditawarkan'))

        # 4. Direct access to /krs, /krs/submit, /usulan is blocked & redirected to /
        for blocked_get in ('/krs', '/usulan'):
            res_blk = self.client.get(blocked_get)
            self.assertEqual(res_blk.status_code, 302, f'Expected redirect on {blocked_get} when closed')
            self.assertTrue(res_blk.headers['Location'].endswith('/'))

        res_blk_post = self.client.post('/krs/submit', data={'course_ids': [1]})
        self.assertEqual(res_blk_post.status_code, 302)
        self.assertTrue(res_blk_post.headers['Location'].endswith('/'))

        # 5. Mahasiswa can STILL view /hasil_penilaian, /katalog, and /tagihan when closed
        for still_ok in ('/hasil_penilaian', '/katalog', '/tagihan'):
            self.assertEqual(self.client.get(still_ok).status_code, 200)
        self._logout()

        # 6. Non-student roles (Prodi, Dosen, Superadmin) remain unaffected
        self._login('197805122005012001', 'prodi123')
        self.assertEqual(self.client.get('/prodi/monitoring').status_code, 200)
        self._logout()
        self._login('198003152006042002', 'dosen123')
        self.assertEqual(self.client.get('/dosen/penilaian').status_code, 200)
        self._logout()

    def test_four_student_demo_types_and_sem1_to_5_grades(self):
        from services import get_student_assessment_results

        # 1. Public /login does not leak student demo NIMs or passwords
        login_html = self.client.get('/login').data.decode('utf-8')
        for nim in ('1084729301', '1093847152', '1072918463', '1065829174'):
            self.assertNotIn(nim, login_html)

        # 2. Each of the 4 students has all 43 TI courses in Sem 1-5 graded (mixing above B & below B) and Sem 6 empty
        signatures = set()
        for nim in ('1084729301', '1093847152', '1072918463', '1065829174'):
            with self.app.app_context():
                stu = get_user_by_username(nim)
                res = get_student_assessment_results(stu['id'], prodi_code='60')
            for sem in range(1, 6):
                sem_courses = res['grouped_courses'][sem]
                self.assertGreater(len(sem_courses), 0)
                for c in sem_courses:
                    self.assertIsNotNone(c['final_grade'], f'{nim} missing letter grade on {c["code"]} (sem {sem})')
                    self.assertIsNotNone(c['numeric_score'], f'{nim} missing numeric score on {c["code"]} (sem {sem})')
            # Semester 6 remains not yet taken
            for c6 in res['grouped_courses'][6]:
                self.assertIsNone(c6['final_grade'], f'{nim} should not have pre-filled sem 6 grade on {c6["code"]}')

            self.assertGreater(res['summary']['above_b_count'], 0, f'{nim} should have grades >= B')
            self.assertGreater(res['summary']['below_b_count'], 0, f'{nim} should have grades < B')
            self.assertEqual(res['summary']['total_graded_courses'], 43)

            sig = tuple(
                (c['code'], c['final_grade'])
                for sem in range(1, 6)
                for c in res['grouped_courses'][sem]
            )
            signatures.add(sig)

            # Confirm each student can log in and open /hasil_penilaian cleanly
            self._login(nim, 'mhs123')
            r_page = self.client.get('/hasil_penilaian')
            self.assertEqual(r_page.status_code, 200)
            r_html = r_page.data.decode('utf-8')
            self.assertIn('Paket Semester 1', r_html)
            self.assertNotIn('Terisi Nilai', r_html)
            self.assertNotIn('grade-pill', r_html)
            self._logout()

        # All 4 student accounts must have distinct randomized grade profiles
        self.assertEqual(len(signatures), 4)

    def test_profile_avatar_default_empty_per_user_isolation_and_upload_delete(self):
        # Minimal valid 1x1 PNG & GIF binaries
        sample_png = (
            b'\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01'
            b'\x08\x06\x00\x00\x00\x1f\x15c4\x00\x00\x00\nIDATx\x9cc\x00\x01\x00\x00'
            b'\x05\x00\x01\r\n-\xb4\x00\x00\x00\x00IEND\xaeB`\x82'
        )
        sample_gif = b'GIF89a\x01\x00\x01\x00\x80\x00\x00\x00\x00\x00\xff\xff\xff!\xf9\x04\x01\x00\x00\x00\x00,\x00\x00\x00\x00\x01\x00\x01\x00\x00\x02\x02D\x01\x00;'

        # 1. All seeded users start with avatar=None (default empty)
        with self.app.app_context():
            ihsan = get_user_by_username('1084729301')
            danu = get_user_by_username('1093847152')
            dpa = get_user_by_username('dpa1')
            self.assertIsNone(ihsan['avatar'])
            self.assertIsNone(danu['avatar'])
            self.assertIsNone(dpa['avatar'])

        # 2. Student 1 logs in: navbar & /profil show empty placeholder, never 25110120414.png
        self._login('1084729301', 'mhs123')
        prof_html = self.client.get('/profil').data.decode('utf-8')
        self.assertIn('Belum ada foto profil (default kosong)', prof_html)
        self.assertIn('avatar-placeholder', prof_html)
        self.assertNotIn('25110120414.png', prof_html)
        self.assertEqual(self.client.get(f"/profil/foto/{ihsan['id']}").status_code, 404)

        # Reject invalid SVG / non-raster upload
        res_bad = self.client.post(
            '/profil/foto',
            data={'avatar': (io.BytesIO(b'<svg></svg>'), 'evil.svg')},
            content_type='multipart/form-data',
            follow_redirects=True,
        )
        self.assertIn(b'Format foto tidak didukung', res_bad.data)

        # Upload PNG for Student 1
        res_up1 = self.client.post(
            '/profil/foto',
            data={'avatar': (io.BytesIO(sample_png), 'ihsan.png')},
            content_type='multipart/form-data',
            follow_redirects=True,
        )
        self.assertIn(b'berhasil diperbarui', res_up1.data)
        self.assertIn(f"/profil/foto/{ihsan['id']}", res_up1.data.decode('utf-8'))

        img1 = self.client.get(f"/profil/foto/{ihsan['id']}")
        self.assertEqual(img1.status_code, 200)
        self.assertEqual(img1.mimetype, 'image/png')
        self.assertEqual(img1.data, sample_png)
        self._logout()

        # 3. Student 2 logs in: STILL empty default! Uploading GIF does not overwrite Student 1
        self._login('1093847152', 'mhs123')
        prof2_html = self.client.get('/profil').data.decode('utf-8')
        self.assertIn('Belum ada foto profil (default kosong)', prof2_html)
        self.assertEqual(self.client.get(f"/profil/foto/{danu['id']}").status_code, 404)

        self.client.post(
            '/profil/foto',
            data={'avatar': (io.BytesIO(sample_gif), 'danu.gif')},
            content_type='multipart/form-data',
            follow_redirects=True,
        )
        img2 = self.client.get(f"/profil/foto/{danu['id']}")
        self.assertEqual(img2.status_code, 200)
        self.assertEqual(img2.mimetype, 'image/gif')
        self.assertEqual(img2.data, sample_gif)

        # Student 1's photo remains unchanged (PNG)
        img1_check = self.client.get(f"/profil/foto/{ihsan['id']}")
        self.assertEqual(img1_check.mimetype, 'image/png')
        self.assertEqual(img1_check.data, sample_png)
        self._logout()

        # 4. Student 1 deletes own photo -> resets to empty without affecting Student 2
        self._login('1084729301', 'mhs123')
        res_del = self.client.post('/profil/foto/hapus', follow_redirects=True)
        self.assertIn(b'berhasil dikosongkan', res_del.data)
        self.assertIn('Belum ada foto profil (default kosong)', res_del.data.decode('utf-8'))
        self.assertEqual(self.client.get(f"/profil/foto/{ihsan['id']}").status_code, 404)
        self.assertEqual(self.client.get(f"/profil/foto/{danu['id']}").status_code, 200)
        self._logout()

    def test_admin_users_add_keuangan_superadmin_only_and_auto_unit(self):
        self._login('superadmin', 'superadmin123')

        # Page displays all users in the table, and Add modal supports all valid roles + prodi_code without username field
        res_page = self.client.get('/admin/users')
        self.assertEqual(res_page.status_code, 200)
        html = res_page.data.decode('utf-8')
        self.assertIn('IHSAN MUBAROK', html)  # Mahasiswa still visible in RBAC table
        add_modal_html = html.split('id="addUserModal"', 1)[1]
        self.assertIn('name="prodi_code"', add_modal_html)
        self.assertNotIn('name="username"', add_modal_html)
        self.assertIn('value="keuangan"', add_modal_html)
        self.assertIn('value="superadmin"', add_modal_html)
        self.assertIn('value="mahasiswa"', add_modal_html)
        self.assertIn('value="dosen"', add_modal_html)

        # Reject invalid roles via POST /admin/users/add
        res_rej = self.client.post(
            '/admin/users/add',
            data={
                'nim_nip': 'blocked_invalid',
                'name': 'Blocked Account',
                'email': 'invalid@uinjkt.ac.id',
                'password': 'secret123',
                'role': 'invalid_role',
            },
            follow_redirects=True,
        )
        self.assertIn(b'Peran pengguna tidak valid', res_rej.data)
        with self.app.app_context():
            self.assertIsNone(get_user_by_username('blocked_invalid'))

        # Create Bagian Keuangan account -> auto-unit 'Biro Perencanaan & Keuangan' & can login by username
        res_keu = self.client.post(
            '/admin/users/add',
            data={
                'nim_nip': 'keuangan2',
                'name': 'Staf Keuangan Baru',
                'email': 'keuangan2@uinjkt.ac.id',
                'password': 'keu2password',
                'role': 'keuangan',
            },
            follow_redirects=True,
        )
        self.assertIn(b'berhasil ditambahkan', res_keu.data)
        with self.app.app_context():
            keu2 = get_user_by_username('keuangan2')
            self.assertIsNotNone(keu2)
            self.assertEqual(keu2['nim_nip'], 'keuangan2')
            self.assertEqual(keu2['role'], 'keuangan')
            self.assertEqual(keu2['prodi'], 'Biro Perencanaan & Keuangan')

        # Create Super Admin account -> auto-unit 'Universitas'
        res_sa = self.client.post(
            '/admin/users/add',
            data={
                'nim_nip': 'superadmin2',
                'name': 'Admin Sistem Cadangan',
                'email': 'superadmin2@uinjkt.ac.id',
                'password': 'sa2password',
                'role': 'superadmin',
            },
            follow_redirects=True,
        )
        self.assertIn(b'berhasil ditambahkan', res_sa.data)
        with self.app.app_context():
            sa2 = get_user_by_username('superadmin2')
            self.assertIsNotNone(sa2)
            self.assertEqual(sa2['nim_nip'], 'superadmin2')
            self.assertEqual(sa2['role'], 'superadmin')
            self.assertEqual(sa2['prodi'], 'Universitas')

        # Edit Keuangan account without sending prodi -> unit stays auto-assigned
        res_edit = self.client.post(
            f"/admin/users/edit/{keu2['id']}",
            data={
                'name': 'Staf Keuangan Senior',
                'nim_nip': 'keuangan2',
                'email': 'keuangan2@uinjkt.ac.id',
                'role': 'keuangan',
                'is_active': '1',
            },
            follow_redirects=True,
        )
        self.assertIn(b'berhasil diperbarui', res_edit.data)
        with self.app.app_context():
            keu2_after = get_user_by_username('keuangan2')
            self.assertEqual(keu2_after['name'], 'Staf Keuangan Senior')
            self.assertEqual(keu2_after['prodi'], 'Biro Perencanaan & Keuangan')

        self._logout()

        # Verify newly created Keuangan account can login and access /keuangan/pembayaran
        res_login_keu2 = self._login('keuangan2', 'keu2password')
        self.assertEqual(res_login_keu2.status_code, 200)
        self.assertEqual(self.client.get('/keuangan/pembayaran').status_code, 200)
        self._logout()

    def test_prodi_periode_force_auto_schedule_and_rekap_peserta(self):
        from services import (
            get_period_schedule_state,
            save_auto_registration_schedule,
            sync_registration_schedule,
        )

        self._login('prodi', 'prodi123')

        # 1. Rekap Peserta renamed & no longer contains /prodi/tutup or /prodi/buka buttons
        rekap_html = self.client.get('/prodi/rekap').data.decode('utf-8')
        self.assertIn('Rekap Peserta', rekap_html)
        self.assertNotIn('Penutupan &amp; Rekap Peserta', rekap_html)
        self.assertNotIn('action="/prodi/tutup"', rekap_html)
        self.assertNotIn('action="/prodi/buka"', rekap_html)

        # 2. Pengaturan Periode hosts Force buttons & Auto WIB schedule form (no duplicate radio buttons)
        periode_html = self.client.get('/prodi/periode').data.decode('utf-8')
        self.assertIn('action="/prodi/tutup"', periode_html)
        self.assertIn('action="/prodi/buka"', periode_html)
        self.assertIn('action="/prodi/periode/schedule"', periode_html)
        self.assertNotIn('name="registration_status"', periode_html)

        # 3. Validation rejects auto_close_at <= auto_open_at with warning
        for bad_open, bad_close in (
            ('2026-07-10T10:00', '2026-07-10T09:00'),
            ('2026-07-10T10:00', '2026-07-10T10:00'),
        ):
            res_bad = self.client.post(
                '/prodi/periode/schedule',
                data={'auto_open_at': bad_open, 'auto_close_at': bad_close},
                follow_redirects=True,
            )
            self.assertIn(b'Waktu tutup otomatis harus lebih dari waktu buka otomatis', res_bad.data)

        # 4. Automatic WIB schedule transitions: before open (Tutup) -> in window (Buka) -> after close (Tutup + mark classes)
        with self.app.app_context():
            ok, msg = save_auto_registration_schedule(
                '2026-07-01T08:00',
                '2026-07-01T17:00',
                now=datetime.datetime(2026, 7, 1, 7, 30),
            )
            self.assertTrue(ok, msg)
            self.assertEqual(get_period_schedule_state()['registration_status'], 'Tutup')
            self.assertEqual(get_period_schedule_state()['period_control_mode'], 'auto')

            # Inside open..close window -> automatically opens
            self.assertEqual(
                sync_registration_schedule(now=datetime.datetime(2026, 7, 1, 9, 0)),
                'Buka',
            )
            self.assertEqual(get_period_schedule_state()['registration_status'], 'Buka')

            # Past close_at -> automatically closes & marks under-quota classes
            self.assertEqual(
                sync_registration_schedule(now=datetime.datetime(2026, 7, 1, 17, 1)),
                'Tutup',
            )
            state_after_close = get_period_schedule_state()
            self.assertEqual(state_after_close['registration_status'], 'Tutup')
            self.assertEqual(state_after_close['auto_close_processed_for'], '2026-07-01T17:00')

        # 5. Force Buka & Force Tutup clear and disable active automatic schedule
        res_force_open = self.client.post('/prodi/buka', follow_redirects=True)
        self.assertIn(b'DIBUKA secara paksa', res_force_open.data)
        with self.app.app_context():
            st_open = get_period_schedule_state()
            self.assertEqual(st_open['registration_status'], 'Buka')
            self.assertEqual(st_open['period_control_mode'], 'manual')
            self.assertEqual(st_open['auto_open_at'], '')
            self.assertEqual(st_open['auto_close_at'], '')

        # Re-enable auto schedule then Force Tutup -> clears schedule & closes
        self.client.post(
            '/prodi/periode/schedule',
            data={'auto_open_at': '2026-07-01T08:00', 'auto_close_at': '2026-07-25T23:59'},
            follow_redirects=True,
        )
        res_force_close = self.client.post('/prodi/tutup', follow_redirects=True)
        self.assertIn(b'resmi DITUTUP', res_force_close.data)
        with self.app.app_context():
            st_closed = get_period_schedule_state()
            self.assertEqual(st_closed['registration_status'], 'Tutup')
            self.assertEqual(st_closed['period_control_mode'], 'manual')
            self.assertEqual(st_closed['auto_open_at'], '')
            self.assertEqual(st_closed['auto_close_at'], '')

        self._logout()

    def test_proposal_and_payment_auto_force_windows_and_student_warnings(self):
        from services import (
            get_feature_window_state,
            save_auto_feature_schedule,
            sync_feature_schedule,
        )

        # 1. Prodi /prodi/periode no longer has duplicate registration_start/registration_end date fields
        self._login('prodi', 'prodi123')
        periode_html = self.client.get('/prodi/periode').data.decode('utf-8')
        self.assertNotIn('name="registration_start"', periode_html)
        self.assertNotIn('name="registration_end"', periode_html)
        self.assertIn('/prodi/periode/feature/proposal/schedule', periode_html)
        self.assertIn('/prodi/periode/feature/payment/schedule', periode_html)

        # 2. Validation rejects close <= open for proposal & payment
        for feat in ('proposal', 'payment'):
            res_bad = self.client.post(
                f'/prodi/periode/feature/{feat}/schedule',
                data={'auto_open_at': '2026-08-10T10:00', 'auto_close_at': '2026-08-10T09:00'},
                follow_redirects=True,
            )
            self.assertIn(b'harus lebih dari waktu buka otomatis', res_bad.data)

        # 3. Set future auto schedule for Usulan MK Baru -> status Tutup (not_started)
        with self.app.app_context():
            ok, msg = save_auto_feature_schedule(
                'proposal',
                '2099-06-20T08:00',
                '2099-06-30T23:59',
                now=datetime.datetime(2026, 12, 3, 10, 0),
            )
            self.assertTrue(ok, msg)
            st = get_feature_window_state('proposal', now=datetime.datetime(2026, 12, 3, 10, 0))
            self.assertEqual(st['status'], 'Tutup')
            self.assertEqual(st['reason'], 'not_started')

        # 4. Set future auto schedule for Masa Pembayaran VA -> status Tutup (not_started)
        with self.app.app_context():
            ok_p, msg_p = save_auto_feature_schedule(
                'payment',
                '2099-07-26T08:00',
                '2099-08-05T23:59',
                now=datetime.datetime(2026, 12, 3, 10, 0),
            )
            self.assertTrue(ok_p, msg_p)
            stp = get_feature_window_state('payment', now=datetime.datetime(2026, 12, 3, 10, 0))
            self.assertEqual(stp['status'], 'Tutup')
            self.assertEqual(stp['reason'], 'not_started')
        self._logout()

        # 5. Mahasiswa visiting /usulan sees closed warning, form is hidden, and POST is rejected
        self._login('1084729301', 'mhs123')
        usulan_html = self.client.get('/usulan').data.decode('utf-8')
        self.assertIn('id="closedProposalWarningBox"', usulan_html)
        self.assertIn('Periode Usulan Mata Kuliah saat ini ditutup oleh Program Studi', usulan_html)
        self.assertNotIn('Kirim Usulan Mata Kuliah', usulan_html)

        res_post_usulan = self.client.post(
            '/usulan',
            data={
                'course_code': 'TST999',
                'course_name': 'MK Uji Coba',
                'sks': '3',
                'semester_target': '5',
                'reason': 'Uji blokir jadwal',
            },
            follow_redirects=True,
        )
        self.assertIn(b'belum dibuka', res_post_usulan.data)

        # Mahasiswa visiting /tagihan sees Masa Pembayaran VA warning ("belum dibuka")
        tagihan_html = self.client.get('/tagihan').data.decode('utf-8')
        self.assertIn('id="closedPaymentWarningBox"', tagihan_html)
        self.assertIn('belum dibuka', tagihan_html)
        self._logout()

        # 6. Lunas student (Revand) STILL sees Lunas status & Cetak KRS Sah even when Masa Bayar VA is closed
        self._login('1065829174', 'mhs123')
        revand_tagihan = self.client.get('/tagihan').data.decode('utf-8')
        self.assertIn('id="closedPaymentWarningBox"', revand_tagihan)
        self.assertIn('PEMBAYARAN TELAH LUNAS', revand_tagihan)
        self.assertIn('/cetak_krs', revand_tagihan)
        self._logout()

        # 7. Auto window opens when time enters range, and Force Buka/Tutup clears auto schedule
        with self.app.app_context():
            self.assertEqual(
                sync_feature_schedule('proposal', now=datetime.datetime(2099, 6, 25, 12, 0)),
                'Buka',
            )
            self.assertEqual(
                sync_feature_schedule('payment', now=datetime.datetime(2099, 7, 28, 12, 0)),
                'Buka',
            )

        self._login('prodi', 'prodi123')
        self.client.post('/prodi/periode/feature/proposal/force', data={'status': 'Buka'}, follow_redirects=True)
        self.client.post('/prodi/periode/feature/payment/force', data={'status': 'Buka'}, follow_redirects=True)
        with self.app.app_context():
            self.assertEqual(get_feature_window_state('proposal')['mode'], 'manual')
            self.assertEqual(get_feature_window_state('proposal')['auto_open_at'], '')
            self.assertEqual(get_feature_window_state('payment')['mode'], 'manual')
            self.assertEqual(get_feature_window_state('payment')['auto_open_at'], '')
        self._logout()

    def test_ui_cleanup_and_waktu_tempat_columns(self):
        # 1. Login page does not contain removed SK Rektor / Portal Akademik subtitle
        login_html = self.client.get('/login').data.decode('utf-8')
        self.assertNotIn('Berdasarkan SK Rektor Nomor 686 Tahun 2025 | Terintegrasi dengan Portal Akademik e-Semesta', login_html)

        # 2. Mahasiswa catalog & KRS checks
        res_mhs_login = self._login('1084729301', 'mhs123')
        mhs_login_html = res_mhs_login.data.decode('utf-8')
        self.assertNotIn('Selamat datang,', mhs_login_html)
        self.assertNotIn('Selamat Datang,', mhs_login_html)

        for path in ('/', '/katalog'):
            html = self.client.get(path).data.decode('utf-8')
            self.assertNotIn('Semester Aktif:', html)
            self.assertNotIn('Berdasarkan SK Rektor Nomor 686 Tahun 2025 | Terintegrasi dengan Portal Akademik e-Semesta', html)
            self.assertNotIn('Mata Kuliah Ditawarkan', html)
            self.assertNotIn('Petunjuk Penggunaan Katalog Matakuliah', html)
            self.assertIn('ISI KRS', html)
            self.assertNotIn('Usulkan MK Baru / Lintas Prodi', html)
            self.assertNotIn('Cetak Daftar / KRS Sah', html)
            self.assertIn('Waktu &amp; Tempat', html)

        # Verify concise DPA approval notification after DPA approves KRS
        from services import get_student_application, get_user_by_username as _get_u
        with self.app.app_context():
            ihsan = _get_u('1084729301')
            c_sample = get_courses_list('60')[0]
            submit_student_krs(
                ihsan['id'],
                [{'course_id': c_sample['id'], 'jenis_pengambilan': 'Perbaikan Nilai'}],
            )
            app_row, _, _ = get_student_application(ihsan['id'])
        self._logout()

        self._login('dpa1', 'dpa123')
        self.client.post(f"/dpa/approve/{app_row['id']}", follow_redirects=True)
        self._logout()

        self._login('1084729301', 'mhs123')
        home_approved = self.client.get('/').data.decode('utf-8')
        self.assertIn('id="dpaApprovedNotice"', home_approved)
        self.assertIn('KRS Disetujui DPA.', home_approved)
        self.assertIn('/tagihan', home_approved)
        krs_approved = self.client.get('/krs').data.decode('utf-8')
        self.assertIn('id="dpaApprovedNotice"', krs_approved)
        self.assertIn('KRS Disetujui DPA.', krs_approved)
        self.assertIn('/tagihan', krs_approved)

        krs_html = self.client.get('/krs').data.decode('utf-8')
        self.assertNotIn('Mata Kuliah Ditawarkan', krs_html)
        self.assertNotIn('Mata Kuliah Boleh Perbaikan Nilai', krs_html)
        self.assertNotIn('Status Sanksi:', krs_html)
        self.assertIn('Waktu &amp; Tempat', krs_html)

        mhs_page = self.client.get('/hasil_penilaian').data.decode('utf-8')
        self.assertIn('Waktu &amp; Tempat', mhs_page)
        self.assertNotIn('Terisi Nilai', mhs_page)
        self.assertNotIn('grade-pill', mhs_page)
        tables_section = mhs_page[mhs_page.index('<i class="fa fa-trophy text-primary">'):]
        for color_cls in ('label-success', 'label-danger', 'label-warning', 'label-info'):
            self.assertNotIn(color_cls, tables_section)
        self._logout()

        # Lunas student sees invoice course breakdown with Waktu & Tempat column and uncolored grades/status
        self._login('1065829174', 'mhs123')
        tagihan_page = self.client.get('/tagihan').data.decode('utf-8')
        self.assertIn('Waktu &amp; Tempat', tagihan_page)
        revand_nilai = self.client.get('/hasil_penilaian').data.decode('utf-8')
        revand_tables = revand_nilai[revand_nilai.index('<i class="fa fa-trophy text-primary">'):]
        self.assertNotIn('grade-pill', revand_tables)
        for color_cls in ('label-success', 'label-danger', 'label-warning', 'label-info'):
            self.assertNotIn(color_cls, revand_tables)
        self._logout()

        # 3. Superadmin home & role pages checks
        res_sa = self._login('SUPERADMIN-01', 'superadmin123')
        sa_home = res_sa.data.decode('utf-8')
        self.assertNotIn('Selamat datang,', sa_home)
        self.assertNotIn('Selamat Datang,', sa_home)
        self.assertNotIn('Periode Pendaftaran:', sa_home)
        self.assertNotIn('Berdasarkan SK Rektor Nomor 686 Tahun 2025 | Terintegrasi dengan Portal Akademik e-Semesta', sa_home)

        dpa_html = self.client.get('/dpa').data.decode('utf-8')
        self.assertIn('Nama Mata Kuliah yang Diambil', dpa_html)

        for role_path in ('/prodi/katalog', '/prodi/monitoring', '/prodi/rekap'):
            role_html = self.client.get(role_path).data.decode('utf-8')
            self.assertIn('<th>Waktu</th>', role_html, f'Missing Waktu on {role_path}')
            self.assertIn('<th>Tempat</th>', role_html, f'Missing Tempat on {role_path}')

        for role_path in ('/dosen', '/dosen/penilaian'):
            role_html = self.client.get(role_path).data.decode('utf-8')
            self.assertIn('Waktu &amp; Tempat', role_html, f'Missing Waktu & Tempat on {role_path}')
        self._logout()

    def test_custom_rumpun_tariff_on_tagihan_and_proposal_code_sequence_after_delete(self):
        # 1. Tambah Rumpun option & /keuangan/tarif/add are removed from Bagian Keuangan
        self._login('keuangan', 'keuangan123')
        tarif_html = self.client.get('/keuangan/tarif').data.decode('utf-8')
        self.assertNotIn('Tambah Rumpun', tarif_html)
        self.assertNotIn('/keuangan/tarif/add', tarif_html)
        res_add_tarif = self.client.post(
            '/keuangan/tarif/add',
            data={'rumpun_name': 'Magister Terapan', 'rumpun_rate': '450000'},
        )
        self.assertEqual(res_add_tarif.status_code, 404)
        self._logout()

        # 2. Deleting a course proposal must not cause UNIQUE constraint collision on next submit
        with self.app.app_context():
            stu = get_user_by_username('1084729301')
            ok1, _ = submit_course_proposal(stu['id'], '60', 'TST101', 'Uji 1', 3, 5, False, reason='Alasan 1')
            ok2, _ = submit_course_proposal(stu['id'], '60', 'TST102', 'Uji 2', 3, 5, False, reason='Alasan 2')
            self.assertTrue(ok1 and ok2)
            conn = get_db()
            try:
                first_row = conn.execute("SELECT id FROM course_proposals WHERE course_code = 'TST101'").fetchone()
                conn.execute("DELETE FROM course_proposals WHERE id = ?", (first_row['id'],))
                conn.commit()
            finally:
                conn.close()
            ok3, msg3 = submit_course_proposal(stu['id'], '60', 'TST103', 'Uji 3', 3, 5, False, reason='Alasan 3')
            self.assertTrue(ok3, msg3)
            conn = get_db()
            try:
                prop3 = conn.execute("SELECT id FROM course_proposals WHERE course_code = 'TST103'").fetchone()
            finally:
                conn.close()

        # 3. Approving a proposal on /prodi/usulan (without publish_to_catalog checkbox) automatically publishes to catalog
        self._login('prodi', 'prodi123')
        usulan_html = self.client.get('/prodi/usulan').data.decode('utf-8')
        self.assertNotIn('publish_to_catalog', usulan_html)
        res_approve = self.client.post(
            f"/prodi/usulan/review/{prop3['id']}",
            data={
                'decision': 'approve',
                'schedule_day': 'Selasa',
                'schedule_time': '13.00 - 15.30 WIB',
                'room': 'Ruang Kelas 3.05 FST',
                'admin_notes': 'Disetujui otomatis ke katalog',
            },
            follow_redirects=True,
        )
        self.assertIn(b'otomatis diterbitkan ke Katalog Resmi', res_approve.data)
        katalog_prodi_html = self.client.get('/prodi/katalog').data.decode('utf-8')
        self.assertIn('TST103', katalog_prodi_html)
        self.assertIn('Uji 3', katalog_prodi_html)
        self._logout()

        # Visible in Mahasiswa catalog immediately
        self._login('1084729301', 'mhs123')
        katalog_mhs_html = self.client.get('/katalog?prodi=60').data.decode('utf-8')
        self.assertIn('TST103', katalog_mhs_html)
        self.assertIn('Uji 3', katalog_mhs_html)
        self._logout()

    def test_app_env_detection_health_header_and_staging_banner(self):
        from config import resolve_app_env

        with patch.dict(os.environ, {}, clear=True):
            self.assertEqual(resolve_app_env(), 'development')
        with patch.dict(os.environ, {'VERCEL_ENV': 'preview'}, clear=True):
            self.assertEqual(resolve_app_env(), 'staging')
        with patch.dict(os.environ, {'VERCEL_ENV': 'production'}, clear=True):
            self.assertEqual(resolve_app_env(), 'production')
        with patch.dict(os.environ, {'APP_ENV': 'staging', 'VERCEL_ENV': 'production'}, clear=True):
            self.assertEqual(resolve_app_env(), 'staging')

        # Default test app is not staging: no staging banner on /login
        login_default = self.client.get('/login').data.decode('utf-8')
        self.assertNotIn('STAGING ENVIRONMENT', login_default)

        # Staging app shows banner on /login and / and exposes X-App-Env: staging on /health
        db_fd, db_path = tempfile.mkstemp(suffix='.db')
        try:
            staging_app = create_app({
                'TESTING': True,
                'APP_ENV': 'staging',
                'DATABASE_URL': None,
                'DATABASE_PATH': db_path,
                'SECRET_KEY': 'staging-test-secret',
            })
            staging_client = staging_app.test_client()

            with staging_client.get('/health') as res_health:
                self.assertEqual(res_health.status_code, 200)
                self.assertEqual(res_health.get_json(), {'status': 'ok'})
                self.assertEqual(res_health.headers.get('X-App-Env'), 'staging')

            login_staging = staging_client.get('/login').data.decode('utf-8')
            self.assertIn('STAGING ENVIRONMENT', login_staging)

            res_home = staging_client.post(
                '/login',
                data={'nim_nip': '1084729301', 'password': 'mhs123'},
                follow_redirects=True,
            )
            self.assertEqual(res_home.status_code, 200)
            self.assertIn('STAGING ENVIRONMENT', res_home.data.decode('utf-8'))
        finally:
            os.close(db_fd)
            for ext in ('', '-wal', '-shm'):
                path = f'{db_path}{ext}'
                if os.path.exists(path):
                    os.unlink(path)

    def test_vercel_runtime_defers_init_db_until_first_non_health_request(self):
        db_fd, db_path = tempfile.mkstemp(suffix='.db')
        try:
            with patch('app.is_vercel_runtime', return_value=True):
                vercel_app = create_app({
                    'TESTING': False,
                    'APP_ENV': 'staging',
                    'DATABASE_URL': None,
                    'DATABASE_PATH': db_path,
                    'SECRET_KEY': 'vercel-test-secret',
                })
                self.assertFalse(vercel_app.config['_DB_INITIALIZED'])
                client = vercel_app.test_client()

                with client.get('/health') as res_health:
                    self.assertEqual(res_health.status_code, 200)
                    self.assertEqual(res_health.headers.get('X-App-Env'), 'staging')
                self.assertFalse(vercel_app.config['_DB_INITIALIZED'])

                with client.get('/login') as res_login:
                    self.assertEqual(res_login.status_code, 200)
                self.assertTrue(vercel_app.config['_DB_INITIALIZED'])
        finally:
            os.close(db_fd)
            for ext in ('', '-wal', '-shm'):
                path = f'{db_path}{ext}'
                if os.path.exists(path):
                    os.unlink(path)

    def test_student_va_simulation_payment_and_ownership_guard(self):
        from services import (
            approve_student_krs,
            get_all_invoices,
            get_student_application,
            set_manual_feature_status,
        )

        # 1. Super Admin creates a new Mahasiswa account
        self._login('superadmin', 'superadmin123')
        res_add = self.client.post(
            '/master/mahasiswa/add',
            data={
                'nim_nip': '1049822352',
                'name': 'MAHAMMAHA TEST',
                'email': 'mahammaha@uinjkt.ac.id',
                'password': 'mhs123',
                'prodi_code': '60',
                'semester': '6',
                'ipk': '3.60',
                'status_sanksi': 'Aktif Bebas Sanksi',
            },
            follow_redirects=True,
        )
        self.assertIn(b'berhasil ditambahkan', res_add.data)
        self._logout()

        # 2. Student submits KRS on already-open class FST6091501 (Dispensasi Buka) -> DPA approves -> VA issued
        with self.app.app_context():
            stu = get_user_by_username('1049822352')
            dpa = get_user_by_username('dpa1')
            courses = {c['code']: c for c in get_courses_list(prodi_code='ALL')}
            ok_sub, msg_sub = submit_student_krs(
                stu['id'],
                [{'course_id': courses['FST6091501']['id'], 'jenis_pengambilan': 'Mata Kuliah Baru'}],
                preferred_bank='Bank Mandiri',
            )
            self.assertTrue(ok_sub, msg_sub)
            app_row, _, _ = get_student_application(stu['id'])
            ok_acc, msg_acc = approve_student_krs(app_row['id'], dpa['id'], 'ACC')
            self.assertTrue(ok_acc, msg_acc)
            _, _, inv = get_student_application(stu['id'])
            self.assertIsNotNone(inv)
            self.assertEqual(inv['status'], 'Belum Lunas')

        # 3. Another student cannot pay this student's invoice (ownership guard)
        self._login('1084729301', 'mhs123')
        res_idor = self.client.post(f"/tagihan/bayar/{inv['id']}", follow_redirects=True)
        self.assertIn(b'bukan milik akun Anda', res_idor.data)
        self._logout()

        # 4. If Masa Pembayaran VA is closed, student payment POST is blocked
        with self.app.app_context():
            set_manual_feature_status('payment', 'Tutup')
        self._login('1049822352', 'mhs123')
        res_closed_pay = self.client.post(f"/tagihan/bayar/{inv['id']}", follow_redirects=True)
        self.assertIn(b'Masa Pembayaran VA sedang ditutup', res_closed_pay.data)

        # 5. Reopen Masa Pembayaran VA -> student sees button & pays directly -> Lunas + Terdaftar Resmi + Cetak KRS unlocked
        with self.app.app_context():
            set_manual_feature_status('payment', 'Buka')
        tagihan_html = self.client.get('/tagihan').data.decode('utf-8')
        self.assertIn('Bayar Sekarang (Simulasi VA)', tagihan_html)
        self.assertIn(f'/tagihan/bayar/{inv["id"]}', tagihan_html)

        res_paid = self.client.post(f"/tagihan/bayar/{inv['id']}", follow_redirects=True)
        self.assertEqual(res_paid.status_code, 200)
        self.assertIn(b'berhasil LUNAS', res_paid.data)
        self.assertIn(b'PEMBAYARAN TELAH LUNAS', res_paid.data)
        self.assertEqual(self.client.get('/cetak_krs').status_code, 200)
        self._logout()

        # 6. Recorded cleanly as Lunas in Bagian Keuangan
        with self.app.app_context():
            invs = {i['id']: i for i in get_all_invoices()}
            self.assertEqual(invs[inv['id']]['status'], 'Lunas')
            self.assertEqual(invs[inv['id']]['payment_channel'], 'Simulasi VA Mahasiswa')

    def test_expired_va_recovery_reissue_and_reenroll(self):
        from services import (
            approve_student_krs,
            expire_invoice,
            get_student_application,
            set_manual_feature_status,
        )

        # 1. Create clean test student -> submit KRS on open class FST6091501 -> DPA approves -> VA issued -> Expired
        with self.app.app_context():
            create_user('1049822353', 'mhs123', 'TEST EXPIRED VA', '1049822353', 'mahasiswa', 'Teknik Informatika', semester=6, ipk=3.65)
            stu = get_user_by_username('1049822353')
            dpa = get_user_by_username('dpa1')
            courses = {c['code']: c for c in get_courses_list(prodi_code='ALL')}
            ok_sub, msg_sub = submit_student_krs(
                stu['id'],
                [{'course_id': courses['FST6091501']['id'], 'jenis_pengambilan': 'Mata Kuliah Baru'}],
                preferred_bank='BNI',
            )
            self.assertTrue(ok_sub, msg_sub)
            app_row, _, _ = get_student_application(stu['id'])
            approve_student_krs(app_row['id'], dpa['id'], 'ACC')
            _, _, inv = get_student_application(stu['id'])
            old_va = inv['va_number']
            ok_exp, _ = expire_invoice(inv['id'])
            self.assertTrue(ok_exp)

        # 2. Both /tagihan and /krs display Buat VA Ulang & Ulang ke Pengisian KRS
        self._login('1049822353', 'mhs123')
        tagihan_html = self.client.get('/tagihan').data.decode('utf-8')
        self.assertIn('Buat VA Ulang', tagihan_html)
        self.assertIn('Ulang ke Pengisian KRS', tagihan_html)
        krs_html = self.client.get('/krs').data.decode('utf-8')
        self.assertIn('Buat VA Ulang', krs_html)
        self.assertIn('Ulang ke Pengisian KRS', krs_html)

        # 3. Buat VA Ulang blocked if Masa Pembayaran VA is closed
        with self.app.app_context():
            set_manual_feature_status('payment', 'Tutup')
        res_blk = self.client.post(f"/tagihan/buat-va-ulang/{inv['id']}", follow_redirects=True)
        self.assertIn(b'Masa Pembayaran VA sedang ditutup', res_blk.data)

        # 4. Reopen Masa Pembayaran VA -> Buat VA Ulang issues fresh VA & restores Disetujui DPA without DPA re-approval
        with self.app.app_context():
            set_manual_feature_status('payment', 'Buka')
        res_reissue = self.client.post(f"/tagihan/buat-va-ulang/{inv['id']}", follow_redirects=True)
        self.assertIn(b'berhasil diterbitkan ulang', res_reissue.data)
        self.assertIn(b'Bayar Sekarang (Simulasi VA)', res_reissue.data)

        with self.app.app_context():
            app_after, items_after, inv_after = get_student_application(stu['id'])
            self.assertEqual(app_after['status'], 'Disetujui DPA')
            self.assertEqual(inv_after['status'], 'Belum Lunas')
            self.assertNotEqual(inv_after['va_number'], old_va)
            self.assertTrue(all(it['status'] == 'Aktif' for it in items_after))

            # Expire again to test Option 2: Ulang ke Pengisian KRS
            expire_invoice(inv_after['id'])

        # 5. Ulang ke Pengisian KRS resets Expired app -> unlocks KRS form & allows fresh submission
        res_reset = self.client.post('/krs/ulang-expired', follow_redirects=True)
        self.assertIn(b'telah direset', res_reset.data)
        self.assertIn(b'Ajukan KRS ke DPA', res_reset.data)

        res_resubmit = self.client.post(
            '/krs/submit',
            data={
                'course_ids': [str(courses['FST6091101']['id'])],
                'preferred_bank': 'BSI',
            },
            follow_redirects=True,
        )
        self.assertEqual(res_resubmit.status_code, 200)
        with self.app.app_context():
            app_new, _, inv_new = get_student_application(stu['id'])
            self.assertEqual(app_new['status'], 'Diajukan')
            self.assertIsNone(inv_new)
        self._logout()


if __name__ == '__main__':
    unittest.main()
