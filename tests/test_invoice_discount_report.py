import io
import json
import re
import zipfile
from unittest.mock import patch
from urllib.parse import parse_qs, urlparse

from odoo import Command, fields
from odoo.exceptions import AccessError, UserError
from odoo.tests import new_test_user
from odoo.tests.common import HttpCase, TransactionCase, tagged

from odoo.addons.entintados_pdv.controllers.invoice_discount_report import InvoiceDiscountExport
from odoo.addons.entintados_pdv.models.sale_tint import _TINT_OPERATION


class InvoiceDiscountReportCommon:

    @classmethod
    def _setup_report_data(cls):
        cls.env['loyalty.program'].search([]).active = False
        cls.env.user.group_ids |= cls.env.ref('sale.group_discount_per_so_line')
        cls.company = cls.env.company
        cls.currency = cls.company.currency_id
        cls.partner = cls.env['res.partner'].create({
            'name': 'Cliente Reporte Descuentos', 'phone': '5550001111', 'is_customer': True,
        })
        cls.product = cls._product('Pintura Reporte Descuentos', 100.0, 60.0)
        cls.report = cls.env['invoice.discount.report']

    @classmethod
    def _product(cls, name, price, cost, **values):
        return cls.env['product.product'].create({
            'name': name, 'list_price': price, 'standard_price': cost, 'invoice_policy': 'order',
            'taxes_id': [Command.clear()], **values,
        })

    def _invoice(self, lines, move_type='out_invoice', post=True, **values):
        invoice = self.env['account.move'].create({
            'move_type': move_type,
            'partner_id': self.partner.id,
            'invoice_date': fields.Date.today(),
            'invoice_line_ids': [Command.create({'tax_ids': [Command.clear()], **line}) for line in lines],
            **values,
        })
        if post:
            invoice.action_post()
        return invoice

    def _rows(self, invoice):
        self.report.invalidate_model()
        return self.report.search([('move_id', '=', invoice.id)])

    def _tint_base(self, name='Base Reporte Descuentos', price=300.0, cost=150.0):
        return self._product(
            name, price, cost, tint_role='base', is_storable=True,
            tint_base_type_id=self.env['tint.base.type'].search([('code', '=', 'W')], limit=1).id,
            tint_size_id=self.env['tint.size'].search([], limit=1).id)

    def _tint_color(self, code_number, name):
        gallery = self.env['tint.gallery'].create({'name': 'Carta Reporte Descuentos', 'code_prefix': 'QRD'})
        return self.env['tint.color'].create({
            'name': name, 'gallery_id': gallery.id, 'code_number': code_number, 'code': 'QRD%s' % code_number})

    def _tint_sale_line(self, base, snapshot, quantity=1, price=320.0):
        order = self.env['sale.order'].create({'partner_id': self.partner.id})
        snapshot = {'name': 'Azul QA', 'base_id': base.id, 'base_only': True, 'unit_price': price,
                    'currency_id': order.currency_id.id, **snapshot}
        return self.env['sale.order.line'].with_context(_tint_operation=_TINT_OPERATION).create({
            'order_id': order.id, 'product_id': base.id, 'product_uom_qty': quantity, 'price_unit': price,
            'technical_price_unit': price, 'tint_snapshot': snapshot, 'tint_container_qty': quantity,
            'price_origin': 'tint',
        })


