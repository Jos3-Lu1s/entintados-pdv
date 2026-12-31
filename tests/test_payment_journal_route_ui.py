from odoo import Command
from odoo.exceptions import AccessError
from odoo.tests.common import TransactionCase, new_test_user, tagged


@tagged('post_install', '-at_install', 'osel_dj06')
class TestPaymentJournalRouteUI(TransactionCase):
    """Activation and menus only; no sales, invoices, payments or POS sessions."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.Route = cls.env['osel.payment.journal.route']
        cls.Settings = cls.env['res.config.settings']
        cls.Menu = cls.env['ir.ui.menu']
        cls.group = cls.env.ref('entintados_pdv.group_dj_manager')
        cls.marker = cls.env.ref('entintados_pdv.group_dj_enabled_marker')
        cls.initial_edge = cls.marker in cls.group.implied_ids
        cls.group.sudo().write({'implied_ids': [Command.unlink(cls.marker.id)]})
        cls.company = cls.env.company

        accounting = 'account.group_account_manager'
        specific = 'entintados_pdv.group_dj_manager'
        settings = 'base.group_system'
        apps = 'sales_team.group_sale_manager,point_of_sale.group_pos_manager'

        def make_user(suffix, groups):
            return new_test_user(
                cls.env, login='dj06_qa_' + suffix,
                groups='base.group_user,' + groups,
                company_id=cls.company.id,
                company_ids=[Command.set(cls.company.ids)],
            )

        cls.admin = make_user('admin', ','.join((accounting, specific, settings, apps)))
        cls.manager = make_user('manager', ','.join((accounting, specific, apps)))
        cls.account_only = make_user('account', ','.join((accounting, specific)))
        cls.system_only = make_user('system', ','.join((settings, accounting, apps)))
        cls.no_account = make_user('noaccount', ','.join((settings, specific, apps)))
        cls.marker_only = make_user(
            'marker', ','.join((accounting, apps, 'entintados_pdv.group_dj_enabled_marker')))
        cls.seller = make_user('seller', 'sales_team.group_sale_manager')
        cls.cashier = make_user('cashier', 'point_of_sale.group_pos_manager')
        cls.menu_ids = tuple(cls.env.ref('entintados_pdv.menu_dj_routes_' + suffix).id
                             for suffix in ('account', 'sale', 'pos'))

    def _settings(self, user):
        return self.Settings.with_user(user).with_context(allowed_company_ids=self.company.ids)

    def _toggle(self, enabled):
        settings = self._settings(self.admin)
        record = settings.create({'group_dj_enabled': enabled})
        self.assertEqual(record.group_dj_enabled, enabled)
        record.set_values()  # Exercise the actual native settings mechanism.
        self.assertEqual(self.Route._dj_feature_enabled(), enabled)
        self.assertEqual(settings.default_get(['group_dj_enabled'])['group_dj_enabled'], enabled)

    def _menus(self, user):
        loaded = self.Menu.with_user(user).load_menus(False)
        return set(self.menu_ids) & set(loaded)

    def test_native_setting_off_and_scoped_group(self):
        self.assertFalse(self.Route._dj_feature_enabled())
        settings = self._settings(self.admin)
        self.assertFalse(settings.default_get(['group_dj_enabled'])['group_dj_enabled'])
        entries = [item for item in settings._get_classified_fields()['group']
                   if item[0] == 'group_dj_enabled']
        self.assertEqual(len(entries), 1)
        self.assertEqual(entries[0][1], self.group)
        self.assertEqual(entries[0][2], self.marker)
        self.assertFalse(self.marker in self.group.implied_ids)

    def test_native_toggle_preserves_group_membership_and_profiles(self):
        journal = self.env['account.journal'].sudo().with_company(self.company)
        pue, ppd = journal.create([
            {'name': 'DJ06 QA PUE', 'code': 'D6PUE', 'type': 'sale', 'company_id': self.company.id},
            {'name': 'DJ06 QA PPD', 'code': 'D6PPD', 'type': 'sale', 'company_id': self.company.id},
        ])
        route = self.Route.sudo().create({
            'company_id': self.company.id, 'journal_pue_id': pue.id,
            'journal_ppd_id': ppd.id, 'enabled': True,
        })
        direct_groups = self.manager.group_ids.ids
        implied_before = self.group.implied_ids - self.marker
        self._toggle(True)
        self.assertTrue(self.manager.has_group('entintados_pdv.group_dj_enabled_marker'))
        self.assertEqual(self.group.implied_ids - self.marker, implied_before)
        self.assertEqual(set(self.manager.group_ids.ids), set(direct_groups))
        self.assertTrue(route.with_user(self.manager).enabled)
        self._toggle(False)
        self.assertFalse(self.manager.has_group('entintados_pdv.group_dj_enabled_marker'))
        self.assertEqual(self.group.implied_ids, implied_before)
        with self.assertRaises(AccessError):
            self.Route.with_user(self.manager).search([])
        self._toggle(True)
        self.assertEqual(route.with_user(self.manager).journal_pue_id, pue)
        self.assertEqual(route.with_user(self.manager).journal_ppd_id, ppd)
        self.assertTrue(route.enabled)

    def test_security_rejects_explicit_toggle_without_specific_permission(self):
        # System settings rights alone are not sufficient.
        system = self._settings(self.system_only)
        self.assertFalse(system._dj_can_configure())
        self.assertFalse(self._settings(self.manager)._dj_can_configure())
        self.assertFalse(self._settings(self.no_account)._dj_can_configure())
        for user in (self.system_only, self.manager, self.no_account, self.marker_only):
            with self.assertRaises(AccessError), self.cr.savepoint():
                self._settings(user).create({'group_dj_enabled': True})
        wizard = system.create({})
        with self.assertRaises(AccessError), self.cr.savepoint():
            wizard.write({'group_dj_enabled': True})
        self.assertFalse(self.Route._dj_feature_enabled())

    def test_stale_settings_save_does_not_disable_feature(self):
        system = self._settings(self.system_only)
        stale = system.create({})
        self.assertFalse(stale.group_dj_enabled)
        self._toggle(True)
        # A hidden stale value from an old Settings wizard cannot affect DJ.
        self.assertNotIn('group_dj_enabled',
                         [item[0] for item in system._get_classified_fields()['group']])
        stale.set_values()
        self.assertTrue(self.Route._dj_feature_enabled())
        with self.assertRaises(AccessError), self.cr.savepoint():
            stale.write({'group_dj_enabled': False})
        # An unauthorized forged default cannot enable or disable it either.
        forged = system.with_context(default_group_dj_enabled=False).create({})
        forged.set_values()
        self.assertTrue(self.Route._dj_feature_enabled())

    def test_revoked_permission_and_preexisting_wizard(self):
        self._toggle(True)
        wizard = self._settings(self.admin).create({'group_dj_enabled': False})
        self.admin.sudo().write({'group_ids': [Command.unlink(self.group.id)]})
        wizard.set_values()
        self.assertTrue(self.Route._dj_feature_enabled())

    def test_real_menu_visibility_and_native_cache(self):
        users = (self.admin, self.manager, self.system_only, self.no_account,
                 self.marker_only, self.seller, self.cashier, self.account_only)
        # Warm the real menu caches, while off, including an explicitly forged marker.
        for user in users:
            self.assertFalse(self._menus(user))
        self.manager.sudo().write({'group_ids': [Command.link(self.marker.id)]})
        self.assertFalse(self._menus(self.manager))
        self._toggle(True)
        self.assertEqual(self._menus(self.admin), set(self.menu_ids))
        self.assertEqual(self._menus(self.manager), set(self.menu_ids))
        for user in (self.system_only, self.no_account, self.marker_only, self.seller, self.cashier):
            self.assertFalse(self._menus(user))
        # Accounting-only has no native Sales/POS Configuration parents.
        self.assertEqual(self._menus(self.account_only), {self.menu_ids[0]})
        self._toggle(False)
        for user in users:
            self.assertFalse(self._menus(user))
        self._toggle(True)
        self.assertEqual(self._menus(self.manager), set(self.menu_ids))

    def test_same_window_action_and_native_parents(self):
        action = self.env.ref('entintados_pdv.action_dj_routes')
        self.assertEqual(action.res_model, 'osel.payment.journal.route')
        self.assertEqual(action.view_mode, 'list,form')
        self.assertEqual(action.search_view_id, self.env.ref('entintados_pdv.view_dj_route_search'))
        self.assertEqual([mode for _, mode in action.views], ['list', 'form'])
        for menu_id, parent in zip(self.menu_ids, (
                'account.account_account_menu', 'sale.menu_sale_config',
                'point_of_sale.menu_point_config_product')):
            menu = self.Menu.browse(menu_id)
            self.assertEqual(menu.action, action)
            self.assertEqual(menu.parent_id, self.env.ref(parent))
            self.assertEqual(menu.group_ids, self.marker)
        self.assertEqual(self.Menu.browse(self.menu_ids[0]).sequence,
                         self.env.ref('account.menu_action_account_journal_form').sequence + 1)

    def test_views_compile_for_authorized_settings_user(self):
        self._toggle(True)
        settings = self._settings(self.admin)
        form = settings.get_view(
            view_id=self.env.ref('base.res_config_settings_view_form').id, view_type='form')
        self.assertIn('osel_dj_routes_settings', form['arch'])
        self.assertIn('group_dj_enabled', form['arch'])
        hidden = self._settings(self.system_only).get_view(
            view_id=self.env.ref('base.res_config_settings_view_form').id, view_type='form')
        self.assertNotIn('group_dj_enabled', hidden['arch'])
        for kind, xmlid in (
                ('list', 'view_dj_route_list'), ('form', 'view_dj_route_form'),
                ('search', 'view_dj_route_search')):
            view = self.Route.with_user(self.admin).get_view(
                view_id=self.env.ref('entintados_pdv.' + xmlid).id, view_type=kind)
            self.assertIn('company_id', view['arch'])
