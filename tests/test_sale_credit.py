from unittest.mock import patch

from odoo import Command
from odoo.exceptions import AccessError, UserError
from odoo.tests.common import new_test_user, tagged

from .test_advance_accounting import AdvanceAccountingCommon


class SaleCreditCommon(AdvanceAccountingCommon):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.authorizer = new_test_user(
            cls.env, login='sales_credit_qa_approver', groups='base.group_user,approvals.group_approval_user',
            company_id=cls.company.id, company_ids=[Command.set(cls.company.ids)],
        )
        cls.outsider = new_test_user(
            cls.env, login='sales_credit_qa_outsider', groups='base.group_user,approvals.group_approval_user',
            company_id=cls.company.id, company_ids=[Command.set(cls.company.ids)],
        )
        cls.env['hr.employee'].create({
            'name': cls.authorizer.name, 'user_id': cls.authorizer.id, 'company_id': cls.company.id,
            'department_id': cls.env.ref('hr.dep_administration').id,
        })
        cls.sale_product = cls.env['product.product'].create({
            'name': 'Servicio QA Ventas', 'type': 'service', 'invoice_policy': 'order',
            'property_account_income_id': cls.accounts['income'].id,
            'taxes_id': [Command.clear()],
        })

    def _sale_order(self, amount, credit=True, product=None):
        return self.env['sale.order'].create({
            'partner_id': self.partner.id, 'company_id': self.company.id,
            'l10n_mx_edi_payment_policy': 'PPD' if credit else 'PUE',
            'order_line': [Command.create({'product_id': (product or self.sale_product).id, 'price_unit': amount})],
        })

    def _sale_invoice(self, amount, credit=True):
        order = self._sale_order(amount, credit)
        order.action_confirm()
        invoice = order._create_invoices()
        self.assertEqual(invoice.state, 'draft')
        return invoice