@tagged('post_install', '-at_install')
class TestInvoiceDiscountReport(InvoiceDiscountReportCommon, TransactionCase):

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls._setup_report_data()

    def _sale_invoice(self, order):
        order.action_confirm()
        with patch.object(type(self.env['account.move']), '_l10n_mx_edi_cfdi_invoice_try_send'):
            invoice = order._create_invoices()
            invoice.action_post()
        return invoice

    def test_sale_invoice_keeps_discount_and_agreement_origin(self):
        self.env['res.partner.discount.rule'].create({
            'partner_id': self.partner.id, 'applied_on': '0_product', 'rule_type': 'discount',
            'product_id': self.product.id, 'discount': 10.0,
        })
        order = self.env['sale.order'].create({
            'partner_id': self.partner.id,
            'order_line': [Command.create({'product_id': self.product.id, 'product_uom_qty': 2})],
        })
        sale_line = order.order_line
        self.assertEqual((sale_line.discount, sale_line.pricing_rule_type), (10.0, 'product'))
        invoice = self._sale_invoice(order)
        row = self._rows(invoice)
        self.assertEqual(len(row), 1)
        self.assertEqual((row.price_original, row.price_sold), (100.0, 90.0))
        self.assertAlmostEqual(row.discount, 10.0)
        self.assertAlmostEqual(row.discount_amount, 20.0)
        self.assertAlmostEqual(row.price_subtotal, 180.0)
        self.assertAlmostEqual(row.cost, 120.0)
        self.assertEqual(row.cost_source, 'standard')
        self.assertAlmostEqual(row.margin, 60.0)
        self.assertAlmostEqual(row.margin_percent, 60.0 / 180.0)
        self.assertEqual(row.pricing_rule_type, 'product')
        self.assertEqual(row.pricing_rule_origin, sale_line.pricing_rule_origin)
        self.assertEqual(row.price_origin, sale_line.price_origin)
        self.assertEqual(row.price_origin_label, sale_line.price_origin_label)

    def test_sale_promotion_reward_is_its_own_row(self):
        program = self.env['loyalty.program'].create({
            'name': 'Promoción Reporte Descuentos', 'program_type': 'promotion', 'trigger': 'auto',
            'applies_on': 'current',
            'rule_ids': [Command.clear(), Command.create({
                'reward_point_mode': 'order', 'reward_point_amount': 1, 'minimum_qty': 1,
            })],
            'reward_ids': [Command.clear(), Command.create({
                'reward_type': 'discount', 'discount': 10, 'discount_mode': 'percent',
                'discount_applicability': 'order', 'required_points': 1,
            })],
        })
        order = self.env['sale.order'].create({
            'partner_id': self.partner.id,
            'order_line': [Command.create({'product_id': self.product.id, 'product_uom_qty': 1})],
        })
        order._update_programs_and_rewards()
        coupon = order.coupon_point_ids.coupon_id.filtered(lambda card: card.program_id == program)
        self.assertNotIn('error', order._apply_program_reward(program.reward_ids, coupon))
        reward_line = order.order_line.filtered('reward_id')
        self.assertTrue(reward_line)
        invoice = self._sale_invoice(order)
        reward_row = self._rows(invoice).filtered('is_promotion_reward')
        self.assertEqual(len(reward_row), 1)
        self.assertLess(reward_row.price_subtotal, 0)
        self.assertEqual(reward_row.promotion_reward_id, program.reward_ids)
        self.assertEqual(reward_row.pricing_rule_type, 'promo')
        self.assertEqual((reward_row.cost, reward_row.cost_source), (0.0, 'none'))
        action = reward_row.action_open_product()
        self.assertEqual((action['res_model'], action['res_id']), ('product.product', reward_line.product_id.id))

    def test_tinted_sale_line_adds_recipe_colorants_to_cost(self):
        point = self.env.ref('entintados_pdv.uom_tint_point')
        base = self._product(
            'Base Reporte Descuentos', 300.0, 150.0, tint_role='base', is_storable=True,
            tint_base_type_id=self.env['tint.base.type'].search([('code', '=', 'W')], limit=1).id,
            tint_size_id=self.env['tint.size'].search([], limit=1).id)
        colorant = self._product('Colorante Reporte Descuentos', 2.0, 0.5, tint_role='colorant',
                                 is_storable=True, uom_id=point.id)
        order = self.env['sale.order'].create({'partner_id': self.partner.id})
        snapshot = {'name': 'Azul QA', 'base_id': base.id, 'base_only': True, 'unit_price': 320.0,
                    'currency_id': order.currency_id.id, 'color_code': 'QA-AZUL',
                    'doses': [{'product_id': colorant.id, 'points': 8, 'name': colorant.display_name,
                               'unit_price': 2.0}]}
        tint_line = self.env['sale.order.line'].with_context(_tint_operation=_TINT_OPERATION).create({
            'order_id': order.id, 'product_id': base.id, 'product_uom_qty': 1, 'price_unit': 320.0,
            'technical_price_unit': 320.0, 'tint_snapshot': snapshot, 'tint_container_qty': 1,
            'price_origin': 'tint',
        })
        invoice = self._invoice([{
            'product_id': base.id, 'quantity': 1, 'price_unit': 320.0,
            'sale_line_ids': [Command.set(tint_line.ids)],
        }])
        line = invoice.invoice_line_ids
        self.assertEqual(line.historical_cost_source, 'standard')
        self.assertAlmostEqual(line.historical_cost, 154.0)
        self.assertAlmostEqual(line.historical_cost, tint_line.sudo().osel_cost_amount)
        # Sin precios de lista en la receta: base 300 y colorante 2 × 8 puntos a precio de hoy.
        rows = self._rows(invoice)
        colorant_row = rows.filtered(lambda row: row.tint_part == 'colorant')
        self.assertEqual(len(rows), 2)
        self.assertEqual(colorant_row.product_id, colorant)
        self.assertAlmostEqual(colorant_row.price_subtotal, 320.0 * 16.0 / 316.0)
        self.assertAlmostEqual(sum(rows.mapped('price_subtotal')), 320.0)
        self.assertAlmostEqual(sum(rows.mapped('cost')), 154.0)

    def _breakdown_invoice(self):
        """Entintado de 2 envases a 500 con 10 % de descuento: base 300 de lista, colorantes 100
        (A: 20 puntos a 2 = 40; B: 24 puntos a 2.5 = 60, inventariado en onzas de 48 puntos)."""
        point = self.env.ref('entintados_pdv.uom_tint_point')
        ounce = self.env.ref('entintados_pdv.uom_tint_ounce')
        base = self._tint_base()
        self.colorant_a = self._product('Colorante A Reporte Descuentos', 2.0, 0.5, tint_role='colorant',
                                        is_storable=True, uom_id=point.id)
        self.colorant_b = self._product('Colorante B Reporte Descuentos', 120.0, 48.0, tint_role='colorant',
                                        is_storable=True, uom_id=ounce.id)
        self.color = self._tint_color('0827', 'Azul QA')
        self.tint_line = self._tint_sale_line(base, {
            'base_list_price': 300.0, 'colorants_list_price': 100.0, 'color_id': self.color.id,
            'color_code': 'QA-AZUL', 'color_name': 'Azul QA',
            'doses': [
                {'product_id': self.colorant_a.id, 'points': 20, 'unit_price': 2.0},
                {'product_id': self.colorant_b.id, 'points': 24, 'unit_price': 2.5},
            ],
        }, quantity=2, price=500.0)
        self.tint_line.with_context(_tint_operation=_TINT_OPERATION).write({'pricing_rule_type': 'product', 'pricing_rule_origin': 'Acuerdo QA'})
        values = self.tint_line._prepare_invoice_line()
        self.assertEqual(values['tint_part'], 'base')
        self.assertEqual(values['tint_name'], '%s + [QA-AZUL] Azul QA' % base.display_name)
        self.assertEqual((values['tint_color_id'], values['tint_color_code']), (self.color.id, 'QA-AZUL'))
        return self._invoice([{**values, 'quantity': 2, 'price_unit': 500.0, 'discount': 10.0}])

    def _parts(self, invoice):
        rows = self._rows(invoice)
        by_product = {row.product_id: row for row in rows}
        return (rows, rows.filtered(lambda row: row.tint_part == 'base'),
                by_product[self.colorant_a], by_product[self.colorant_b])

    def test_invoice_line_keeps_tint_color(self):
        invoice = self._breakdown_invoice()
        line = invoice.invoice_line_ids
        self.color.code_number = '0999'
        self.assertNotEqual(self.color.code, 'QA-AZUL')
        self.assertEqual((line.tint_color_id, line.tint_color_code), (self.color, 'QA-AZUL'))
        refund_line = invoice._reverse_moves().invoice_line_ids
        self.assertEqual((refund_line.tint_color_id, refund_line.tint_color_code), (self.color, 'QA-AZUL'))

    def test_printed_code_comes_from_tint_color(self):
        invoice = self._breakdown_invoice()
        invoice.button_draft()
        line = invoice.invoice_line_ids
        line.product_id.default_code = 'BASE-QRD'
        self.assertEqual(invoice._mat_invoice_line_values(line)['code'], 'BASE-QRD + QA-AZUL')
        line.name = 'Pintura para fachada'
        self.assertEqual(invoice._mat_invoice_line_values(line)['code'], 'BASE-QRD + QA-AZUL')

        base = self._tint_base('Base sin entintar Reporte')
        base.default_code = 'BASE-SOLA'
        self.product.default_code = 'PROD-QRD'
        plain = self._invoice([
            {'product_id': product.id, 'name': 'Producto + [XYZ]', 'quantity': 1, 'price_unit': 100.0}
            for product in (base, self.product)], post=False)
        self.assertEqual([plain._mat_invoice_line_values(item)['code'] for item in plain.invoice_line_ids],
                         ['BASE-SOLA', 'PROD-QRD'])

    def test_tint_product_is_locked_on_draft_invoice(self):
        base = self._tint_base()
        colorant = self._product('Colorante bloqueo Reporte', 2.0, 0.5, tint_role='colorant', is_storable=True,
                                 uom_id=self.env.ref('entintados_pdv.uom_tint_point').id)
        for move_type in ('out_invoice', 'out_refund'):
            invoice = self._invoice([
                {'product_id': base.id, 'quantity': 1, 'price_unit': 300.0, 'tint_part': 'base'},
                {'product_id': colorant.id, 'quantity': 8, 'price_unit': 0.0, 'tint_part': 'colorant'},
                {'product_id': self.product.id, 'quantity': 1, 'price_unit': 100.0},
            ], move_type=move_type, post=False)
            lines = {line.product_id: line for line in invoice.invoice_line_ids}
            for product in (base, colorant):
                for new_product in (self.product.id, False):
                    with self.assertRaisesRegex(UserError, 'producto de un entintado'), self.cr.savepoint():
                        invoice.write({'invoice_line_ids': [
                            Command.update(lines[product].id, {'product_id': new_product})]})
                self.assertEqual(lines[product].product_id, product)
            lines[base].write({'product_id': base.id, 'name': 'Pintura para fachada'})
            self.assertEqual((lines[base].name, lines[base].tint_part), ('Pintura para fachada', 'base'))
            lines[self.product].product_id = self._product('Otro producto Reporte', 100.0, 60.0)
            invoice.write({'invoice_line_ids': [Command.delete(lines[base].id)]})
            self.assertEqual(len(invoice.invoice_line_ids), 2)

    def test_tinted_sale_line_breaks_down_colorants(self):
        invoice = self._breakdown_invoice()
        line = invoice.invoice_line_ids
        rows, base_row, row_a, row_b = self._parts(invoice)
        self.assertEqual(len(rows), 3)
        self.assertEqual(rows.mapped('tint_part').count('colorant'), 2)
        self.assertEqual(set(rows.mapped('tint_name')), {line.tint_name})
        self.assertTrue(all(rows.mapped('is_tint')))
        self.assertEqual(rows.move_line_id, line)
        self.assertEqual(
            [(row.price_subtotal, row.discount_amount, row.discount) for row in (base_row, row_a, row_b)],
            [(675.0, -75.0, -12.5), (90.0, -10.0, -12.5), (135.0, -15.0, -12.5)])
        self.assertAlmostEqual(sum(rows.mapped('price_subtotal')), -line.balance)
        self.assertEqual((base_row.quantity, base_row.price_original, base_row.price_sold), (2.0, 300.0, 337.5))
        self.assertEqual((row_a.quantity, row_a.product_uom_id, row_a.price_original, row_a.price_sold),
                         (40.0, self.env.ref('entintados_pdv.uom_tint_point'), 2.0, 2.25))
        self.assertAlmostEqual(row_b.quantity, 1.0)
        self.assertEqual(row_b.product_uom_id, self.env.ref('entintados_pdv.uom_tint_ounce'))
        self.assertEqual((row_b.price_original, row_b.price_sold), (120.0, 135.0))
        self.assertEqual([(row.cost, row.cost_source) for row in (base_row, row_a, row_b)],
                         [(300.0, 'standard'), (20.0, 'standard'), (48.0, 'standard')])
        self.assertAlmostEqual(sum(rows.mapped('cost')), line.historical_cost)
        self.assertAlmostEqual(line.historical_cost, self.tint_line.sudo().osel_cost_amount)
        self.assertAlmostEqual(sum(rows.mapped('margin')), 900.0 - 368.0)
        for row in (row_a, row_b):
            self.assertEqual(
                (row.price_origin, row.pricing_rule_type, row.pricing_rule_origin),
                (line.price_origin, 'product', 'Acuerdo QA'))
            action = row.action_open_product()
            self.assertEqual((action['res_model'], action['res_id']), ('product.product', row.product_id.id))
            self.assertEqual(row.action_open_move()['res_id'], invoice.id)
        self.assertEqual(self.report.search([('id', 'in', row_b.ids)]), row_b)
        self.assertEqual(self.report.search([('move_id', '=', invoice.id), ('is_tint', '=', True)]), rows)
        groups = self.report._read_group([('move_id', '=', invoice.id)], ['tint_name'], ['__count'])
        self.assertEqual(groups, [(line.tint_name, 3)])

    def test_tinted_credit_notes_break_down_colorants(self):
        invoice = self._breakdown_invoice()
        refund = invoice._reverse_moves([{'invoice_date': fields.Date.today()}])
        refund.action_post()
        rows, base_row, row_a, row_b = self._parts(refund)
        self.assertEqual(len(rows), 3)
        self.assertEqual([row.price_subtotal for row in (base_row, row_a, row_b)], [-675.0, -90.0, -135.0])
        self.assertEqual([row.cost for row in (base_row, row_a, row_b)], [-300.0, -20.0, -48.0])
        self.assertEqual((base_row.quantity, row_a.quantity), (-2.0, -40.0))
        self.assertEqual([(row.discount, row.discount_amount) for row in (base_row, row_a, row_b)],
                         [(-12.5, 75.0), (-12.5, 10.0), (-12.5, 15.0)])
        partial = invoice._reverse_moves([{'invoice_date': fields.Date.today()}])
        partial.invoice_line_ids.quantity = 1
        partial.action_post()
        rows, base_row, row_a, row_b = self._parts(partial)
        self.assertEqual([row.price_subtotal for row in (base_row, row_a, row_b)], [-337.5, -45.0, -67.5])
        self.assertEqual([row.cost for row in (base_row, row_a, row_b)], [-150.0, -10.0, -24.0])
        self.assertAlmostEqual(row_b.quantity, -0.5)

    def test_tinted_repost_recaptures_colorant_cost(self):
        invoice = self._breakdown_invoice()
        self.colorant_a.standard_price = 1.0
        invoice.button_draft()
        invoice.action_post()
        _rows, base_row, row_a, _row_b = self._parts(invoice)
        self.assertEqual((base_row.cost, row_a.cost), (300.0, 40.0))
        self.assertAlmostEqual(invoice.invoice_line_ids.historical_cost, 388.0)

    def test_cogs_cost_is_kept_after_standard_price_changes(self):
        accounts = self.env['account.account'].search([('company_ids', 'in', self.company.id)])
        expense = accounts.filtered(lambda account: account.account_type == 'expense')[:1]
        stock = accounts.filtered(lambda account: account.account_type == 'asset_current')[:1]
        category = self.env['product.category'].create({
            'name': 'Categoría perpetua Reporte Descuentos',
            'property_valuation': 'real_time',
            'property_cost_method': 'standard',
            'property_stock_valuation_account_id': stock.id,
            'property_account_expense_categ_id': expense.id,
        })
        product = self._product('Producto perpetuo Reporte Descuentos', 100.0, 40.0,
                                is_storable=True, categ_id=category.id)
        invoice = self._invoice([{'product_id': product.id, 'quantity': 3, 'price_unit': 100.0}])
        line = invoice.invoice_line_ids
        self.assertTrue(invoice.line_ids.filtered(lambda item: item.cogs_origin_id == line))
        self.assertEqual(line.historical_cost_source, 'cogs')
        self.assertAlmostEqual(line.historical_cost, 120.0)
        product.standard_price = 90.0
        row = self._rows(invoice)
        self.assertAlmostEqual(row.cost, 120.0)
        self.assertAlmostEqual(row.margin, 180.0)

    def test_standard_cost_uses_line_uom(self):
        dozen = self.env.ref('uom.product_uom_dozen')
        invoice = self._invoice([{
            'product_id': self.product.id, 'quantity': 2, 'price_unit': 1000.0,
            'product_uom_id': dozen.id,
        }])
        row = self._rows(invoice)
        self.assertEqual(row.cost_source, 'standard')
        self.assertAlmostEqual(row.cost, 60.0 * 12 * 2)
        self.assertEqual(row.product_uom_id, dozen)

    def test_manual_invoice_has_no_origin(self):
        invoice = self._invoice([{'product_id': self.product.id, 'quantity': 1, 'price_unit': 100.0}])
        row = self._rows(invoice)
        self.assertFalse(row.price_origin)
        self.assertFalse(row.pricing_rule_type)
        self.assertFalse(row.is_promotion_reward)
        self.assertEqual((row.tint_part, row.tint_name, row.is_tint), ('product', False, False))
        self.assertEqual(row.move_line_id, invoice.invoice_line_ids)

    def test_credit_note_is_negative_and_keeps_origin(self):
        invoice = self._invoice([{
            'product_id': self.product.id, 'quantity': 2, 'price_unit': 100.0, 'discount': 10.0,
        }])
        invoice.invoice_line_ids.write({'pricing_rule_type': 'manual', 'price_origin': 'manual'})
        refund = invoice._reverse_moves([{'invoice_date': fields.Date.today()}])
        refund.action_post()
        row = self._rows(refund)
        self.assertEqual(row.move_type, 'out_refund')
        self.assertAlmostEqual(row.quantity, -2.0)
        self.assertEqual((row.price_original, row.price_sold), (100.0, 90.0))
        self.assertAlmostEqual(row.discount, 10.0)
        self.assertAlmostEqual(row.discount_amount, -20.0)
        self.assertAlmostEqual(row.price_subtotal, -180.0)
        self.assertAlmostEqual(row.cost, -120.0)
        self.assertAlmostEqual(row.margin, -60.0)
        self.assertEqual((row.pricing_rule_type, row.price_origin), ('manual', 'manual'))

    def _assert_discount(self, row, original, sold, discount, amount):
        self.assertAlmostEqual(row.price_original, original)
        self.assertAlmostEqual(row.price_sold, sold)
        self.assertAlmostEqual(row.discount, discount)
        self.assertAlmostEqual(row.discount_amount, amount)

    def _sale_row(self, quantity=1, line_values=None, **order_values):
        order = self.env['sale.order'].create({
            'partner_id': self.partner.id,
            'order_line': [Command.create({'product_id': self.product.id, 'product_uom_qty': quantity})],
            **order_values,
        })
        if line_values:
            order.order_line.write(line_values)
        return self._rows(self._sale_invoice(order))

    def test_fixed_price_shows_original_sold_and_type(self):
        self.env['res.partner.discount.rule'].create({
            'partner_id': self.partner.id, 'applied_on': '0_product', 'rule_type': 'fixed_price',
            'product_id': self.product.id, 'fixed_price': 70.0,
        })
        row = self._sale_row(quantity=2)
        self._assert_discount(row, 100.0, 70.0, 30.0, 60.0)
        self.assertEqual((row.price_origin, row.pricing_rule_type), ('fixed_price', 'fixed_price'))

    def test_origin_after_leaving_promotion_or_agreement(self):
        """La factura toma el acuerdo con el que quedó la venta, no el que tenía antes."""
        reward = self.env['loyalty.program'].create({
            'name': 'Promo Reporte', 'program_type': 'promotion', 'trigger': 'auto', 'applies_on': 'current',
            'rule_ids': [Command.clear(), Command.create({'reward_point_mode': 'order', 'reward_point_amount': 1})],
            'reward_ids': [Command.clear(), Command.create({
                'reward_type': 'discount', 'discount_mode': 'percent', 'discount': 20.0,
                'discount_applicability': 'specific', 'discount_product_ids': [Command.set(self.product.ids)],
                'required_points': 1})],
        }).reward_ids

        def quote():
            return self.env['sale.order'].create({
                'partner_id': self.partner.id,
                'order_line': [Command.create({
                    'product_id': self.product.id, 'product_uom_id': self.env.ref('uom.product_uom_dozen').id})],
            })

        order = quote()
        order.order_line.action_set_line_promotion(reward.id)
        self.env['res.partner.discount.rule'].create({
            'partner_id': self.partner.id, 'applied_on': '0_product', 'rule_type': 'fixed_price',
            'product_id': self.product.id, 'fixed_price': 70.0,
        })
        order.order_line.action_set_line_promotion(False)
        row = self._rows(self._sale_invoice(order))
        self._assert_discount(row, 1200.0, 840.0, 30.0, 360.0)
        self.assertEqual((row.price_origin, row.pricing_rule_type), ('fixed_price', 'fixed_price'))

        order = quote()
        self.assertEqual(order.order_line.price_origin, 'fixed_price')
        order.write({'partner_id': self.partner.copy({'name': 'Cliente sin acuerdo'}).id})
        row = self._rows(self._sale_invoice(order))
        self._assert_discount(row, 1200.0, 1200.0, 0.0, 0.0)
        self.assertEqual((row.price_origin, row.pricing_rule_type), ('list', 'none'))

    def test_pricelist_and_agreement_add_up(self):
        pricelist = self.env['product.pricelist'].create({
            'name': 'Tarifa Reporte Descuentos', 'currency_id': self.currency.id,
            'item_ids': [Command.create({
                'applied_on': '0_product_variant', 'product_id': self.product.id,
                'compute_price': 'fixed', 'fixed_price': 90.0})],
        })
        row = self._sale_row(quantity=2, pricelist_id=pricelist.id)
        self._assert_discount(row, 100.0, 90.0, 10.0, 20.0)
        self.env['res.partner.discount.rule'].create({
            'partner_id': self.partner.id, 'applied_on': '0_product', 'rule_type': 'discount',
            'product_id': self.product.id, 'discount': 10.0,
        })
        row = self._sale_row(quantity=2, pricelist_id=pricelist.id)
        self._assert_discount(row, 100.0, 81.0, 19.0, 38.0)
        self.assertEqual((row.price_origin, row.pricing_rule_type), ('pricelist', 'product'))

    def test_manual_discount_and_overprice(self):
        row = self._sale_row(line_values={'discount': 5.0})
        self._assert_discount(row, 100.0, 95.0, 5.0, 5.0)
        self.assertEqual(row.pricing_rule_type, 'manual')
        row = self._sale_row(line_values={'price_unit': 120.0})
        self._assert_discount(row, 100.0, 120.0, -20.0, -20.0)
        self.assertEqual(row.price_origin, 'manual')

    def test_order_promotion_is_spread_on_its_lines(self):
        reward = self.env['loyalty.program'].create({
            'name': 'Promoción de pedido Reporte Descuentos', 'program_type': 'promotion', 'trigger': 'auto',
            'applies_on': 'current',
            'rule_ids': [Command.clear(), Command.create({'reward_point_mode': 'order', 'reward_point_amount': 1})],
            'reward_ids': [Command.clear(), Command.create({
                'reward_type': 'discount', 'discount': 10, 'discount_mode': 'percent',
                'discount_applicability': 'order'})],
        }).reward_ids
        order = self.env['sale.order'].create({
            'partner_id': self.partner.id,
            'order_line': [Command.create({'product_id': self.product.id, 'product_uom_qty': 1}),
                           Command.create({'product_id': self._product('Otro', 50.0, 10.0).id})],
        })
        order.order_line.write({'discount': 10.0, 'promo_reward_id': reward.id})
        order.order_line.write({'pricing_rule_type': 'promo'})
        rows = self._rows(self._sale_invoice(order))
        self.assertEqual(sorted(rows.mapped('price_original')), [50.0, 100.0])
        self.assertEqual(set(rows.mapped('discount')), {10.0})
        self.assertEqual(set(rows.mapped('pricing_rule_type')), {'promo'})
        self.assertFalse(any(rows.mapped('is_promotion_reward')))

    def test_combo_item_compares_with_its_own_price(self):
        row = self._rows(self._invoice([{
            'product_id': self.product.id, 'quantity': 1, 'price_unit': 50.0,
            'original_price_unit': 60.0, 'original_price_captured': True, 'price_origin': 'combo'}]))
        self._assert_discount(row, 60.0, 50.0, 16.67, 10.0)

    def test_native_reward_and_payment_programs(self):
        def reward_row(program_type, original=0.0, price=-50.0, discount=0.0):
            reward = self.env['loyalty.program'].create({
                'name': 'Programa %s' % program_type, 'program_type': program_type,
                'reward_ids': [Command.clear(), Command.create({
                    'reward_type': 'discount', 'discount': 50, 'discount_mode': 'per_order'})],
            }).reward_ids
            invoice = self._invoice([
                {'product_id': self.product.id, 'quantity': 1, 'price_unit': 100.0},
                {'product_id': self.product.id, 'quantity': 1, 'price_unit': price, 'discount': discount,
                 'promotion_reward_id': reward.id, 'original_price_unit': original,
                 'original_price_captured': True}])
            return self._rows(invoice).filtered('is_promotion_reward')

        self._assert_discount(reward_row('promo_code'), 0.0, -50.0, 0.0, 50.0)
        for program_type in ('gift_card', 'ewallet'):
            self._assert_discount(reward_row(program_type), 0.0, -50.0, 0.0, 0.0)
        # Producto de regalo.
        self._assert_discount(reward_row('promotion', original=100.0, price=100.0, discount=100.0),
                              100.0, 0.0, 100.0, 100.0)

    def test_list_price_and_direct_invoice(self):
        row = self._sale_row(quantity=2)
        self._assert_discount(row, 100.0, 100.0, 0.0, 0.0)
        self.assertEqual((row.price_origin, row.pricing_rule_type), ('list', 'none'))
        direct = self._rows(self._invoice([{'product_id': self.product.id, 'quantity': 2, 'price_unit': 80.0}]))
        self._assert_discount(direct, 100.0, 80.0, 20.0, 40.0)
        self.assertEqual((direct.price_origin, direct.pricing_rule_type), (False, False))

    def test_product_without_list_price_has_no_discount(self):
        free = self._product('Sin lista Reporte Descuentos', 0.0, 10.0)
        row = self._rows(self._invoice([{'product_id': free.id, 'quantity': 2, 'price_unit': 30.0}]))
        self._assert_discount(row, 0.0, 30.0, 0.0, 0.0)

    def test_adjustment_note_is_not_a_discount(self):
        product = self.env['account.move']._reajuste_product()
        refund = self._invoice([{'product_id': product.id, 'quantity': 1, 'price_unit': 80.0}],
                               move_type='out_refund')
        self._assert_discount(self._rows(refund), 0.0, 80.0, 0.0, 0.0)

    def test_register_tint_keeps_its_price_on_the_base(self):
        base = self._tint_base('Base caja Reporte Descuentos')
        rows = self._rows(self._invoice([
            {'product_id': base.id, 'quantity': 2, 'price_unit': 500.0, 'discount': 10.0, 'tint_part': 'base',
             'original_price_unit': 400.0, 'original_price_captured': True},
            {'product_id': self.product.id, 'quantity': 40, 'price_unit': 0.0, 'tint_part': 'colorant'}]))
        self._assert_discount(rows.filtered(lambda row: row.tint_part == 'base'), 400.0, 450.0, -12.5, -100.0)
        self._assert_discount(rows.filtered(lambda row: row.tint_part == 'colorant'), 0.0, 0.0, 0.0, 0.0)

    def test_excluded_documents_and_lines(self):
        line = {'product_id': self.product.id, 'quantity': 1, 'price_unit': 100.0}
        draft = self._invoice([line], post=False)
        cancelled = self._invoice([line])
        cancelled.button_draft()
        cancelled.button_cancel()
        bill = self._invoice([line], move_type='in_invoice')
        downpayment = self._invoice([line])
        downpayment.invoice_line_ids.is_downpayment = True
        # Una factura de anticipo real exige su cuenta de anticipos: solo se marca el documento.
        advance = self._invoice([line])
        self.env.cr.execute('UPDATE account_move SET advance_document = TRUE WHERE id = %s', [advance.id])
        advance.invalidate_recordset(['advance_document'])
        for move in (draft, cancelled, bill, downpayment, advance):
            self.assertFalse(self._rows(move), move.display_name)

    def test_foreign_currency_is_reported_in_company_currency(self):
        foreign = self.env['res.currency'].with_context(active_test=False).search(
            [('id', '!=', self.currency.id), ('name', 'in', ('USD', 'EUR'))], limit=1)
        foreign.active = True
        self.env['res.currency.rate'].create({
            'currency_id': foreign.id, 'company_id': self.company.id,
            'name': fields.Date.today(), 'rate': 0.05,
        })
        invoice = self._invoice([{'product_id': self.product.id, 'quantity': 2, 'price_unit': 10.0,
                                  'discount': 10.0}], currency_id=foreign.id)
        line = invoice.invoice_line_ids
        row = self._rows(invoice)
        self.assertEqual(row.currency_id, self.currency)
        self.assertAlmostEqual(row.price_subtotal, -line.balance)
        self.assertAlmostEqual(row.price_subtotal, 360.0)
        # Lista 100 en la moneda de la compañía, vendido a 10 (200) menos 10 %.
        self.assertEqual((row.price_original, row.price_sold), (100.0, 180.0))
        self.assertEqual((row.discount, row.discount_amount), (-80.0, -160.0))

    def test_repost_recaptures_cost(self):
        invoice = self._invoice([{'product_id': self.product.id, 'quantity': 1, 'price_unit': 100.0}])
        self.assertAlmostEqual(self._rows(invoice).cost, 60.0)
        self.product.standard_price = 70.0
        self.assertAlmostEqual(self._rows(invoice).cost, 60.0)
        invoice.button_draft()
        invoice.action_post()
        self.assertAlmostEqual(self._rows(invoice).cost, 70.0)

    def test_pos_invoice_lines_copy_origin(self):
        cash_journal = self.env['account.journal'].search([
            ('type', '=', 'cash'), ('company_id', '=', self.company.id)], limit=1)
        cash = self.env['pos.payment.method'].create({
            'name': 'Efectivo Reporte Descuentos', 'journal_id': cash_journal.id,
        })
        config = self.env['pos.config'].create({
            'name': 'Caja Reporte Descuentos', 'payment_method_ids': [Command.set(cash.ids)],
        })
        session = self.env['pos.session'].create({'config_id': config.id, 'state': 'opened'})
        order = self.env['pos.order'].create({
            'session_id': session.id, 'partner_id': self.partner.id,
            'amount_tax': 0.0, 'amount_total': 90.0, 'amount_paid': 0.0, 'amount_return': 0.0,
            'lines': [Command.create({
                'product_id': self.product.id, 'qty': 1, 'price_unit': 100.0, 'discount': 10.0,
                'price_subtotal': 90.0, 'price_subtotal_incl': 90.0,
                'price_origin': 'pricelist', 'price_origin_label': 'Tarifa QA',
                'pricing_rule_type': 'product', 'pricing_rule_origin': 'Acuerdo QA',
                'original_price_unit': 120.0,
            })],
        })
        values = [command[2] for command in order._prepare_invoice_lines('out_invoice')
                  if command[2].get('product_id')]
        self.assertEqual(len(values), 1)
        self.assertEqual(
            {key: values[0][key] for key in ('price_origin', 'price_origin_label', 'pricing_rule_type',
                                             'pricing_rule_origin', 'promotion_reward_id')},
            {'price_origin': 'pricelist', 'price_origin_label': 'Tarifa QA', 'pricing_rule_type': 'product',
             'pricing_rule_origin': 'Acuerdo QA', 'promotion_reward_id': False},
        )
        self.assertEqual(
            (values[0]['original_price_unit'], values[0]['original_price_captured']), (120.0, True))

    def test_pos_invoice_lines_mark_tint_parts(self):
        point = self.env.ref('entintados_pdv.uom_tint_point')
        base = self._tint_base('Base PDV Reporte Descuentos')
        colorant = self._product('Colorante PDV Reporte Descuentos', 2.0, 0.5, tint_role='colorant',
                                 is_storable=True, uom_id=point.id)
        color = self._tint_color('0828', 'Azul PDV QA')
        cash_journal = self.env['account.journal'].search([
            ('type', '=', 'cash'), ('company_id', '=', self.company.id)], limit=1)
        cash = self.env['pos.payment.method'].create({
            'name': 'Efectivo Entintado Reporte', 'journal_id': cash_journal.id,
        })
        config = self.env['pos.config'].create({
            'name': 'Caja Entintado Reporte', 'payment_method_ids': [Command.set(cash.ids)],
        })
        session = self.env['pos.session'].create({'config_id': config.id, 'state': 'opened'})
        line_values = {'qty': 1, 'discount': 0.0, 'price_subtotal': 0.0, 'price_subtotal_incl': 0.0}
        order = self.env['pos.order'].create({
            'session_id': session.id, 'partner_id': self.partner.id,
            'amount_tax': 0.0, 'amount_total': 400.0, 'amount_paid': 0.0, 'amount_return': 0.0,
            'lines': [
                Command.create({**line_values, 'product_id': base.id, 'price_unit': 300.0,
                                'price_subtotal': 300.0, 'price_subtotal_incl': 300.0,
                                'tint_color_code': 'QA-PDV', 'tint_color_name': 'Azul caja QA',
                                'tint_color_id': color.id}),
                Command.create({**line_values, 'product_id': self.product.id, 'price_unit': 100.0,
                                'price_subtotal': 100.0, 'price_subtotal_incl': 100.0}),
            ],
        })
        base_line = order.lines.filtered(lambda line: line.product_id == base)
        self.env['pos.order.line'].create({
            **line_values, 'order_id': order.id, 'product_id': colorant.id, 'qty': 8,
            'price_unit': 0.0, 'combo_parent_id': base_line.id,
        })
        values = {command[2]['product_id']: command[2] for command in order._prepare_invoice_lines('out_invoice')
                  if command[2].get('product_id')}
        name = '%s + [QA-PDV] Azul caja QA' % base.display_name
        self.assertEqual((values[base.id]['tint_part'], values[base.id]['tint_name']), ('base', name))
        self.assertEqual((values[colorant.id]['tint_part'], values[colorant.id]['tint_name']), ('colorant', name))
        self.assertEqual((values[self.product.id]['tint_part'], values[self.product.id]['tint_name']),
                         (False, False))
        self.assertEqual(
            [(values[product.id]['tint_color_id'], values[product.id]['tint_color_code'])
             for product in (base, colorant, self.product)],
            [(color.id, 'QA-PDV'), (False, False), (False, False)])
        self.assertEqual(values[base.id]['price_unit'], 300.0)

    def test_access_and_company_rule(self):
        invoice = self._invoice([{'product_id': self.product.id, 'quantity': 1, 'price_unit': 100.0}])
        salesman = new_test_user(self.env, 'descuentos_vendedor', groups='sales_team.group_sale_salesman')
        with self.assertRaises(AccessError):
            self.report.with_user(salesman).search([('move_id', '=', invoice.id)])
        manager = new_test_user(self.env, 'descuentos_gerente', groups='sales_team.group_sale_manager')
        self.assertEqual(len(self.report.with_user(manager).search([('move_id', '=', invoice.id)])), 1)
        other_company = self.env['res.company'].create({'name': 'Otra compañía Reporte Descuentos'})
        manager.company_ids |= other_company
        rows = self.report.with_user(manager).with_context(allowed_company_ids=other_company.ids)
        self.assertFalse(rows.search([('move_id', '=', invoice.id)]))

    def test_open_invoice_and_product_from_row(self):
        invoice = self._invoice([{'product_id': self.product.id, 'quantity': 2, 'price_unit': 100.0}])
        refund = invoice._reverse_moves([{'invoice_date': fields.Date.today()}])
        refund.action_post()
        manager = new_test_user(self.env, 'descuentos_abrir', groups='sales_team.group_sale_manager')
        for move in invoice | refund:
            row = self._rows(move).with_user(manager)
            action = row.action_open_move()
            self.assertEqual((action['res_model'], action['res_id']), ('account.move', move.id))
            action = row.action_open_product()
            self.assertEqual((action['res_model'], action['res_id']), ('product.product', self.product.id))
        salesman = new_test_user(self.env, 'descuentos_sin_reporte', groups='sales_team.group_sale_salesman')
        row = self._rows(invoice).with_user(salesman)
        with self.assertRaises(AccessError):
            row.action_open_move()
        with self.assertRaises(AccessError):
            row.action_open_product()

    def test_export_tint_rows(self):
        invoice = self._breakdown_invoice()
        _rows, _base_row, row_a, _row_b = self._parts(invoice)
        query = parse_qs(urlparse(row_a.action_export_excel()['url']).query)
        domain = json.loads(query['domain'][0])
        self.assertEqual(self.report.search(domain), row_a)
        content = InvoiceDiscountExport()._workbook(row_a)
        with zipfile.ZipFile(io.BytesIO(content)) as book:
            strings = book.read('xl/sharedStrings.xml').decode()
            sheet = book.read('xl/worksheets/sheet1.xml').decode()
        self.assertIn('Colorante', strings)
        self.assertIn(invoice.invoice_line_ids.tint_name, strings)
        # 25 columnas (A..Y) y la fila de totales en la fila 3.
        self.assertIn('ref="A1:Y2"', sheet)
        totals = sheet[sheet.index('<row r="3"'):]
        self.assertEqual(re.findall(r'<c r="([A-Z]+)3"', totals), ['A', 'N', 'O', 'P', 'Q', 'R', 'S', 'U', 'V'])

    def test_export_columns_match_their_values(self):
        invoice = self._invoice([
            {'product_id': self.product.id, 'quantity': 2, 'price_unit': 80.0, 'discount': 10.0},
            {'product_id': self.product.id, 'quantity': 1, 'price_unit': 100.0}])
        rows = self._rows(invoice).sorted('discount', reverse=True)
        content = InvoiceDiscountExport()._workbook(rows)
        with zipfile.ZipFile(io.BytesIO(content)) as book:
            sheet = book.read('xl/worksheets/sheet1.xml').decode()
            strings = re.findall(r'<si><t[^>]*>(.*?)</t></si>', book.read('xl/sharedStrings.xml').decode())
        cells = {name: float(value) for name, value in re.findall(r'<c r="([A-Z]+\d+)"[^>]*><v>(.*?)</v>', sheet)}
        expected = {
            'K': ('Cantidad', 2.0, None), 'L': ('Precio original', 100.0, None),
            'M': ('Precio vendido', 72.0, None), 'N': ('Descuento (%)', 28.0, 18.67),
            'O': ('Importe del descuento', 56.0, 56.0), 'P': ('Importe original sin impuestos', 200.0, 300.0),
            'Q': ('Descuento sin impuestos', 56.0, 56.0), 'R': ('Subtotal', 144.0, 244.0),
            'S': ('Costo', 120.0, 180.0), 'U': ('Margen', 24.0, 64.0),
            'V': ('Margen (%)', 24.0 / 144.0, 64.0 / 244.0),
        }
        for column, (label, value, total) in expected.items():
            with self.subTest(column=label):
                self.assertEqual(strings[int(cells[column + '1'])], label)
                self.assertAlmostEqual(cells[column + '2'], value)
                if total is None:
                    self.assertNotIn(column + '4', cells)
                else:
                    self.assertAlmostEqual(cells[column + '4'], total)

    def test_export_selection_and_workbook(self):
        invoice = self._invoice([{'product_id': self.product.id, 'quantity': 2, 'price_unit': 100.0,
                                  'discount': 10.0}])
        rows = self._rows(invoice)
        action = rows.action_export_excel()
        self.assertEqual(action['target'], 'download')
        query = parse_qs(urlparse(action['url']).query)
        self.assertEqual(json.loads(query['domain'][0]), [['id', 'in', rows.ids]])
        content = InvoiceDiscountExport()._workbook(rows)
        with zipfile.ZipFile(io.BytesIO(content)) as book:
            strings = book.read('xl/sharedStrings.xml').decode()
        for label in ('Fecha', 'Importe del descuento', 'Fuente del costo', 'Detalle', 'Total',
                      invoice.name, 'Costo estándar', 'Sin origen', 'Entintado', 'Parte', 'Producto'):
            self.assertIn(label, strings)
        empty = InvoiceDiscountExport()._workbook(self.report.browse())
        with zipfile.ZipFile(io.BytesIO(empty)) as book:
            self.assertIn('Sin facturas para los filtros seleccionados.',
                          book.read('xl/sharedStrings.xml').decode())


@tagged('post_install', '-at_install')
class TestInvoiceDiscountReportDownload(InvoiceDiscountReportCommon, HttpCase):

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls._setup_report_data()

    def _download(self, login):
        self.authenticate(login, login)
        return self.url_open('/entintados_pdv/invoice-discounts/xlsx?domain=[]&companies=[]')

    def test_download_requires_report_groups(self):
        new_test_user(self.env, 'descuentos_sin_grupo', groups='sales_team.group_sale_salesman')
        self.assertEqual(self._download('descuentos_sin_grupo').status_code, 403)
        new_test_user(self.env, 'descuentos_contador', groups='account.group_account_manager')
        response = self._download('descuentos_contador')
        self.assertEqual(response.status_code, 200)
        self.assertIn('spreadsheetml', response.headers['Content-Type'])
        self.assertTrue(response.content.startswith(b'PK'))
