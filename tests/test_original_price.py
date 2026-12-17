from odoo import Command, fields
from odoo.tests import Form
from odoo.tests.common import TransactionCase, tagged

from odoo.addons.entintados_pdv.tests.test_invoice_discount_report import InvoiceDiscountReportCommon


@tagged('post_install', '-at_install')
class TestSaleOriginalPrice(TransactionCase):
    """Precio de lista que la línea de venta guarda junto con su precio."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.env['loyalty.program'].search([]).active = False
        cls.env.user.group_ids |= (
            cls.env.ref('product.group_product_pricelist')
            | cls.env.ref('uom.group_uom')
            | cls.env.ref('sale.group_discount_per_so_line')
            | cls.env.ref('entintados_pdv.group_sale_edit_price_unit')
            | cls.env.ref('entintados_pdv.group_sale_edit_discount')
        )
        cls.company = cls.env.company
        cls.pricelist = cls.env['product.pricelist'].create({
            'name': 'Tarifa Precio Original', 'currency_id': cls.company.currency_id.id,
        })
        cls.partner = cls.env['res.partner'].create({
            'name': 'Cliente Precio Original', 'phone': '5550002222', 'is_customer': True,
        })
        cls.partner.property_product_pricelist = cls.pricelist
        cls.product = cls._product('Pintura Precio Original', 100.0)

    @classmethod
    def _product(cls, name, price, **values):
        return cls.env['product.product'].create({
            'name': name, 'list_price': price, 'invoice_policy': 'order',
            'taxes_id': [Command.clear()], **values,
        })

    def _agreement(self, rule_type, value, product=None):
        return self.env['res.partner.discount.rule'].create({
            'partner_id': self.partner.id, 'applied_on': '0_product', 'rule_type': rule_type,
            'product_id': (product or self.product).id,
            'fixed_price' if rule_type == 'fixed_price' else 'discount': value,
        })

    def _pricelist_rule(self, percent, pricelist=None):
        return self.env['product.pricelist.item'].create({
            'pricelist_id': (pricelist or self.pricelist).id, 'applied_on': '3_global',
            'compute_price': 'percentage', 'percent_price': percent,
        })

    def _line(self, product=None, **values):
        order = self.env['sale.order'].create({
            'partner_id': self.partner.id, 'pricelist_id': self.pricelist.id,
            'order_line': [Command.create({
                'product_id': (product or self.product).id, 'product_uom_qty': 1, **values,
            })],
        })
        return order.order_line

    def _assert_prices(self, line, original, price_unit, discount=0.0):
        self.assertAlmostEqual(line.original_price_unit, original, places=2)
        self.assertAlmostEqual(line.price_unit, price_unit, places=2)
        self.assertAlmostEqual(line.discount, discount, places=2)

    def test_list_price_without_rules(self):
        self._assert_prices(self._line(), 100.0, 100.0)

    def test_fixed_price_agreement(self):
        self._agreement('fixed_price', 70.0)
        self._assert_prices(self._line(), 100.0, 70.0)

    def test_pricelist_and_discount_agreement(self):
        self._pricelist_rule(10.0)
        self._agreement('discount', 10.0)
        self._assert_prices(self._line(), 100.0, 90.0, 10.0)

    def test_manual_price_on_create(self):
        self._assert_prices(self._line(price_unit=120.0), 100.0, 120.0)

    def test_list_price_change_does_not_touch_saved_line(self):
        line = self._line()
        self.product.list_price = 120.0
        line.order_id.action_confirm()
        self._assert_prices(line, 100.0, 100.0)

    def test_quantity_change_refreshes_both_prices(self):
        line = self._line()
        self.product.list_price = 120.0
        line.product_uom_qty = 2
        self._assert_prices(line, 120.0, 120.0)

    def test_form_save_refreshes_both_prices(self):
        line = self._line()
        self.product.list_price = 120.0
        with Form(line.order_id) as form, form.order_line.edit(0) as line_form:
            line_form.product_uom_qty = 2
        self._assert_prices(line, 120.0, 120.0)

    def test_update_prices(self):
        line = self._line()
        self.product.list_price = 120.0
        line.order_id._recompute_prices()
        self._assert_prices(line, 120.0, 120.0)

    def test_kept_prices_keep_their_original(self):
        manual = self._line()
        manual.price_unit = 80.0
        self._agreement('fixed_price', 70.0)
        fixed = self._line()
        self.product.list_price = 120.0
        (manual | fixed).write({'product_uom_qty': 3})
        self._assert_prices(manual, 100.0, 80.0)
        self._assert_prices(fixed, 100.0, 70.0)

    def test_update_prices_keeps_manual_original(self):
        line = self._line()
        line.price_unit = 80.0
        self.product.list_price = 120.0
        line.order_id._recompute_prices()
        self._assert_prices(line, 100.0, 80.0)

    def test_uom_change_recaptures(self):
        dozen = self.env.ref('uom.product_uom_dozen')
        line = self._line()
        line.product_uom_id = dozen
        self._assert_prices(line, 1200.0, 1200.0)
        self._agreement('fixed_price', 70.0)
        fixed = self._line()
        fixed.product_uom_id = dozen
        self._assert_prices(fixed, 1200.0, 840.0)

    def test_product_change_recaptures(self):
        other = self._product('Otra Pintura Precio Original', 250.0)
        line = self._line()
        line.price_unit = 80.0
        line.product_id = other
        self._assert_prices(line, 250.0, 250.0)
        self._agreement('fixed_price', 70.0)
        fixed = self._line()
        fixed.product_id = other
        self._assert_prices(fixed, 250.0, 250.0)

    def test_currency_change_recaptures(self):
        currency = self.env['res.currency'].create({
            'name': 'QOP', 'symbol': 'Q',
            'rate_ids': [Command.create({'name': '2000-01-01', 'rate': 0.5})],
        })
        foreign = self.env['product.pricelist'].create({'name': 'Tarifa QOP', 'currency_id': currency.id})
        manual = self._line()
        manual.price_unit = 80.0
        manual.order_id.pricelist_id = foreign
        self._assert_prices(manual, 50.0, 40.0)
        self._agreement('fixed_price', 70.0)
        fixed = self._line()
        fixed.order_id.pricelist_id = foreign
        self._assert_prices(fixed, 50.0, 35.0)

    def test_combo_items_use_their_own_list_price(self):
        products = [self._product(f'Parte {name} Precio Original', 60.0) for name in 'AB']
        combos = self.env['product.combo'].create([{
            'name': product.name, 'combo_item_ids': [Command.create({'product_id': product.id})],
        } for product in products])
        package = self._product(
            'Paquete Precio Original', 100.0, type='combo', combo_ids=[Command.set(combos.ids)])
        package_line = self._line(package)
        items = self.env['sale.order.line'].create([{
            'order_id': package_line.order_id.id, 'product_id': combo.combo_item_ids.product_id.id,
            'product_uom_qty': 1, 'combo_item_id': combo.combo_item_ids.id,
            'linked_line_id': package_line.id,
        } for combo in combos])
        self._assert_prices(package_line, 0.0, 0.0)
        for item in items:
            self._assert_prices(item, 60.0, 50.0)

    def test_rewards(self):
        gift = self._product('Regalo Precio Original', 40.0)
        for reward in (
            {'reward_type': 'product', 'reward_product_id': gift.id, 'reward_product_qty': 1},
            {'reward_type': 'discount', 'discount': 50, 'discount_mode': 'per_order',
             'discount_applicability': 'order'},
        ):
            program = self.env['loyalty.program'].create({
                'name': 'Programa Precio Original', 'program_type': 'promotion', 'trigger': 'auto',
                'applies_on': 'current',
                'rule_ids': [Command.clear(), Command.create({
                    'reward_point_mode': 'order', 'reward_point_amount': 1, 'minimum_qty': 1})],
                'reward_ids': [Command.clear(), Command.create({'required_points': 1, **reward})],
            })
            line = self._line()
            order = line.order_id
            order._update_programs_and_rewards()
            coupon = order.coupon_point_ids.coupon_id.filtered(lambda card: card.program_id == program)
            if not order.order_line.filtered('reward_id'):
                self.assertNotIn('error', order._apply_program_reward(program.reward_ids, coupon))
            reward_line = order.order_line.filtered('reward_id')
            if reward['reward_type'] == 'product':
                self._assert_prices(reward_line, 40.0, 40.0, 100.0)
            else:
                self._assert_prices(reward_line, 0.0, -50.0)
            self._assert_prices(line, 100.0, 100.0)
            program.active = False

    def test_included_tax_follows_fiscal_position(self):
        tax_values = {
            'type_tax_use': 'sale', 'amount_type': 'percent', 'price_include_override': 'tax_included',
            'company_id': self.company.id,
        }
        position = self.env['account.fiscal.position'].create({'name': 'Posición Precio Original'})
        included = self.env['account.tax'].create({'name': 'IVA 16 Original', 'amount': 16.0, **tax_values})
        self.env['account.tax'].create({
            'name': 'IVA 0 Original', 'amount': 0.0, **tax_values,
            'fiscal_position_ids': [Command.link(position.id)], 'original_tax_ids': [Command.link(included.id)],
        })
        product = self._product('Pintura IVA Incluido', 116.0, taxes_id=[Command.set(included.ids)])
        order = self.env['sale.order'].create({
            'partner_id': self.partner.id, 'fiscal_position_id': position.id,
            'order_line': [Command.create({'product_id': product.id, 'product_uom_qty': 1})],
        })
        self._assert_prices(order.order_line, 100.0, 100.0)


@tagged('post_install', '-at_install')
class TestSaleTintOriginalPrice(TransactionCase):
    """El original de un entintado es la lista de su base más la de sus colorantes, por envase."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.env['loyalty.program'].search([]).active = False
        base_type = cls.env['tint.base.type'].search([('code', '=', 'W')], limit=1)
        cls.size = cls.env['tint.size'].search([('code', '=', 'G')], limit=1)
        cls.scheme = cls.env['tint.schema'].create({'name': 'Esquema original'})
        cls.product_line = cls.env['lines.product'].create({'name': 'Línea original', 'scheme': cls.scheme.id})
        cls.base = cls.env['product.product'].create({
            'name': 'Base original', 'default_code': 'TEST-ORIG-BASE', 'tint_role': 'base',
            'tint_base_type_id': base_type.id, 'tint_size_id': cls.size.id, 'list_price': 300,
            'taxes_id': [Command.clear()], 'is_storable': True, 'lines_product_id': cls.product_line.id,
        })
        cls.colorant = cls.env['product.product'].create({
            'name': 'Colorante original', 'default_code': 'TEST-ORIG-COL', 'tint_role': 'colorant',
            'uom_id': cls.env.ref('entintados_pdv.uom_tint_point').id, 'list_price': 5,
            'taxes_id': [Command.clear()], 'is_storable': True,
        })
        color = cls.env['tint.color'].create({
            'name': 'Color original', 'gallery_id': cls.env['tint.gallery'].search([], limit=1).id,
            'code_number': '9861',
        })
        cls.formula = cls.env['tint.color.formula'].create({
            'color_id': color.id, 'base_type_id': base_type.id, 'size_id': cls.size.id,
            'line_ids': [Command.create({'colorant_id': cls.colorant.id, 'points': 20})],
        })
        cls.partner = cls.env['res.partner'].create({
            'name': 'Cliente original', 'is_customer': True, 'phone': '5555555557'})

    def _tint(self, quantity=2, **values):
        order = self.env['sale.order'].create({'partner_id': self.partner.id, **values})
        return order._apply_tint(self.formula, self.base, quantity)

    def _pricelist(self, percent):
        return self.env['product.pricelist'].create({
            'name': 'Tarifa entintado original', 'item_ids': [Command.create({
                'display_applied_on': '4_entintado',
                'compute_price': 'percentage', 'percent_price': percent,
            })],
        })

    def _base_fixed_price(self, price):
        self.env['res.partner.discount.rule'].create({
            'partner_id': self.partner.id, 'applied_on': '0_product', 'rule_type': 'fixed_price',
            'product_id': self.base.id, 'fixed_price': price,
        })

    def test_list_price_per_container(self):
        line = self._tint()
        self.assertEqual((line.original_price_unit, line.price_unit), (400, 400))

    def test_pricelist(self):
        line = self._tint(pricelist_id=self._pricelist(10).id)
        self.assertEqual((line.original_price_unit, line.price_unit), (400, 360))

    def test_base_fixed_price_keeps_list_price(self):
        self._base_fixed_price(200)
        line = self._tint()
        self.assertEqual((line.original_price_unit, line.price_unit), (400, 300))

    def test_presentation_minimum_is_a_surcharge(self):
        self.env['lines.product.presentation'].create({
            'line_id': self.product_line.id, 'presentation_id': self.size.id, 'price_min': 500, 'price_max': 600,
        })
        line = self._tint()
        self.assertEqual((line.original_price_unit, line.price_unit), (400, 500))

    def test_catalog_change_does_not_touch_saved_tint(self):
        line = self._tint()
        self.base.list_price = 350
        self.colorant.list_price = 10
        line.order_id.pricelist_id = self._pricelist(10)
        self.assertEqual((line.original_price_unit, line.price_unit), (400, 360))

    def test_customer_change_keeps_list_price(self):
        line = self._tint()
        self._base_fixed_price(200)
        other = self.env['res.partner'].create({
            'name': 'Otro cliente original', 'is_customer': True, 'phone': '5555555558'})
        line.order_id.partner_id = other
        self.assertEqual((line.original_price_unit, line.price_unit), (400, 400))
        line.order_id.partner_id = self.partner
        self.assertEqual((line.original_price_unit, line.price_unit), (400, 300))


