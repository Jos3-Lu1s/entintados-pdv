from unittest.mock import patch

from odoo import Command
from odoo.exceptions import UserError
from odoo.tests import tagged

from . import test_sale_credit


@tagged('post_install', '-at_install')
class TestSaleInvoiceDivision(test_sale_credit.SaleCreditCommon):
    def _division(self, order, lines):
        return self.env['sale.invoice.division'].create({
            'order_id': order.id, 'order_line_ids': [Command.set(lines.ids)],
        })

    def test_division_prepares_two_draft_invoices_without_payments(self):
        second_product = self.env['product.product'].create({
            'name': 'Segundo servicio QA Ventas', 'type': 'service', 'invoice_policy': 'order',
            'property_account_income_id': self.accounts['income'].id, 'taxes_id': [Command.clear()],
        })
        order = self.env['sale.order'].create({
            'partner_id': self.partner.id, 'company_id': self.company.id,
            'l10n_mx_edi_payment_policy': 'PUE',
            'order_line': [
                Command.create({'product_id': self.sale_product.id, 'name': 'Primer servicio', 'price_unit': 100}),
                Command.create({'product_id': second_product.id, 'name': 'Segundo servicio', 'price_unit': 40}),
            ],
        })
        order.action_confirm()
        order.divide_invoices_by_lines = True
        self.assertEqual(order.action_generate_validated_invoice()['res_model'], 'sale.invoice.division')
        first, second = order.order_line
        wizard = self._division(order, first)
        wizard.action_prepare_invoice()
        invoice = order.invoice_ids
        self.assertEqual(invoice.invoice_line_ids.sale_line_ids, first)
        self.assertEqual(order._get_invoiceable_lines(), second)
        with self.assertRaisesRegex(UserError, 'pendientes de facturar'):
            wizard.action_prepare_invoice()
        self._division(order, second).action_prepare_invoice()
        self.assertEqual(len(order.invoice_ids), 2)
        self.assertEqual(set(order.invoice_ids.mapped('state')), {'draft'})
        self.assertEqual(sum(order.invoice_ids.mapped('amount_total')), order.amount_total)
        self.assertFalse(order.invoice_ids.reconciled_payment_ids)

    def test_division_rejects_other_order_lines_and_pending_cancellation(self):
        order = self._sale_order(100)
        other = self._sale_order(60)
        (order | other).action_confirm()
        with self.assertRaisesRegex(UserError, 'pendientes de facturar'):
            self._division(order, other.order_line).action_prepare_invoice()
        self.assertFalse(order.invoice_ids)
        order.sale_cancellation_pending = True
        with self.assertRaisesRegex(UserError, 'pendiente de cancelación'):
            self._division(order, order.order_line).action_prepare_invoice()

    def test_division_rejects_orders_with_down_payments(self):
        order = self._sale_order(100)
        order.action_confirm()
        self.env['sale.advance.payment.inv'].create({
            'sale_order_ids': [Command.set(order.ids)], 'advance_payment_method': 'fixed', 'fixed_amount': 25,
        }).create_invoices()
        line = order.order_line.filtered(lambda record: not record.is_downpayment and not record.display_type)
        with self.assertRaisesRegex(UserError, 'incluye anticipos'):
            self._division(order, line).action_prepare_invoice()

    def test_division_sale_cancellation_waits_for_cfdi_and_returns_stock_once(self):
        product = self.env['product.product'].create({
            'name': 'Mercancía QA cancelación', 'type': 'consu', 'is_storable': True,
            'invoice_policy': 'order', 'property_account_income_id': self.accounts['income'].id,
            'taxes_id': [Command.clear()],
        })
        order = self._sale_order(100, product=product)
        stock = self.env['stock.quant']
        location = order.warehouse_id.lot_stock_id
        stock._update_available_quantity(product, location, 4)
        order.action_confirm()
        invoice = order._create_invoices()
        self.assertEqual(stock._get_available_quantity(product, location), 3)
        with patch.object(type(order), '_sale_cancellation_fiscal_blockers', return_value=invoice):
            action = invoice.action_cancel_linked_sale()
            self.assertEqual(action['tag'], 'display_notification')
            self.assertTrue(order.sale_cancellation_pending)
            self.assertEqual(order.state, 'sale')
        invoice._resume_linked_sale_cancellation()
        self.assertEqual(order.state, 'cancel')
        self.assertEqual(invoice.state, 'cancel')
        self.assertFalse(order.sale_cancellation_pending)
        self.assertEqual(stock._get_available_quantity(product, location), 4)
        invoice._resume_linked_sale_cancellation()
        self.assertEqual(stock._get_available_quantity(product, location), 4)
