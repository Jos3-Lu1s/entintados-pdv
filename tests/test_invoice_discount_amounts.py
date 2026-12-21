import io
import re
import zipfile
from unittest.mock import patch

from odoo import Command, fields
from odoo.tests.common import TransactionCase, tagged

from odoo.addons.entintados_pdv.controllers.invoice_discount_report import COLUMNS, InvoiceDiscountExport

from .test_invoice_discount_report import InvoiceDiscountReportCommon

AMOUNTS = ('quantity', 'price_subtotal', 'discount_amount', 'original_subtotal', 'discount_untaxed', 'cost', 'margin')


@tagged('post_install', '-at_install')
class TestInvoiceDiscountAmounts(InvoiceDiscountReportCommon, TransactionCase):
    """Descuento, costo y margen del reporte, por fila y agrupados."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls._setup_report_data()
        cls.startClassPatcher(patch.object(
            cls.env.registry['account.move'], '_l10n_mx_edi_cfdi_invoice_try_send'))

    def _sale(self, product, quantity=1, line_values=None, **values):
        order = self.env['sale.order'].create({
            'partner_id': self.partner.id,
            'order_line': [Command.create({
                'product_id': product.id, 'product_uom_qty': quantity, **(line_values or {})})],
            **values,
        })
        order.action_confirm()
        return order

    def _sale_invoice(self, order):
        invoice = order._create_invoices()
        invoice.action_post()
        return invoice

    def _reverse(self, invoice, quantity=None):
        refund = invoice._reverse_moves([{'invoice_date': fields.Date.today()}])
        if quantity:
            refund.invoice_line_ids.quantity = quantity
        refund.action_post()
        return refund

    def _perpetual_product(self, name, price, cost):
        accounts = self.env['account.account'].search([('company_ids', 'in', self.company.id)])
        category = self.env['product.category'].create({
            'name': 'Categoría perpetua', 'property_valuation': 'real_time', 'property_cost_method': 'standard',
            'property_stock_valuation_account_id': accounts.filtered(
                lambda account: account.account_type == 'asset_current')[:1].id,
            'property_account_expense_categ_id': accounts.filtered(
                lambda account: account.account_type == 'expense')[:1].id,
        })
        return self._product(name, price, cost, is_storable=True, categ_id=category.id)

    def _stock(self, products):
        location = self.env['stock.warehouse'].search([('company_id', '=', self.company.id)], limit=1).lot_stock_id
        for product in products:
            self.env['stock.quant']._update_available_quantity(product, location, 1000)
        # Publicar con impuestos exige la clave del SAT del producto de la nota.
        self.env['account.move']._reajuste_product().unspsc_code_id = self.env['product.unspsc.code'].search(
            [], limit=1)

    def _deliver(self, picking):
        for move in picking.move_ids:
            move.quantity = move.product_uom_qty
            move.picked = True
        picking.with_context(skip_backorder=True, skip_sms=True).button_validate()
        self.assertEqual(picking.state, 'done')

    def _return(self, order, share):
        """Devuelve la parte indicada de lo entregado y publica su nota de crédito."""
        delivery = order.picking_ids.filtered(lambda picking: picking.picking_type_code == 'outgoing')
        if delivery.state != 'done':
            self._deliver(delivery)
        wizard = self.env['stock.return.picking'].create({'picking_id': delivery.id})
        for line in wizard.product_return_moves:
            line.quantity = line.move_id.quantity * share
        picking = wizard._create_return()
        self._deliver(picking)
        note = picking.return_credit_note_ids
        note.action_post()
        return note

    def _reward(self, program_type='promo_code', amount=50):
        return self.env['loyalty.program'].create({
            'name': 'Programa %s' % program_type, 'program_type': program_type,
            'reward_ids': [Command.clear(), Command.create({
                'reward_type': 'discount', 'discount': amount, 'discount_mode': 'per_order'})],
        }).reward_ids

    def _reward_line(self, reward, amount):
        return {'product_id': reward.discount_line_product_id.id, 'quantity': 1, 'price_unit': -amount,
                'promotion_reward_id': reward.id, 'original_price_captured': True}

    def _tax(self, price_include):
        return self.env['account.tax'].create({
            'name': 'IVA %s' % price_include, 'amount': 16, 'type_tax_use': 'sale',
            'price_include_override': price_include})

    def _assert_net_zero(self, rows):
        self.assertTrue(rows)
        for name in AMOUNTS:
            self.assertAlmostEqual(sum(rows.mapped(name)), 0.0, msg=name)

    def _group(self, moves):
        [percentages] = self.report._read_group(
            [('move_id', 'in', moves.ids)], [], ['discount:avg', 'margin_percent:avg'])
        return percentages

    # --- Precio original --------------------------------------------------

    def test_prices_with_many_decimals_show_no_discount(self):
        cents = self._product('Milésimas', 0.125, 0.05)
        kilo = self._product('Kilo', 45.55, 20.0, uom_id=self.env.ref('uom.product_uom_kgm').id)
        gram = {'product_uom_id': self.env.ref('uom.product_uom_gram').id}
        for product, quantity, values, price, discount in (
            (cents, 12000, {}, 0.125, 0.0), (kilo, 500, gram, 0.04555, 0.0),
            (kilo, 500, {**gram, 'discount': 10.0}, 0.04555, 10.0),
        ):
            with self.subTest(product=product.name, discount=discount):
                row = self._rows(self._sale_invoice(self._sale(product, quantity, values)))
                self.assertAlmostEqual(row.price_original, price)
                self.assertAlmostEqual(row.price_sold, price * (1 - discount / 100))
                self.assertAlmostEqual(row.discount, discount)
                self.assertAlmostEqual(row.discount_amount, price * quantity * discount / 100)

    def test_inexact_currency_rate_keeps_the_percentage(self):
        foreign = self.env['res.currency'].with_context(active_test=False).search(
            [('id', '!=', self.currency.id), ('name', 'in', ('USD', 'EUR'))], limit=1)
        foreign.active = True
        self.env['res.currency.rate'].create({
            'currency_id': foreign.id, 'company_id': self.company.id,
            'name': fields.Date.today(), 'rate': 1 / 18.37})
        pricelist = self.env['product.pricelist'].create({'name': 'Otra moneda', 'currency_id': foreign.id})
        row = self._rows(self._sale_invoice(self._sale(self.product, 1000, pricelist_id=pricelist.id)))
        self.assertEqual((row.discount, row.discount_untaxed), (0.0, 0.0))
        self.env['res.partner.discount.rule'].create({
            'partner_id': self.partner.id, 'applied_on': '0_product', 'rule_type': 'fixed_price',
            'product_id': self.product.id, 'fixed_price': 70.0})
        row = self._rows(self._sale_invoice(self._sale(self.product, 1000, pricelist_id=pricelist.id)))
        self.assertEqual(row.discount, 30.0)

    # --- Costo ------------------------------------------------------------

    def test_negative_line_subtracts_its_cost(self):
        other = {'product_id': self.product.id, 'quantity': 10, 'price_unit': 100.0}
        perpetual = self._perpetual_product('Perpetuo', 100.0, 40.0)
        for product, cost, source in ((self.product, -60.0, 'standard'), (perpetual, -40.0, 'cogs')):
            with self.subTest(source=source):
                invoice = self._invoice([{'product_id': product.id, 'quantity': -1, 'price_unit': 100.0}, other])
                row = self._rows(invoice).filtered(lambda row: row.quantity < 0)
                self.assertEqual((row.cost, row.cost_source, row.margin), (cost, source, -100.0 - cost))

    def test_gift_keeps_its_cost_and_coupon_has_none(self):
        gift = self._product('Regalo', 50.0, 30.0)
        program = self.env['loyalty.program'].create({
            'name': 'Lleva 2 y 1 gratis', 'program_type': 'buy_x_get_y', 'trigger': 'auto', 'applies_on': 'current',
            'rule_ids': [Command.clear(), Command.create({
                'product_ids': [Command.set(self.product.ids)], 'reward_point_mode': 'unit',
                'reward_point_amount': 1, 'minimum_qty': 2})],
            'reward_ids': [Command.clear(), Command.create({
                'reward_type': 'product', 'reward_product_id': gift.id, 'reward_product_qty': 1,
                'required_points': 2})],
        })
        order = self.env['sale.order'].create({
            'partner_id': self.partner.id,
            'order_line': [Command.create({'product_id': self.product.id, 'product_uom_qty': 2})]})
        order._update_programs_and_rewards()
        coupon = order.coupon_point_ids.coupon_id.filtered(lambda card: card.program_id == program)
        self.assertNotIn('error', order._apply_program_reward(program.reward_ids, coupon))
        order.action_confirm()
        rows = self._rows(self._sale_invoice(order))
        gift_row = rows.filtered(lambda row: row.product_id == gift)
        self.assertEqual((gift_row.cost, gift_row.cost_source), (30.0, 'standard'))
        self.assertEqual((gift_row.original_subtotal, gift_row.discount_untaxed), (50.0, 50.0))
        self.assertEqual((sum(rows.mapped('cost')), sum(rows.mapped('margin'))), (150.0, 50.0))

        reward = self._reward()
        reward.discount_line_product_id.standard_price = 7.0
        row = self._rows(self._invoice([
            {'product_id': self.product.id, 'quantity': 1, 'price_unit': 100.0},
            self._reward_line(reward, 50.0)])).filtered('is_promotion_reward')
        self.assertEqual((row.cost, row.cost_source), (0.0, 'none'))

    def test_credit_note_uses_the_cost_of_its_invoice(self):
        dozen = self.env.ref('uom.product_uom_dozen')
        invoice = self._invoice([{'product_id': self.product.id, 'quantity': 24, 'price_unit': 100.0}])
        self.product.standard_price = 75.0
        refund = self._reverse(invoice)
        self._assert_net_zero(self._rows(invoice) | self._rows(refund))
        refund.button_draft()
        refund.action_post()
        self.assertEqual(self._rows(refund).cost, -1440.0)
        self.assertEqual(self._rows(self._reverse(invoice, quantity=1)).cost, -60.0)
        # Como la devolución de un ticket: líneas nuevas, no copiadas de la factura.
        other = self._product('Fuera de la factura', 10.0, 9.0)
        rows = self._rows(self._invoice([
            {'product_id': self.product.id, 'product_uom_id': dozen.id, 'quantity': 1, 'price_unit': 1200.0},
            {'product_id': other.id, 'quantity': 1, 'price_unit': 10.0},
        ], move_type='out_refund', reversed_entry_id=invoice.id))
        self.assertEqual({row.product_id: row.cost for row in rows}, {self.product: -720.0, other: -9.0})
        # Sin factura de origen no hay otro costo que el vigente.
        loose = self._invoice([{'product_id': self.product.id, 'quantity': 1, 'price_unit': 100.0}],
                              move_type='out_refund')
        self.assertEqual(self._rows(loose).cost, -75.0)

    def _tint_order(self):
        base = self._tint_base()
        colorant = self._product('Colorante', 2.0, 0.5, tint_role='colorant', is_storable=True,
                                 uom_id=self.env.ref('entintados_pdv.uom_tint_point').id)
        self._stock(base | colorant)
        line = self._tint_sale_line(base, {
            'base_list_price': 300.0, 'colorants_list_price': 100.0,
            'doses': [{'product_id': colorant.id, 'points': 50, 'unit_price': 2.0}],
        }, quantity=2, price=400.0)
        line.order_id.action_confirm()
        return line.order_id, base, colorant

    def test_tint_credit_note_keeps_every_cost(self):
        order, base, colorant = self._tint_order()
        invoice = self._sale_invoice(order)
        base.standard_price = 200.0
        colorant.standard_price = 5.0
        rows = self._rows(invoice) | self._rows(self._reverse(invoice))
        self.assertEqual(len(rows), 4)
        for product in (base, colorant):
            self._assert_net_zero(rows.filtered(lambda row: row.product_id == product))

    # --- Devolución de mercancía ------------------------------------------

    def test_returned_goods_cancel_the_sale(self):
        perpetual = self._perpetual_product('Perpetuo devuelto', 100.0, 40.0)
        standard = self._product('Estándar devuelto', 100.0, 40.0, is_storable=True)
        self._stock(perpetual | standard)
        self.env['res.partner.discount.rule'].create([{
            'partner_id': self.partner.id, 'applied_on': '0_product', 'rule_type': 'discount',
            'product_id': product.id, 'discount': 10.0} for product in (perpetual, standard)])
        for product, source in ((standard, 'standard'), (perpetual, 'cogs')):
            with self.subTest(source=source):
                order = self._sale(product, 2)
                invoice = self._sale_invoice(order)
                product.standard_price = 99.0
                notes = self._return(order, 0.5)
                row = self._rows(notes)
                self.assertEqual([row[name] for name in AMOUNTS], [-1.0, -90.0, -10.0, -100.0, -10.0, -40.0, -50.0])
                self.assertEqual((row.product_id, row.product_categ_id), (product, product.categ_id))
                self.assertEqual((row.pricing_rule_type, row.price_origin), ('product', 'list'))
                self.assertEqual((row.price_original, row.price_sold, row.discount), (100.0, 90.0, 10.0))
                self.assertEqual((row.cost_source, row.move_id), (source, notes))
                notes |= self._return(order, 0.5)
                self._assert_net_zero(self._rows(invoice) | self.report.search([('move_id', 'in', notes.ids)]))
                # La nota contable no cambia.
                self.assertEqual(notes.invoice_line_ids.product_id, invoice._reajuste_product())
                self.assertFalse(notes.line_ids.filtered(lambda line: line.display_type == 'cogs'))

    def test_returned_tint_is_broken_down(self):
        order, base, colorant = self._tint_order()
        invoice = self._sale_invoice(order)
        base.standard_price = 200.0
        note = self._return(order, 1)
        rows = self._rows(note)
        self.assertEqual({row.product_id: row.tint_part for row in rows}, {base: 'base', colorant: 'colorant'})
        self.assertFalse(note.invoice_line_ids.tint_part)
        self._assert_net_zero(self._rows(invoice) | rows)

    def test_financial_adjustment_returns_no_goods(self):
        invoice = self._invoice([{'product_id': self.product.id, 'quantity': 2, 'price_unit': 90.0}])
        product = invoice._reajuste_product()
        note = self._invoice([{
            'product_id': product.id, 'quantity': 1, 'price_unit': 45.0,
            'stock_return_source_line_id': invoice.invoice_line_ids.id,
        }], move_type='out_refund', reversed_entry_id=invoice.id)
        row = self._rows(note)
        self.assertEqual(row.product_id, product)
        self.assertEqual((row.cost, row.discount_amount, row.discount_untaxed, row.original_subtotal), (0, 0, 0, 0))

    # --- Importes sin impuestos -------------------------------------------

    def test_untaxed_amounts_do_not_depend_on_included_tax(self):
        for tax, price, amount in (
            (self._tax('tax_included'), 116.0, 23.2), (self._tax('tax_excluded'), 100.0, 20.0),
        ):
            with self.subTest(tax=tax.name):
                product = self._product('Con %s' % tax.name, price, 60.0, taxes_id=[Command.set(tax.ids)])
                invoice = self._invoice([{'product_id': product.id, 'quantity': 2, 'price_unit': price,
                                          'discount': 10.0, 'tax_ids': [Command.set(tax.ids)]}])
                row = self._rows(invoice)
                self.assertAlmostEqual(row.discount_amount, amount)
                self.assertEqual((row.original_subtotal, row.discount_untaxed, row.price_subtotal),
                                 (200.0, 20.0, 180.0))
                self.assertEqual(self._group(invoice)[0], 10.0)

    def test_untaxed_amounts_by_kind_of_line(self):
        free = self._product('Sin lista', 0.0, 10.0)
        coupon, wallet = self._reward(), self._reward('ewallet')
        invoice = self._invoice([
            {'product_id': self.product.id, 'quantity': 1, 'price_unit': 120.0},
            {'product_id': free.id, 'quantity': 1, 'price_unit': 30.0},
            {'product_id': self.product.id, 'quantity': 3, 'price_unit': 0.0, 'tint_part': 'colorant'},
            self._reward_line(coupon, 50.0), self._reward_line(wallet, 50.0)])
        expected = {120.0: (100.0, -20.0), 30.0: (0.0, 0.0), 0.0: (0.0, 0.0)}
        rows = self._rows(invoice)
        self.assertEqual(len(rows), 5)
        for row in rows:
            amounts = (row.original_subtotal, row.discount_untaxed)
            if row.is_promotion_reward:
                self.assertEqual(amounts, (0.0, 50.0 if row.promotion_reward_id == coupon else 0.0))
            else:
                self.assertEqual(amounts, expected[row.price_subtotal])

    # --- Porcentajes agrupados --------------------------------------------

    def test_grouped_percentages_are_weighted(self):
        big = self._product('Caro', 10000.0, 6000.0)
        small = self._product('Barato', 1.0, 0.2)
        invoice = self._invoice([
            {'product_id': big.id, 'quantity': 1, 'price_unit': 10000.0, 'discount': 5.0},
            *[{'product_id': small.id, 'quantity': 1, 'price_unit': 1.0, 'discount': 50.0}] * 4])
        margin_percent = (9502.0 - 6000.8) / 9502.0
        domain, aggregates = [('move_id', '=', invoice.id)], ['discount:avg', 'margin_percent:avg']
        listed = self.report.formatted_read_group(domain, ['move_type'], aggregates)
        pivoted = self.report.formatted_read_grouping_sets(domain, [['move_type'], []], aggregates)
        for groups in (listed, *pivoted):
            self.assertEqual(groups[0]['discount:avg'], 5.02)
            self.assertAlmostEqual(groups[0]['margin_percent:avg'], margin_percent)
        # Venta anulada: sin importes no hay porcentaje.
        self.assertEqual(self._group(invoice | self._reverse(invoice)), (0.0, 0.0))

    def test_coupon_line_counts_in_its_group(self):
        product = self._product('Mil', 1000.0, 600.0)
        invoice = self._invoice([{'product_id': product.id, 'quantity': 1, 'price_unit': 1000.0},
                                 self._reward_line(self._reward(amount=200), 200.0)])
        self.assertEqual(self._rows(invoice).mapped('discount'), [0.0, 0.0])
        discount, margin_percent = self._group(invoice)
        self.assertEqual(discount, 20.0)
        self.assertAlmostEqual(margin_percent, 0.25)

    # --- Excel ------------------------------------------------------------

    def _total_row(self, rows):
        with zipfile.ZipFile(io.BytesIO(InvoiceDiscountExport()._workbook(rows))) as book:
            sheet = book.read('xl/worksheets/sheet1.xml').decode()
        total = sheet[sheet.index('<row r="%s"' % (len(rows) + 2)):]
        # La columna A lleva el texto «Total».
        return {COLUMNS[ord(column) - ord('A')][0]: float(value)
                for column, value in re.findall(r'<c r="([B-Y])\d+"[^>]*><v>(.*?)</v>', total)}

    def test_export_totals_match_the_grouped_view(self):
        invoice = self._invoice([
            {'product_id': self.product.id, 'quantity': 3, 'price_unit': 100.0, 'discount': 7.5},
            {'product_id': self.product.id, 'quantity': 1, 'price_unit': 80.0}])
        rows = self._rows(invoice)
        discount, margin_percent = self._group(invoice)
        self.assertEqual({label: round(value, 6) for label, value in self._total_row(rows).items()}, {
            'Descuento (%)': discount, 'Importe del descuento': 42.5, 'Importe original sin impuestos': 400.0,
            'Descuento sin impuestos': 42.5, 'Subtotal': 357.5, 'Costo': 240.0, 'Margen': 117.5,
            'Margen (%)': round(margin_percent, 6)})
        refund = self._reverse(invoice)
        self.assertEqual(set(self._total_row(rows | self._rows(refund)).values()), {0.0})
