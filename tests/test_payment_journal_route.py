from psycopg2.errors import CheckViolation, ExclusionViolation, UniqueViolation

from odoo import Command
from odoo.exceptions import AccessError, UserError, ValidationError
from odoo.tests.common import TransactionCase, new_test_user, tagged


@tagged('post_install', '-at_install', 'osel_dj05b')
class TestPaymentJournalRoute(TransactionCase):
    """Fixtures exclusivos de la transacción de pruebas, sin facturas ni sesiones."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.Route = cls.env['osel.payment.journal.route'].sudo()
        cls.company = cls.env.company
        cls.other = cls.env['res.company'].sudo().create({'name': 'DJ05B QA otra compañía'})
        cls.group = cls.env.ref('entintados_pdv.group_dj_manager').sudo()
        cls.marker = cls.env.ref('entintados_pdv.group_dj_enabled_marker').sudo()
        cls.group.write({'implied_ids': [Command.unlink(cls.marker.id)]})
        cls.pue, cls.ppd, cls.third = cls.env['account.journal'].sudo().with_company(cls.company).create([
            {'name': 'DJ05B QA PUE', 'code': 'DJPUE', 'type': 'sale', 'company_id': cls.company.id},
            {'name': 'DJ05B QA PPD', 'code': 'DJPPD', 'type': 'sale', 'company_id': cls.company.id},
            {'name': 'DJ05B QA extra', 'code': 'DJEXT', 'type': 'sale', 'company_id': cls.company.id},
        ])
        cls.warehouse = cls.env['stock.warehouse'].sudo().search([
            ('company_id', '=', cls.company.id)], limit=1)
        cls.direct = cls.env['stock.warehouse'].sudo().with_company(cls.company).create({
            'name': 'DJ05B QA directo', 'code': 'DJQA', 'company_id': cls.company.id,
        })
        cls.company.sudo().write({
            'branch_warehouse_id': cls.warehouse.id,
            'direct_seller_warehouse_id': False,
        })
        base = 'base.group_user,'
        accounting = 'account.group_account_manager'
        specific = 'entintados_pdv.group_dj_manager'
        def make_user(suffix, groups, companies):
            return new_test_user(
                cls.env, login='dj05b_qa_' + suffix, groups=groups,
                company_id=cls.company.id, company_ids=[Command.set(companies.ids)],
            )
        cls.manager = make_user('manager', base + accounting + ',' + specific, cls.company | cls.other)
        cls.single_manager = make_user('single', base + accounting + ',' + specific, cls.company)
        cls.accountant = make_user('accountant', base + accounting, cls.company)
        cls.specific = make_user('specific', base + specific, cls.company)
        cls.seller = make_user('seller', base + 'sales_team.group_sale_salesman', cls.company)
        cls.cashier = make_user('cashier', base + 'point_of_sale.group_pos_user', cls.company)
        cls.marker_only = make_user('marker', base + accounting + ',entintados_pdv.group_dj_enabled_marker', cls.company)
        cls.portal = make_user('portal', 'base.group_portal', cls.company)

    def _on(self):
        self.group.write({'implied_ids': [Command.link(self.marker.id)]})

    def _as(self, user, companies=None):
        companies = self.company if companies is None else companies
        return self.Route.with_user(user).with_context(allowed_company_ids=companies.ids)

    def _draft(self, **vals):
        return self.Route.create(dict(company_id=self.company.id, **vals))

    def _pair(self, **vals):
        return self._draft(journal_pue_id=self.pue.id, journal_ppd_id=self.ppd.id, **vals)

    def test_feature_off_and_direct_marker_cannot_bypass(self):
        route = self._pair()
        self.assertFalse(self.Route._dj_feature_enabled())
        self.assertFalse(route.enabled)
        # Incluso con el marker agregado explícitamente, el edge debe existir.
        self.manager.sudo().write({'group_ids': [Command.link(self.marker.id)]})
        for user in (self.manager, self.marker_only, self.accountant):
            with self.assertRaises(AccessError):
                self._as(user).search([])
            with self.assertRaises(AccessError):
                self._as(user).browse(route.id).read(['journal_pue_id'])
            with self.assertRaises(AccessError), self.cr.savepoint():
                self._as(user).create({'commercial_scope': 'direct'})

    def test_only_specific_accounting_manager(self):
        self._on()
        managed = self._as(self.manager)
        route = managed.create({
            'journal_pue_id': self.pue.id, 'journal_ppd_id': self.ppd.id,
        })
        route.write({'enabled': True})
        self.assertTrue(route.enabled)
        for user in (self.accountant, self.specific, self.marker_only, self.seller, self.cashier, self.portal):
            with self.assertRaises(AccessError):
                self._as(user).search([])
            with self.assertRaises(AccessError):
                self._as(user).browse(route.id).read(['enabled'])
            with self.assertRaises(AccessError), self.cr.savepoint():
                self._as(user).browse(route.id).write({'enabled': False})
        self.assertFalse(self.specific.has_group('account.group_account_manager'))

    def test_switch_company_and_forged_context(self):
        self._on()
        a = self._draft()
        b = self.Route.create({'company_id': self.other.id})
        for companies, expected in ((self.company, a), (self.other, b), (self.company | self.other, a | b)):
            self.assertEqual(set(self._as(self.manager, companies).search([]).ids), set(expected.ids))
        with self.assertRaises(AccessError):
            self._as(self.manager).browse(b.id).read(['enabled'])
        with self.assertRaises(AccessError), self.cr.savepoint():
            self._as(self.manager).create({'company_id': self.other.id, 'commercial_scope': 'direct'})
        with self.assertRaises(AccessError):
            self._as(self.single_manager, self.other).search([])

    def test_disable_and_reenable_preserves_profile(self):
        self._on()
        route = self._as(self.manager).create({
            'journal_pue_id': self.pue.id, 'journal_ppd_id': self.ppd.id, 'enabled': True,
        })
        self.group.write({'implied_ids': [Command.unlink(self.marker.id)]})
        with self.assertRaises(AccessError):
            self._as(self.manager).search([])
        self._on()
        self.assertEqual(self._as(self.manager).search([]).ids, route.ids)
        self.assertTrue(self._as(self.manager).browse(route.id).enabled)

    def test_required_distinct_and_unique_sql_constraints(self):
        # El assertRaises de TransactionCase acepta una clase, no una tupla.
        # Comprobar también la identidad de la restricción SQL rechazada.
        with self.assertRaises(CheckViolation) as missing:
            self._draft(enabled=True)
        self.assertEqual(missing.exception.diag.constraint_name,
                         'osel_payment_journal_route_complete_enabled')
        with self.assertRaises(CheckViolation) as repeated:
            self._draft(journal_pue_id=self.pue.id, journal_ppd_id=self.pue.id)
        self.assertEqual(repeated.exception.diag.constraint_name,
                         'osel_payment_journal_route_distinct_journals')
        self._pair()
        with self.assertRaises(UniqueViolation) as duplicate:
            self._draft()
        self.assertEqual(duplicate.exception.diag.constraint_name,
                         'osel_payment_journal_route_unique_scope')

    def test_journal_type_company_and_archive(self):
        bank = self.env['account.journal'].sudo().search([
            ('company_id', '=', self.company.id), ('type', '!=', 'sale')], limit=1)
        self.assertTrue(bank)
        with self.assertRaises(ValidationError):
            self._draft(journal_pue_id=bank.id)
        with self.assertRaises(ValidationError):
            self.Route.create({'company_id': self.other.id, 'journal_pue_id': self.pue.id})
        route = self._pair(enabled=True)
        self.ppd.active = False
        # Permitir deshabilitar un perfil si el diario se archivó posteriormente.
        route.enabled = False
        with self.assertRaises(ValidationError), self.cr.savepoint():
            route.enabled = True
        self.assertFalse(route.enabled)

    def test_direct_requires_warehouse_and_exclusive_journals(self):
        standard = self._pair(enabled=True)
        direct = self._draft(commercial_scope='direct', journal_pue_id=self.ppd.id, journal_ppd_id=self.third.id)
        # El almacén inválido se prueba por separado, con diarios no compartidos.
        self.company.sudo().direct_seller_warehouse_id = self.direct
        # Con almacén correcto, PostgreSQL debe rechazar un diario repetido
        # entre PPD de sucursal y PUE de ventas directas.
        with self.assertRaises(ExclusionViolation) as conflict:
            direct.enabled = True
            direct.flush_recordset(['enabled'])
        self.assertEqual(conflict.exception.diag.constraint_name,
                         'osel_payment_journal_route_exclusive_active_journals')
        self.assertFalse(direct.enabled)
        self.assertTrue(standard.enabled)
        standard.enabled = False
        standard.flush_recordset(['enabled'])
        direct.enabled = True
        direct.flush_recordset(['enabled'])
        self.assertTrue(direct.enabled)
        self.assertFalse(standard.enabled)

    def test_direct_missing_warehouse_rejected_with_unshared_pair(self):
        direct = self._pair(commercial_scope='direct')
        with self.assertRaises(ValidationError), self.cr.savepoint():
            direct.enabled = True
        self.company.sudo().direct_seller_warehouse_id = self.direct
        direct.enabled = True
        self.assertTrue(direct.enabled)

    def test_identity_immutable_and_draft_delete(self):
        self._on()
        route = self._as(self.manager).create({})
        for vals in ({'company_id': self.other.id}, {'commercial_scope': 'direct'}):
            with self.assertRaises(ValidationError), self.cr.savepoint():
                route.write(vals)
        with self.assertRaises(AccessError), self.cr.savepoint():
            route.with_user(self.accountant).unlink()
        self.assertTrue(route.unlink())
        self.assertFalse(route.exists())