@tagged('post_install', '-at_install')
class TestSaleCredit(SaleCreditCommon):
    def test_sales_invoice_opens_with_credit_approval_reference(self):
        order = self._sale_order(1100)
        order.action_confirm()
        self.assertEqual(order.state, 'sale')
        self.assertFalse(order.sale_credit_order_request_ids)

        action = order.action_generate_validated_invoice()
        invoice = order.invoice_ids
        self.assertEqual(action['res_model'], 'account.move')
        self.assertEqual(action['res_id'], invoice.id)
        request = invoice.sale_credit_request_ids
        self.assertEqual(invoice.state, 'draft')
        self.assertEqual(request.request_status, 'pending')
        self.assertIn(request.name, invoice.sale_credit_status)
        invoice.action_post()
        self.assertEqual(invoice.sale_credit_request_ids, request)
        with self.assertRaises(AccessError):
            request.approver_ids.filtered(lambda line: line.user_id == self.authorizer).with_user(
                self.outsider).write({'status': 'approved'})
        request.with_user(self.authorizer).action_approve()
        self.assertEqual(invoice.state, 'posted')
        self.assertTrue(request.sale_credit_consumed)

    def test_sales_cash_invoice_requires_approval_for_overdue_balance(self):
        journal = self.env['account.journal'].create({
            'name': 'Caja QA autorización', 'code': 'ADCAS',
            'type': 'cash', 'company_id': self.company.id,
        })
        self.company.sale_cash_payment_journal_id = journal
        order = self._sale_order(100, credit=False)
        with patch.object(type(self.partner), '_pos_has_overdue_balance', return_value=True):
            order.action_confirm()
            self.assertEqual(order.state, 'sale')
            action = order.action_generate_validated_invoice()
            invoice = order.invoice_ids
            self.assertEqual(action['res_id'], invoice.id)
            self.assertEqual(invoice.state, 'draft')
            self.assertEqual(invoice.sale_credit_request_ids.request_status, 'pending')
            self.assertFalse(invoice.reconciled_payment_ids)
            invoice.sale_credit_request_ids.with_user(self.authorizer).action_approve()
            self.assertEqual(invoice.state, 'posted')
            self.assertEqual(invoice.amount_residual, 0)
            self.assertEqual(invoice.reconciled_payment_ids.journal_id, journal)

    def test_sales_generic_advance_is_paid_and_applied_explicitly(self):
        invoice = self._sale_invoice(1100)
        order = self.env['sale.order'].create({'partner_id': self.partner.id, 'company_id': self.company.id})
        self.assertFalse(order.order_line)
        wizard = self.env['sale.cash.advance'].create({'order_id': order.id, 'amount': 300})
        advance = wizard._create_advance_invoice()
        self.assertEqual(advance.invoice_line_ids.product_id, self.advance_product)
        self.assertEqual(advance.l10n_mx_edi_payment_policy, 'PUE')
        self.assertEqual(advance.advance_available, 0)
        self._pay(advance)
        self.assertEqual(advance.advance_available, 300)
        invoice.action_post()
        request = invoice.sale_credit_request_ids
        self.assertEqual(request.amount, 1100)
        self.assertEqual(invoice.state, 'draft')
        self._apply(advance, invoice, 100)
        invoice.action_post()
        self.assertEqual(invoice.state, 'posted')
        self.assertEqual(invoice.amount_residual, 1000)
        self.assertEqual(advance.advance_available, 200)
        self.assertEqual(request.request_status, 'cancel')

    def test_sales_standalone_advance_is_available_for_multiple_invoices(self):
        wizard = self.env['sale.cash.advance'].create({'partner_id': self.partner.id, 'amount': 100})
        advance = wizard._create_advance_invoice()
        self.assertFalse(wizard.order_id)
        self.assertFalse(advance.invoice_origin)
        self._pay(advance)
        first = self._sale_invoice(200)
        second = self._sale_invoice(200)
        self._apply(advance, first, 40)
        self._apply(advance, second, 35)
        self.assertEqual(first.advance_source_ids, advance)
        self.assertEqual(second.advance_source_ids, advance)
        self.assertEqual(advance.advance_available, 25)

    def test_sales_invoice_advance_choice_creates_credit_notes(self):
        advance = self._invoice(180, advance=True)
        second_advance = self._invoice(150, advance=True)
        self._pay(advance)
        self._pay(second_advance)
        for choice, amount, final_total, available, second_available in (
            ('skip', 0, 200, 180, 150),
            ('partial', 75, 125, 105, 150),
            ('maximum', 0, 0, 0, 55),
        ):
            with self.subTest(choice=choice):
                order = self._sale_order(200)
                order.action_confirm()
                action = order.action_generate_validated_invoice()
                self.assertEqual(action['res_model'], 'sale.invoice.advance')
                self.assertFalse(order.invoice_ids)
                self.assertEqual(action['context']['default_invoice_total'], 200)
                # Closing the first dialog leaves the order ready to invoice again.
                action = order.action_generate_validated_invoice()
                self.assertFalse(order.invoice_ids)
                wizard = self.env['sale.invoice.advance'].with_context(**action['context']).create({
                    'choice': choice, 'amount': amount,
                })
                self.assertFalse(wizard.invoice_id)
                self.assertEqual(wizard.source_line_ids.source_id, advance | second_advance)
                if choice == 'partial':
                    wizard.source_line_ids.filtered(lambda line: line.source_id == second_advance).selected = False
                    self.assertEqual(wizard.maximum, 180)
                    wizard.amount = 181
                    with self.assertRaises(UserError):
                        wizard.action_confirm()
                    self.assertFalse(order.invoice_ids)
                    wizard.amount = amount
                wizard.action_confirm()
                self.assertEqual(wizard.invoice_id.state, 'posted')
                self.assertEqual(wizard.invoice_id.amount_total, 200)
                self.assertEqual(wizard.invoice_id.amount_residual, final_total)
                self.assertFalse(wizard.invoice_id.invoice_line_ids.advance_source_id)
                notes = wizard.invoice_id.sale_advance_note_ids
                self.assertEqual(sum(notes.mapped('amount_total')), 200 - final_total)
                self.assertTrue(all(note.state == 'posted' for note in notes))
                self.assertEqual(wizard.invoice_id.advance_credit_note_count, len(notes))
                note_action = wizard.invoice_id.action_view_advance_credit_notes()
                if len(notes) == 1:
                    self.assertEqual(note_action['res_id'], notes.id)
                    self.assertEqual(notes.action_view_advance_target_invoice()['res_id'], wizard.invoice_id.id)
                elif notes:
                    self.assertEqual(note_action['domain'][0][:2], ('id', 'in'))
                    self.assertCountEqual(note_action['domain'][0][2], notes.ids)
                else:
                    self.assertFalse(note_action)
                self.assertEqual(advance.advance_available, available)
                self.assertEqual(second_advance.advance_available, second_available)
                wizard.action_confirm()
                self.assertEqual(advance.advance_available, available)
                self.assertEqual(second_advance.advance_available, second_available)

    def test_sales_divided_invoice_waits_for_advance_choice(self):
        advance = self._invoice(100, advance=True)
        self._pay(advance)
        order = self._sale_order(200)
        order.divide_invoices_by_lines = True
        order.action_confirm()
        division = self.env['sale.invoice.division'].create({
            'order_id': order.id, 'order_line_ids': [Command.set(order.order_line.ids)],
        })
        action = division.action_prepare_invoice()
        self.assertEqual(action['res_model'], 'sale.invoice.advance')
        self.assertFalse(order.invoice_ids)
        wizard = self.env['sale.invoice.advance'].with_context(**action['context']).create({'choice': 'maximum'})
        wizard.action_confirm()
        self.assertEqual(order.invoice_ids, wizard.invoice_id)
        self.assertEqual(wizard.invoice_id.state, 'draft')
        self.assertEqual(wizard.invoice_id.amount_total, 200)
        self.assertEqual(wizard.invoice_id.sale_advance_note_ids.amount_total, 100)
        self.assertEqual(advance.advance_reserved, 100)
        wizard.invoice_id.action_post()
        self.assertEqual(wizard.invoice_id.amount_residual, 100)
        self.assertEqual(advance.advance_reserved, 0)

    def test_sales_cash_invoice_charges_only_after_applying_credit_note(self):
        journal = self.env['account.journal'].create({
            'name': 'Caja QA anticipo', 'code': 'ADANT',
            'type': 'cash', 'company_id': self.company.id,
        })
        self.company.sale_cash_payment_journal_id = journal
        advance = self._invoice(75, advance=True)
        self._pay(advance)
        order = self._sale_order(200, credit=False)
        order.action_confirm()
        action = order.action_generate_validated_invoice()
        wizard = self.env['sale.invoice.advance'].with_context(**action['context']).create({'choice': 'maximum'})
        wizard.action_confirm()
        invoice = wizard.invoice_id
        self.assertEqual(invoice.amount_total, 200)
        self.assertEqual(invoice.sale_advance_note_ids.amount_total, 75)
        self.assertEqual(invoice.reconciled_payment_ids.amount, 125)
        self.assertEqual(invoice.amount_residual, 0)

    def test_sales_advance_capture_includes_vat(self):
        group = self.env['account.tax.group'].create({
            'name': 'IVA QA', 'company_id': self.company.id,
            'country_id': self.company.account_fiscal_country_id.id,
        })
        tax = self.env['account.tax'].create({
            'name': 'IVA 16% QA anticipo', 'company_id': self.company.id,
            'type_tax_use': 'sale', 'amount_type': 'percent', 'amount': 16, 'tax_group_id': group.id,
        })
        self.advance_product.taxes_id = [Command.set(tax.ids)]
        wizard = self.env['sale.cash.advance'].create({
            'partner_id': self.partner.id, 'company_id': self.company.id,
            'currency_id': self.company.currency_id.id, 'amount': 116,
        })
        advance = wizard._create_advance_invoice()
        self.assertEqual(advance.amount_untaxed, 100)
        self.assertEqual(advance.amount_tax, 16)
        self.assertEqual(advance.amount_total, 116)

    def test_sales_advance_automatically_registers_transfer(self):
        fiscal_method = self.env.ref('l10n_mx_edi.payment_method_transferencia')
        pos_methods = self.env['pos.payment.method']
        pos_method = pos_methods.search([
            ('company_id', '=', self.company.id),
            ('l10n_mx_edi_payment_method_id', '=', fiscal_method.id),
        ], limit=1)
        if not pos_method:
            pos_method = pos_methods.create({
                'name': 'Transferencia QA anticipos',
                'company_id': self.company.id,
                'journal_id': self.journals['bank'].id,
                'collection_type': 'transfer',
                'outstanding_account_id': self.accounts['outstanding'].id,
                'l10n_mx_edi_payment_method_id': fiscal_method.id,
            })
        wizard = self.env['sale.cash.advance'].create({
            'partner_id': self.partner.id, 'company_id': self.company.id,
            'currency_id': self.company.currency_id.id,
            'amount': 116, 'payment_method_id': fiscal_method.id,
        })
        action = wizard.action_create_invoice()
        invoice = wizard.invoice_id
        self.assertEqual(action['res_id'], invoice.id)
        self.assertEqual(invoice.state, 'posted')
        self.assertEqual(invoice.l10n_mx_edi_payment_policy, 'PUE')
        self.assertEqual(invoice.l10n_mx_edi_payment_method_id, fiscal_method)
        self.assertEqual(invoice.amount_residual, 0)
        self.assertEqual(invoice.advance_available, 116)
        self.assertEqual(invoice.reconciled_payment_ids.journal_id, pos_method.journal_id)
        self.assertEqual(wizard.action_create_invoice()['res_id'], invoice.id)
        self.assertEqual(len(invoice.reconciled_payment_ids), 1)

    def test_sales_native_approval_permissions_and_revision(self):
        self.partner.risk_invoice_draft_include = True
        invoice = self._sale_invoice(1100)
        invoice.action_post()
        request = invoice.sale_credit_request_ids
        self.assertEqual(request.request_status, 'pending')
        self.assertEqual(request.sale_credit_projected, 1100)
        with self.assertRaises(UserError):
            invoice.with_context(bypass_risk=True)._post()
        with self.assertRaises(AccessError):
            request.approver_ids.filtered(lambda line: line.user_id == self.authorizer).with_user(self.outsider).write({'status': 'approved'})
        self.assertEqual(invoice.sale_credit_stage, 'credit_pending')
        invoice.invoice_line_ids.price_unit = 1200
        invoice.action_post()
        self.assertEqual(invoice.sale_credit_request_ids, request)
        self.assertEqual(request.amount, 1200)
        self.assertEqual(request.request_status, 'pending')
        request.with_user(self.authorizer).action_approve()
        self.assertEqual(invoice.state, 'posted')
        self.assertEqual(invoice.sale_credit_stage, 'posted')
        self.assertTrue(request.sale_credit_consumed)

    def test_sales_rejection_requires_explicit_new_folio(self):
        invoice = self._sale_invoice(1100)
        invoice.action_post()
        rejected = invoice.sale_credit_request_ids
        rejected.with_user(self.authorizer).action_refuse()
        self.assertEqual(rejected.request_status, 'refused')
        invoice.action_post()
        self.assertEqual(invoice.sale_credit_request_ids, rejected)
        invoice.action_request_sale_credit()
        replacement = invoice.sale_credit_request_ids - rejected
        self.assertEqual(replacement.request_status, 'pending')
        self.assertNotEqual(replacement.name, rejected.name)

    def test_sales_approval_revalidates_changed_invoice(self):
        invoice = self._sale_invoice(1100)
        invoice.action_post()
        request = invoice.sale_credit_request_ids
        self.assertEqual(invoice.sale_credit_stage, 'credit_pending')
        invoice.invoice_line_ids.price_unit = 1200
        request.with_user(self.authorizer).action_approve()
        self.assertEqual(invoice.state, 'draft')
        self.assertEqual(request.request_status, 'pending')
        self.assertEqual(request.amount, 1200)
        self.assertFalse(request.sale_credit_consumed)
        request.with_user(self.authorizer).action_approve()
        self.assertEqual(invoice.state, 'posted')
        self.assertTrue(request.sale_credit_consumed)

    def test_sales_ppd_requires_credit_and_preserves_cash_flow(self):
        self.partner.is_credit = False
        invoice = self._sale_invoice(500)
        with self.assertRaises(UserError):
            invoice.action_post()
        cash = self._sale_invoice(500, credit=False)
        cash.l10n_mx_edi_payment_policy = 'PUE'
        cash.action_post()
        self.assertEqual(cash.state, 'posted')
        self.assertFalse(cash.sale_credit_request_ids)

    def test_sales_ppd_abono_reconciles_existing_invoice(self):
        invoice = self._sale_invoice(500)
        invoice.action_post()
        self.assertEqual(invoice.state, 'posted')
        bank = self.journals['bank']
        bank.inbound_payment_method_line_ids.payment_account_id = self.accounts['outstanding']
        wizard = self.env['account.payment.register'].with_context(
            active_model='account.move', active_ids=invoice.ids,
        ).create({'journal_id': bank.id, 'amount': 125})
        payment = wizard._create_payments()
        self.assertEqual(payment.amount, 125)
        self.assertEqual(invoice.amount_residual, 375)
        self.assertEqual(invoice.invoice_line_ids.sale_line_ids.order_id.invoice_ids, invoice)

    def test_sales_cancel_voids_unused_approval(self):
        invoice = self._sale_invoice(1100)
        invoice.action_post()
        request = invoice.sale_credit_request_ids
        invoice.button_cancel()
        self.assertEqual(invoice.state, 'cancel')
        self.assertEqual(request.request_status, 'cancel')
        self.assertFalse(request.sale_credit_consumed)

    def test_sales_native_down_payment_stays_pue_on_credit_order(self):
        order = self.env['sale.order'].create({
            'partner_id': self.partner.id, 'company_id': self.company.id, 'l10n_mx_edi_payment_policy': 'PPD',
            'order_line': [Command.create({'product_id': self.sale_product.id, 'price_unit': 800})],
        })
        order.action_confirm()
        wizard = self.env['sale.advance.payment.inv'].create({
            'sale_order_ids': [Command.set(order.ids)], 'advance_payment_method': 'fixed', 'fixed_amount': 200,
        })
        wizard.create_invoices()
        advance = order.invoice_ids
        self.assertTrue(advance.is_advance_invoice)
        self.assertEqual(advance.l10n_mx_edi_payment_policy, 'PUE')
        self._pay(advance)
        invoice = order._create_invoices(final=True)
        self.assertEqual(invoice.l10n_mx_edi_payment_policy, 'PPD')
        self.assertEqual(invoice.advance_source_ids, advance)
        self.assertEqual(invoice.amount_total, 600)
        invoice.action_post()
        self.assertEqual(invoice.state, 'posted')

    def test_sales_batch_cannot_bypass_customer_limit(self):
        first = self._sale_invoice(600)
        second = self._sale_invoice(600)
        with self.assertRaises(UserError):
            (first | second).action_post()
        first.action_post()
        self.assertEqual(first.state, 'posted')
        second.action_post()
        self.assertEqual(second.state, 'draft')
        self.assertEqual(second.sale_credit_request_ids.sale_credit_projected, 1200)

    def test_sales_grouping_keeps_pue_and_ppd_separate(self):
        orders = self.env['sale.order'].create([{
            'partner_id': self.partner.id, 'company_id': self.company.id,
            'l10n_mx_edi_payment_policy': policy,
            'order_line': [Command.create({'product_id': self.sale_product.id, 'price_unit': 500})],
        } for policy in ('PUE', 'PPD')])
        orders.action_confirm()
        invoices = orders._create_invoices()
        self.assertEqual(len(invoices), 2)
        self.assertEqual(set(invoices.mapped('l10n_mx_edi_payment_policy')), {'PUE', 'PPD'})
