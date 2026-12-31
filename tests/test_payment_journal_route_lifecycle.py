from psycopg2.errors import CheckViolation, UniqueViolation

from odoo import Command
from odoo.exceptions import AccessError, UserError, ValidationError
from odoo.tests.common import TransactionCase, new_test_user, tagged


@tagged('post_install', '-at_install', 'osel_dj06d')
class TestPaymentJournalRouteLifecycle(TransactionCase):
    """DJ lifecycle only: no invoices, payments, POS sessions or persistent fixtures."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.Route = cls.env['osel.payment.journal.route'].sudo()
        cls.company = cls.env.company
        cls.other = cls.env['res.company'].sudo().create({'name': 'DJ06D QA otra compañía'})
        cls.group = cls.env.ref('entintados_pdv.group_dj_manager').sudo()
        cls.marker = cls.env.ref('entintados_pdv.group_dj_enabled_marker').sudo()
        cls.group.write({'implied_ids': [Command.link(cls.marker.id)]})
        cls.pue, cls.ppd = cls.env['account.journal'].sudo().with_company(cls.company).create([
            {'name': 'DJ06D QA contado', 'code': 'D6DPU', 'type': 'sale', 'company_id': cls.company.id},
            {'name': 'DJ06D QA crédito', 'code': 'D6DPP', 'type': 'sale', 'company_id': cls.company.id},
        ])

        def user(suffix, groups, companies):
            return new_test_user(
                cls.env, login='dj06d_qa_' + suffix,
                groups='base.group_user,' + groups,
                company_id=cls.company.id,
                company_ids=[Command.set(companies.ids)],
            )
        cls.manager = user('manager', 'account.group_account_manager,entintados_pdv.group_dj_manager',
                           cls.company | cls.other)
        cls.single = user('single', 'account.group_account_manager,entintados_pdv.group_dj_manager',
                          cls.company)
        cls.accountant = user('accountant', 'account.group_account_manager', cls.company)
        cls.specific = user('specific', 'entintados_pdv.group_dj_manager', cls.company)
        cls.marker_only = user('marker', 'account.group_account_manager,entintados_pdv.group_dj_enabled_marker',
                               cls.company)
        cls.seller = user('seller', 'sales_team.group_sale_salesman', cls.company)
        cls.cashier = user('cashier', 'point_of_sale.group_pos_user', cls.company)

    def _managed(self, user=None, companies=None):
        if companies is None:
            companies = self.company
        return self.Route.with_user(user or self.manager).with_context(allowed_company_ids=companies.ids)

    def _pair(self, **vals):
        return self._managed().create(dict(journal_pue_id=self.pue.id, journal_ppd_id=self.ppd.id, **vals))

    def test_draft_and_configured_never_enabled_can_delete(self):
        route = self._managed().create({})
        self.assertTrue(route.active)
        self.assertFalse(route.deletion_protected)
        self.assertTrue(route.unlink())
        self.assertFalse(route.exists())
        route = self._pair()
        self.assertFalse(route.deletion_protected)
        self.assertTrue(route.unlink())
        self.assertFalse(route.exists())
        self.assertTrue(self.pue.exists() and self.ppd.exists())

    def test_archived_never_enabled_draft_can_delete(self):
        route = self._pair()
        route.action_archive()
        self.assertFalse(route.active)
        self.assertFalse(route.enabled)
        self.assertFalse(route.deletion_protected)
        self.assertTrue(route.unlink())
        self.assertFalse(route.exists())

    def test_enabled_protection_is_permanent_including_forged_context(self):
        route = self._pair(enabled=True)
        self.assertTrue(route.deletion_protected)
        for candidate in (route, route.sudo(), route.with_context(_force_unlink=True)):
            with self.assertRaises(UserError), self.cr.savepoint():
                candidate.unlink()
        route.enabled = False
        self.assertTrue(route.deletion_protected)
        with self.assertRaises(UserError), self.cr.savepoint():
            route.unlink()
        route.action_archive()
        with self.assertRaises(UserError), self.cr.savepoint():
            route.unlink()
        route.action_unarchive()
        self.assertFalse(route.enabled)
        self.assertTrue(route.deletion_protected)

    def test_native_archive_unarchive_and_search(self):
        route = self._pair(enabled=True)
        route.action_archive()
        self.assertFalse(route.active)
        self.assertFalse(route.enabled)
        self.assertTrue(route.deletion_protected)
        self.assertFalse(self._managed().search([('id', '=', route.id)]))
        self.assertEqual(self._managed().with_context(active_test=False).search([('id', '=', route.id)]).ids, route.ids)
        self.assertEqual(route.journal_pue_id.id, self.pue.id)
        self.assertEqual(route.journal_ppd_id.id, self.ppd.id)
        self.assertTrue(self.pue.active and self.ppd.active)
        route.action_unarchive()
        self.assertTrue(route.active)
        self.assertFalse(route.enabled)
        self.assertTrue(route.deletion_protected)
        self.assertEqual(self._managed().search([('id', '=', route.id)]).ids, route.ids)
        route.enabled = True
        self.assertTrue(route.enabled)

    def test_archived_identity_remains_unique(self):
        route = self._pair()
        route.action_archive()
        with self.assertRaises(UniqueViolation) as duplicate:
            self._managed().create({})
        self.assertEqual(duplicate.exception.diag.constraint_name,
                         'osel_payment_journal_route_unique_scope')

    def test_archived_cannot_be_enabled_or_restored_and_enabled_together(self):
        route = self._pair()
        route.active = False
        for vals in ({'enabled': True}, {'active': True, 'enabled': True},
                     {'active': False, 'enabled': True}):
            with self.assertRaises(ValidationError), self.cr.savepoint():
                route.write(vals)
        self.assertFalse(route.active)
        self.assertFalse(route.enabled)
        self.assertFalse(route.deletion_protected)
        route.active = True
        self.assertFalse(route.enabled)
        route.enabled = True
        self.assertTrue(route.deletion_protected)
        route.active = False
        self.assertFalse(route.enabled)

    def test_rpc_defaults_cannot_forge_protection(self):
        with self.assertRaises(AccessError), self.cr.savepoint():
            self._managed().create({'deletion_protected': False})
        route = self._managed().with_context(default_enabled=True, default_deletion_protected=False).create({
            'journal_pue_id': self.pue.id, 'journal_ppd_id': self.ppd.id,
        })
        self.assertTrue(route.enabled)
        self.assertTrue(route.deletion_protected)
        for candidate in (route, route.sudo(), route.with_context(_force_unlink=True)):
            with self.assertRaises(AccessError), self.cr.savepoint():
                candidate.write({'enabled': False, 'deletion_protected': False})
        route.enabled = False
        self.assertTrue(route.deletion_protected)

    def test_security_gate_for_archive_restore_and_delete(self):
        route = self._pair()
        for user in (self.accountant, self.specific, self.marker_only, self.seller, self.cashier):
            candidate = self._managed(user).browse(route.id)
            for call in (candidate.action_archive, candidate.action_unarchive, candidate.unlink):
                with self.assertRaises(AccessError), self.cr.savepoint():
                    call()
        self.group.write({'implied_ids': [Command.unlink(self.marker.id)]})
        with self.assertRaises(AccessError), self.cr.savepoint():
            route.unlink()
        with self.assertRaises(AccessError), self.cr.savepoint():
            route.action_archive()
        self.group.write({'implied_ids': [Command.link(self.marker.id)]})
        self.assertTrue(route.active)
        self.assertTrue(route.unlink())

    def test_cross_company_and_mixed_delete_all_or_nothing(self):
        local = self._pair(enabled=True)
        foreign = self._managed(companies=self.company | self.other).create({'company_id': self.other.id})
        only_local = self._managed(self.single).browse(foreign.id)
        for call in (only_local.action_archive, only_local.action_unarchive, only_local.unlink):
            with self.assertRaises(AccessError), self.cr.savepoint():
                call()
        mixed = self._managed(companies=self.company | self.other).browse([foreign.id, local.id])
        with self.assertRaises(UserError), self.cr.savepoint():
            mixed.unlink()
        self.assertTrue(foreign.exists())
        self.assertTrue(local.exists())
        self.assertTrue(local.deletion_protected)
        self.assertFalse(foreign.deletion_protected)

    def test_sql_guard_rejects_enabled_without_active_or_protection(self):
        route = self._pair(enabled=True)
        route.flush_recordset(['enabled', 'active', 'deletion_protected'])
        for statement in (
            'UPDATE osel_payment_journal_route SET active=FALSE WHERE id=%s',
            'UPDATE osel_payment_journal_route SET deletion_protected=FALSE WHERE id=%s',
        ):
            with self.assertRaises(CheckViolation) as rejected:
                self.cr.execute(statement, (route.id,))
            self.assertEqual(rejected.exception.diag.constraint_name,
                             'osel_payment_journal_route_enabled_lifecycle')
        self.assertTrue(route.active and route.enabled and route.deletion_protected)

    def test_native_view_archive_and_delete_actions(self):
        from lxml import etree
        managed = self._managed()
        for view_type in ('list', 'form'):
            ref = self.env.ref('entintados_pdv.view_dj_route_' + view_type)
            info = managed.get_view(view_id=ref.id, view_type=view_type)
            arch = etree.fromstring(info['arch'].encode())
            self.assertTrue(arch.xpath("//field[@name='active']"))
            self.assertNotIn(arch.get('delete'), ('0', 'false', 'False'))
            self.assertEqual(arch.get('duplicate'), '0')
        search = managed.get_view(view_id=self.env.ref('entintados_pdv.view_dj_route_search').id, view_type='search')
        self.assertIn('archived', search['arch'])
        self.assertEqual(sum(1 for acl in self.env['ir.model.access'].sudo().search([
            ('model_id.model', '=', self.Route._name), ('perm_unlink', '=', True), ('active', '=', True),
        ]) if acl.group_id == self.env.ref('account.group_account_manager')), 1)
