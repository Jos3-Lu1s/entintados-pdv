from unittest.mock import patch

from odoo import Command
from odoo.exceptions import AccessError, ValidationError
from odoo.service.model import get_public_method
from odoo.tests.common import TransactionCase, new_test_user, tagged


@tagged('post_install', '-at_install', 'osel_dj07c')
class TestPaymentJournalRouteResolver(TransactionCase):
    """Motor aislado: ninguna factura, pago, pedido o sesión se crea."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.Route = cls.env['osel.payment.journal.route'].sudo()
        cls.company = cls.env.company
        # Use the Mexican accounting baseline, never rewrite its fiscal settings.
        assert cls.company.account_fiscal_country_id.code == 'MX'
        cls.branch = cls.env['res.company'].sudo().create({
            'name': 'DJ07C QA sucursal', 'parent_id': cls.company.id,
        })
        assert cls.branch.account_fiscal_country_id.code == 'MX'
        cls.foreign = cls.env['res.company'].sudo().create({
            'name': 'DJ07C QA no MX', 'country_id': cls.env.ref('base.us').id,
        })
        cls.group = cls.env.ref('entintados_pdv.group_dj_manager').sudo()
        cls.marker = cls.env.ref('entintados_pdv.group_dj_enabled_marker').sudo()
        cls.group.write({'implied_ids': [Command.unlink(cls.marker.id)]})
        cls.pue, cls.ppd, cls.direct_pue, cls.direct_ppd = (
            cls.env['account.journal'].sudo().with_company(cls.company).create([
                {'name': 'DJ07C QA ' + name, 'code': code, 'type': 'sale',
                 'company_id': cls.company.id}
                for name, code in (
                    ('PUE', 'D7PUE'), ('PPD', 'D7PPD'),
                    ('Direct PUE', 'D7DUE'), ('Direct PPD', 'D7DPD'),
                )
            ])
        )
        cls.warehouse = cls.env['stock.warehouse'].sudo().search([
            ('company_id', '=', cls.company.id)], limit=1)
        assert cls.warehouse
        cls.direct = cls.env['stock.warehouse'].sudo().with_company(cls.company).create({
            'name': 'DJ07C QA directo', 'code': 'D7CW', 'company_id': cls.company.id,
        })
        cls.company.sudo().write({
            'branch_warehouse_id': cls.warehouse.id,
            'direct_seller_warehouse_id': cls.direct.id,
        })
        cls.currency = cls.company.currency_id
        cls.other_currency = cls.env.ref('base.USD')
        if cls.other_currency == cls.currency:
            cls.other_currency = cls.env.ref('base.EUR')

        def make_user(suffix, groups, companies):
            return new_test_user(
                cls.env, login='dj07c_qa_' + suffix, groups='base.group_user,' + groups,
                company_id=cls.company.id, company_ids=[Command.set(companies.ids)],
            )

        cls.seller = make_user('seller', 'sales_team.group_sale_salesman', cls.company)
        cls.cashier = make_user('cashier', 'point_of_sale.group_pos_user', cls.company)
        cls.accountant = make_user('accountant', 'account.group_account_manager', cls.company)
        cls.manager = make_user(
            'manager', 'account.group_account_manager,entintados_pdv.group_dj_manager',
            cls.company | cls.branch | cls.foreign,
        )
        cls.multi_seller = make_user(
            'multi', 'sales_team.group_sale_salesman', cls.company | cls.branch | cls.foreign,
        )

    def _on(self):
        self.group.write({'implied_ids': [Command.link(self.marker.id)]})

    def _off(self):
        self.group.write({'implied_ids': [Command.unlink(self.marker.id)]})

    def _as(self, user=None, companies=None):
        user = self.seller if user is None else user
        companies = self.company if companies is None else companies
        return self.Route.with_user(user).with_context(allowed_company_ids=companies.ids)

    def _route(self, *, scope='standard', enabled=True, company=None, journals=None):
        company = self.company if company is None else company
        if journals is None:
            journals = (self.pue, self.ppd) if scope == 'standard' else (self.direct_pue, self.direct_ppd)
        return self.Route.with_company(company).create({
            'company_id': company.id, 'commercial_scope': scope,
            'journal_pue_id': journals[0].id, 'journal_ppd_id': journals[1].id,
            'enabled': enabled,
        })

    def _resolve(self, model=None, **overrides):
        model = self._as() if model is None else model
        args = dict(company_id=self.company.id, commercial_scope='standard',
                    payment_policy='PUE', currency_id=self.currency.id)
        args.update(overrides)
        return model._dj_resolve_journal_id(**args)

    def test_off_short_circuit_even_with_bad_arguments_and_marker(self):
        self._route()
        self.manager.sudo().write({'group_ids': [Command.link(self.marker.id)]})
        with patch.object(type(self.Route), 'search', side_effect=AssertionError('profile lookup while off')):
            for user in (self.seller, self.cashier, self.manager):
                self.assertIs(self._resolve(
                    self._as(user), company_id=True, commercial_scope=None,
                    payment_policy=None, currency_id=False,
                ), False)

    def test_missing_disabled_archived_and_restored_profile(self):
        self._on()
        self.assertIs(self._resolve(payment_policy=None, currency_id=None), False)
        route = self._route(enabled=False)
        self.assertIs(self._resolve(), False)
        route.enabled = True
        self.assertEqual(self._resolve(), self.pue.id)
        route.action_archive()
        self.assertIs(self._resolve(self._as().with_context(active_test=False)), False)
        route.action_unarchive()
        self.assertIs(self._resolve(), False)
        route.enabled = True
        self.assertEqual(self._resolve(), self.pue.id)

    def test_shared_scalar_selection_without_administration_rights(self):
        self._on()
        route = self._route()
        for user in (self.seller, self.cashier, self.accountant, self.manager):
            model = self._as(user)
            for policy, journal in (('PUE', self.pue), ('PPD', self.ppd)):
                result = self._resolve(model, payment_policy=policy)
                self.assertIs(type(result), int)
                self.assertEqual(result, journal.id)
            if user != self.manager:
                with self.assertRaises(AccessError):
                    model.browse(route.id).read(['journal_pue_id'])
                with self.assertRaises(AccessError):
                    model.browse(route.id).write({'enabled': False})
        self.assertTrue(route.enabled)

    def test_private_rpc_rejection(self):
        for user in (self.seller, self.cashier, self.manager):
            with self.assertRaises(AccessError):
                get_public_method(self._as(user), '_dj_resolve_journal_id')

    def test_exact_company_no_parent_fallback_and_branch_own_pair(self):
        self._on()
        self._route()
        model = self._as(self.multi_seller, self.branch | self.company)
        self.assertEqual(self._resolve(model), self.pue.id)
        self.assertIs(self._resolve(model, company_id=self.branch.id), False)
        branch_journals = self.env['account.journal'].sudo().with_company(self.branch).create([
            {'name': 'DJ07C QA sucursal ' + policy, 'code': code, 'type': 'sale',
             'company_id': self.branch.id}
            for policy, code in (('PUE', 'D7BUE'), ('PPD', 'D7BPD'))
        ])
        self._route(company=self.branch, journals=branch_journals)
        self.assertEqual(self._resolve(model, company_id=self.branch.id), branch_journals[0].id)
        self.assertEqual(self._resolve(model, company_id=self.branch.id, payment_policy='PPD'),
                         branch_journals[1].id)
        self.assertEqual(self._resolve(model), self.pue.id)

    def test_company_not_selected_or_forged_even_under_sudo(self):
        self._on()
        self._route()
        multi = self._as(self.multi_seller, self.branch)
        with self.assertRaises(AccessError):
            self._resolve(multi)
        forged = self._as(self.seller, self.company | self.branch)
        for model in (forged, forged.sudo()):
            with self.assertRaises(AccessError):
                self._resolve(model, company_id=self.branch.id)

    def test_non_mx_early_noop_before_profile_lookup(self):
        self._on()
        model = self._as(self.multi_seller, self.foreign)
        with patch.object(type(self.Route), 'search', side_effect=AssertionError('non-MX profile lookup')):
            self.assertIs(self._resolve(model, company_id=self.foreign.id,
                                        payment_policy=None, currency_id=None), False)

    def test_invalid_company_or_scope_not_coerced(self):
        self._on()
        for invalid in (False, True, 0, -1, str(self.company.id), 1.5, None):
            with self.assertRaises(ValidationError):
                self._resolve(company_id=invalid)
        for scope in ('', 'Standard', 'other', False, None, ['standard']):
            with self.assertRaises(ValidationError):
                self._resolve(commercial_scope=scope)

    def test_indeterminate_policy_and_currency_fail_when_enabled(self):
        self._on()
        self._route()
        for policy in ('', 'pue', 'credit', False, None, ['PUE']):
            with self.assertRaises(ValidationError):
                self._resolve(payment_policy=policy)
        missing = self.env['res.currency'].sudo().with_context(active_test=False).search([], order='id desc', limit=1).id + 1
        for currency_id in (None, True, 0, -1, '1', missing):
            with self.assertRaises(ValidationError):
                self._resolve(currency_id=currency_id)

    def test_selected_currency_only(self):
        self._on()
        self._route()
        self.ppd.currency_id = self.other_currency
        self.assertEqual(self._resolve(), self.pue.id)
        with self.assertRaises(ValidationError):
            self._resolve(payment_policy='PPD')
        self.assertEqual(self._resolve(payment_policy='PPD', currency_id=self.other_currency.id),
                         self.ppd.id)

    def test_archived_journal_in_pair_rejected_and_rechecked(self):
        self._on()
        route = self._route()
        self.assertEqual(self._resolve(), self.pue.id)
        self.ppd.active = False
        # Even if PUE is chosen, the enabled pair must remain valid.
        with self.assertRaises(ValidationError):
            self._resolve()
        self.ppd.active = True
        self.assertEqual(self._resolve(), self.pue.id)
        self.assertTrue(route.enabled)

    def test_direct_exact_scope_and_warehouse_revalidation(self):
        self._on()
        self._route()
        self.assertIs(self._resolve(commercial_scope='direct'), False)
        self._route(scope='direct')
        self.assertEqual(self._resolve(commercial_scope='direct'), self.direct_pue.id)
        self.assertEqual(self._resolve(commercial_scope='direct', payment_policy='PPD'),
                         self.direct_ppd.id)
        self.company.sudo().direct_seller_warehouse_id = False
        with self.assertRaises(ValidationError):
            self._resolve(commercial_scope='direct')
        self.assertEqual(self._resolve(), self.pue.id)

    def test_repeated_lookup_reflects_switch_and_per_profile_changes(self):
        self._on()
        route = self._route()
        self.assertEqual(self._resolve(), self.pue.id)
        route.enabled = False
        self.assertIs(self._resolve(), False)
        route.write({'journal_pue_id': self.direct_pue.id, 'enabled': True})
        self.assertEqual(self._resolve(), self.direct_pue.id)
        self._off()
        self.assertIs(self._resolve(), False)
        self._on()
        self.assertEqual(self._resolve(), self.direct_pue.id)

    def test_no_business_documents_or_configuration_writes(self):
        self._on()
        route = self._route()
        models = ('account.move', 'account.payment', 'sale.order', 'pos.order', 'pos.session')
        fields = ['active', 'enabled', 'deletion_protected', 'journal_pue_id',
                  'journal_ppd_id', 'write_date']
        before = route.read(fields)
        counts = {name: self.env[name].sudo().search_count([]) for name in models}
        for user in (self.seller, self.cashier, self.manager):
            for policy in ('PUE', 'PPD'):
                self._resolve(self._as(user), payment_policy=policy)
        self.assertEqual(route.read(fields), before)
        self.assertEqual({name: self.env[name].sudo().search_count([]) for name in models}, counts)