@tagged('post_install', '-at_install')
class TestInvoiceOriginalPrice(InvoiceDiscountReportCommon, TransactionCase):

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls._setup_report_data()

    def _direct_invoice(self, **values):
        return self._invoice([{'product_id': self.product.id, 'quantity': 2, 'price_unit': 80.0}], **values)

    def _repost(self, invoice, **line_values):
        invoice.button_draft()
        if line_values:
            invoice.invoice_line_ids.write(line_values)
        invoice.action_post()
        return invoice.invoice_line_ids.original_price_unit

    def test_sale_invoice_copies_the_quoted_original(self):
        order = self.env['sale.order'].create({
            'partner_id': self.partner.id,
            'order_line': [Command.create({'product_id': self.product.id, 'product_uom_qty': 1})],
        })
        self.product.list_price = 120.0
        order.action_confirm()
        line = order._create_invoices().invoice_line_ids
        self.assertEqual((line.original_price_unit, line.original_price_captured), (100.0, True))

    def test_direct_invoice_captures_list_price_once_at_posting(self):
        invoice = self._direct_invoice(post=False)
        self.assertFalse(invoice.invoice_line_ids.original_price_captured)
        self.product.list_price = 110.0
        invoice.action_post()
        self.assertEqual(invoice.invoice_line_ids.original_price_unit, 110.0)
        self.product.list_price = 150.0
        self.assertEqual(self._repost(invoice), 110.0)

    def test_draft_changes_recapture_at_posting(self):
        invoice = self._direct_invoice()
        dozen = self.env.ref('uom.product_uom_dozen')
        self.product.list_price = 150.0
        self.assertEqual(self._repost(invoice, product_uom_id=self.product.uom_id.id), 100.0)
        self.assertEqual(self._repost(invoice, product_uom_id=dozen.id), 1800.0)
        other = self._product('Otro producto Reporte Descuentos', 40.0, 10.0)
        self.assertEqual(
            self._repost(invoice, product_id=other.id, product_uom_id=other.uom_id.id), 40.0)

    def test_currency_change_recaptures_at_posting(self):
        foreign = self.env['res.currency'].with_context(active_test=False).search(
            [('id', '!=', self.currency.id), ('name', 'in', ('USD', 'EUR'))], limit=1)
        foreign.active = True
        self.env['res.currency.rate'].create({
            'currency_id': foreign.id, 'company_id': self.company.id,
            'name': fields.Date.today(), 'rate': 0.05,
        })
        invoice = self._direct_invoice()
        invoice.button_draft()
        invoice.currency_id = foreign
        invoice.action_post()
        self.assertAlmostEqual(invoice.invoice_line_ids.original_price_unit, 5.0)

    def test_reversal_keeps_the_original_of_the_invoice(self):
        invoice = self._direct_invoice()
        self.product.list_price = 150.0
        refund = invoice._reverse_moves([{'invoice_date': fields.Date.today()}])
        refund.action_post()
        self.assertEqual(refund.invoice_line_ids.original_price_unit, 100.0)

    def test_adjustment_and_advance_lines_have_no_original(self):
        invoice = self._direct_invoice(post=False)
        values = invoice.invoice_line_ids.copy_data({
            'product_id': invoice._reajuste_product().id, 'name': 'Reajuste',
            'original_price_unit': 100.0, 'original_price_captured': True})[0]
        values.pop('move_id')
        refund = self._invoice([values], move_type='out_refund')
        self.assertEqual(
            (refund.invoice_line_ids.original_price_unit, refund.invoice_line_ids.original_price_captured),
            (0.0, True))
        colorant = self._invoice([{
            'product_id': self.product.id, 'quantity': 1, 'price_unit': 0.0, 'tint_part': 'colorant'}])
        self.assertEqual(colorant.invoice_line_ids.original_price_unit, 0.0)
        # Publicar un anticipo exige su cuenta contable: aquí solo importa qué captura la línea.
        invoice.action_post()
        invoice.invoice_line_ids.is_downpayment = True
        invoice.invoice_line_ids._capture_original_price()
        self.assertEqual(invoice.invoice_line_ids.original_price_unit, 0.0)
