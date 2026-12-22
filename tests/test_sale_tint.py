from odoo import Command
from odoo.exceptions import ValidationError
from odoo.tests import Form
from odoo.tests.common import TransactionCase, new_test_user, tagged
from odoo.tools import format_amount


@tagged('post_install', '-at_install')
class TestSaleTint(TransactionCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.partner = cls.env['res.partner'].create({
            'name': 'Cliente fórmulas', 'is_customer': True, 'phone': '5555555555'})
        cls.base_type = cls.env['tint.base.type'].search([('code', '=', 'W')], limit=1)
        cls.size = cls.env['tint.size'].search([('code', '=', 'G')], limit=1)
        cls.point = cls.env.ref('entintados_pdv.uom_tint_point')
        cls.base = cls.env['product.product'].create({
            'name': 'Base prueba ventas', 'default_code': 'TEST-TINT-BASE',
            'tint_role': 'base', 'tint_base_type_id': cls.base_type.id,
            'tint_size_id': cls.size.id, 'list_price': 200, 'taxes_id': [Command.clear()],
            'is_storable': True, 'invoice_policy': 'order',
        })
        cls.colorant = cls.env['product.product'].create({
            'name': 'Rojo prueba ventas', 'default_code': 'TEST-TINT-RED',
            'tint_role': 'colorant', 'uom_id': cls.point.id, 'list_price': 2,
            'taxes_id': [Command.clear()], 'is_storable': True, 'invoice_policy': 'order',
        })
        gallery = cls.env['tint.gallery'].search([], limit=1)
        cls.color = cls.env['tint.color'].create({'name': 'Rojo Sangre prueba', 'gallery_id': gallery.id, 'code_number': '9876'})
        cls.formula = cls.env['tint.color.formula'].create({
            'color_id': cls.color.id, 'base_type_id': cls.base_type.id, 'size_id': cls.size.id,
            'line_ids': [Command.create({'colorant_id': cls.colorant.id, 'points': 12})],
        })

    def _order(self):
        return self.env['sale.order'].create({'partner_id': self.partner.id})

    def _money(self, line, amount):
        return format_amount(self.env, amount, line.currency_id)

    def _list_chain(self, line, base=200, colorants=24, total=224):
        return 'Base %s + colorantes %s = %s' % (
            self._money(line, base), self._money(line, colorants), self._money(line, total))

    def _rule_chain(self, line, pricelist, rule, price, fixed=False):
        return '%s → Tarifa «%s», regla «%s»%s: %s' % (
            self._list_chain(line), pricelist.name, rule.name, ' (precio fijo)' if fixed else '',
            self._money(line, price))

    def test_untinted_base_can_be_saved_and_kept_for_any_customer(self):
        order = self._order()
        distributor = self.env['res.partner'].create({
            'name': 'Distribuidor de prueba',
            'is_distributor': True,
            'phone': '5555555556',
        })
        line_values = {'order_id': order.id, 'product_id': self.base.id, 'product_uom_qty': 1}
        self.assertFalse(order.partner_id.is_distributor)
        plain = order.order_line.create(line_values)
        order.partner_id = distributor
        order.partner_id = self.partner
        self.assertEqual(order.partner_id, self.partner)
        self.assertIn(plain, order.order_line)

        plain.unlink()
        tinted = order._apply_tint(self.formula, self.base, 1)
        self.assertIn(tinted, order.order_line)
        self.assertTrue(tinted.tint_snapshot)

    def test_tint_price_uses_line_and_presentation_limits_in_preview_and_order(self):
        scheme = self.env['tint.schema'].create({'name': 'Esquema rango QA'})
        line = self.env['lines.product'].create({'name': 'Línea rango QA', 'scheme': scheme.id})
        self.base.product_tmpl_id.lines_product_id = line
        self.formula.line_scheme_id = self.env['lines.product'].create({
            'name': 'Línea histórica de la fórmula QA', 'scheme': scheme.id,
        })
        limits = self.env['lines.product.presentation'].create({
            'line_id': line.id, 'presentation_id': self.size.id, 'price_min': 250, 'price_max': 300,
        })
        order = self._order()
        wizard = self.env['sale.tint.wizard'].new({
            'order_id': order.id, 'base_id': self.base.id, 'formula_id': self.formula.id,
        })
        self.assertEqual(wizard.unit_price, 250)
        self.assertIn(self.base, wizard._compatible_bases())
        self.assertEqual(wizard.line_id, line)
        self.assertEqual(wizard.scheme_id, scheme)
        distributor_order = self.env['sale.order'].create({'partner_id': self.env['res.partner'].create({
            'name': 'Distribuidor precios de presentación',
            'is_distributor': True,
            'phone': '5555555557',
        }).id})
        plain = distributor_order.order_line.create({
            'order_id': distributor_order.id, 'product_id': self.base.id, 'product_uom_qty': 1,
        })
        self.assertEqual(plain.price_unit, 200)
        self.assertFalse(plain.presentation_price_min)
        tinted = order._apply_tint(self.formula, self.base, 1)
        self.assertEqual(tinted.price_unit, 250)
        self.assertEqual((tinted.presentation_price_min, tinted.presentation_price_max), (250, 300))
        self.assertEqual(tinted.tint_snapshot['line_id'], line.id)
        self.assertEqual(tinted.tint_snapshot['scheme_id'], scheme.id)
        other_scheme = self.env['tint.schema'].create({'name': 'Esquema segunda base QA'})
        other_line = self.env['lines.product'].create({'name': 'Línea segunda base QA', 'scheme': other_scheme.id})
        self.env['lines.product.presentation'].create({
            'line_id': other_line.id, 'presentation_id': self.size.id, 'price_min': 320, 'price_max': 360,
        })
        other_base = self.env['product.product'].create({
            'name': 'Segunda base QA', 'tint_role': 'base', 'is_storable': True,
            'tint_base_type_id': self.base.tint_base_type_id.id, 'tint_size_id': self.size.id,
            'lines_product_id': other_line.id, 'list_price': 200, 'taxes_id': [Command.clear()],
        })
        other_wizard = self.env['sale.tint.wizard'].new({
            'order_id': order.id, 'base_id': other_base.id, 'formula_id': self.formula.id,
        })
        self.assertEqual(other_wizard.line_id, other_line)
        self.assertEqual(other_wizard.scheme_id, other_scheme)
        self.assertEqual(other_wizard.unit_price, 320)
        other_tint = order._apply_tint(self.formula, other_base, 1)
        self.assertEqual((other_tint.presentation_price_min, other_tint.presentation_price_max), (320, 360))
        limits.write({'price_min': 150, 'price_max': 210})
        self.assertTrue(order.has_tints_outside_range)
        order.action_apply_tint_price_ranges()
        self.assertEqual(tinted.price_unit, 210)
        self.assertEqual(tinted.tint_snapshot['unit_price'], 210)
        self.assertEqual(plain.price_unit, 200)
        self.assertEqual(other_tint.price_unit, 320)
        self.assertEqual(self._order()._tint_price_details(self.formula, self.base)['status'], 'max')
        self.assertEqual(self._order()._apply_tint(self.formula, self.base, 1).price_unit, 210)
        self.env['res.partner.discount.rule'].create({
            'partner_id': self.partner.id, 'product_id': self.base.id, 'applied_on': '0_product',
            'tint_color_id': self.color.id, 'rule_type': 'fixed_price', 'fixed_price': 124,
        })
        fixed_order = self._order()
        fixed = fixed_order._apply_tint(self.formula, self.base, 1)
        fixed_order.action_apply_tint_price_ranges()
        self.assertEqual(fixed.price_unit, 124)

    def test_regular_product_ignores_presentation_limits(self):
        scheme = self.env['tint.schema'].create({'name': 'Esquema precio regular QA'})
        line = self.env['lines.product'].create({'name': 'Línea precio regular QA', 'scheme': scheme.id})
        self.env['lines.product.presentation'].create({
            'line_id': line.id, 'presentation_id': self.size.id, 'price_min': 250, 'price_max': 300,
        })
        for price in (200, 350):
            product = self.env['product.product'].create({
                'name': f'Producto precio regular QA {price}', 'list_price': price,
                'lines_product_id': line.id, 'tint_size_id': self.size.id,
                'taxes_id': [Command.clear()],
            })
            order = self._order()
            order.order_line = [Command.create({'product_id': product.id, 'product_uom_qty': 1})]
            self.assertEqual(order.order_line.price_unit, price)
            self.assertFalse(order.order_line.presentation_price_min)
            self.assertFalse(order.order_line.presentation_price_max)

    def _stock_lookup(self, order, **values):
        return self.env['product.stock.lookup'].create({
            'sale_order_id': order.id, 'product_id': self.base.id,
            'company_id': order.company_id.id, **values})

    def test_stock_lookup_selects_each_tint_even_with_same_base(self):
        order = self._order()
        first = order._apply_tint(self.formula, self.base, 1)
        color = self.env['tint.color'].create({'name': 'Azul consulta sucursal',
            'gallery_id': self.color.gallery_id.id, 'code_number': '9875'})
        formula = self.env['tint.color.formula'].create({
            'color_id': color.id, 'base_type_id': self.base_type.id, 'size_id': self.size.id,
            'line_ids': [Command.create({'colorant_id': self.colorant.id, 'points': 8})],
        })
        second = order._apply_tint(formula, self.base, 2)
        action = order.action_check_branch_stock()
        self.assertFalse(action['context']['default_sale_line_id'])
        original_labels = (first | second).mapped('display_name')
        labels = (first | second).with_context(stock_lookup_order_line=True).mapped('display_name')
        self.assertIn(self.color.name, labels[0])
        self.assertIn(color.name, labels[1])
        self.assertNotEqual(labels[0], labels[1])
        self.assertEqual((first | second).mapped('display_name'), original_labels)
        matches = self.env['sale.order.line'].with_context(stock_lookup_order_line=True).name_search(
            color.name, domain=[('order_id', '=', order.id)])
        self.assertIn(second.id, [record_id for record_id, _name in matches])
        wizard = self.env['product.stock.lookup'].with_context(**action['context']).browse(action['res_id'])
        wizard.write({'sale_line_id': first.id, 'warehouse_id': order.warehouse_id.id})
        self.assertEqual(wizard.product_id, self.base)
        self.assertEqual(wizard.requested_qty, 1)
        self.assertEqual(wizard.line_ids.filtered(lambda row: row.product_id == self.colorant).required_qty, 12)
        wizard.sale_line_id = second
        self.assertEqual(wizard.requested_qty, 2)
        self.assertEqual(wizard.line_ids.filtered(lambda row: row.product_id == self.colorant).required_qty, 16)
        self.assertEqual(order.order_line, first | second)
        other = self._order()._apply_tint(self.formula, self.base, 1)
        with self.assertRaises(ValidationError), self.cr.savepoint():
            wizard.sale_line_id = other

    def test_stock_lookup_aggregates_frozen_components_without_changing_sale(self):
        order = self._order()
        first = order._apply_tint(self.formula, self.base, 1)
        self.formula.line_ids.points = 8
        second = order._apply_tint(self.formula, self.base, 2)
        self.formula.line_ids.points = 20
        before = order.order_line.read(['product_id', 'product_uom_qty', 'price_unit', 'tint_snapshot'])
        location = order.warehouse_id.lot_stock_id
        self.env['stock.quant']._update_available_quantity(self.base, location, 4)
        self.env['stock.quant']._update_available_quantity(self.colorant, location, 20)
        quant = self.env['stock.quant'].search([('product_id', '=', self.colorant.id), ('location_id', '=', location.id)])
        quant.reserved_quantity = 5
        wizard = self._stock_lookup(order, warehouse_id=order.warehouse_id.id)
        self.assertTrue(wizard.has_tint)
        self.assertEqual(len(wizard.line_ids), 2)
        base = wizard.line_ids.filtered(lambda row: row.product_id == self.base)
        colorant = wizard.line_ids - base
        self.assertEqual(base.required_qty, 3)
        self.assertEqual(base.component_kind, 'base')
        self.assertFalse(base.shortage)
        self.assertEqual(colorant.required_qty, 28)
        self.assertEqual(colorant.available, 15)
        self.assertTrue(colorant.shortage)
        self.assertIn(self.color.name, colorant.color_names)
        self.assertEqual(wizard.total_available, 4)
        self.assertEqual(order.order_line, first | second)
        self.assertEqual(order.order_line.read(['product_id', 'product_uom_qty', 'price_unit', 'tint_snapshot']), before)
        self.assertFalse(order.picking_ids)
        self.assertEqual(quant.quantity, 20)
        branch = self.env['stock.warehouse'].create({'name': 'Componentes sucursal QA', 'code': 'TCQA'})
        self.env['stock.quant']._update_available_quantity(self.colorant, branch.lot_stock_id, 100)
        wizard.warehouse_id = False
        rows = wizard.line_ids.filtered(lambda row: row.warehouse_id == branch)
        self.assertEqual(len(rows), 2)
        self.assertEqual(rows.filtered(lambda row: row.product_id == self.base).available, 0)
        self.assertEqual(rows.filtered(lambda row: row.product_id == self.colorant).available, 100)
        self.assertEqual(wizard.total_available, 4)

    def test_stock_lookup_keeps_missing_components(self):
        order = self._order()
        order._apply_tint(self.formula, self.base, 2)
        self.env['stock.quant']._update_available_quantity(self.colorant, order.warehouse_id.lot_stock_id, 30)
        wizard = self._stock_lookup(order, warehouse_id=order.warehouse_id.id)
        self.assertEqual(len(wizard.line_ids), 2)
        base = wizard.line_ids.filtered(lambda row: row.product_id == self.base)
        self.assertEqual(base.available, 0)
        self.assertTrue(base.shortage)

    def test_stock_lookup_components_convert_to_inventory_unit(self):
        self.colorant.uom_id = self.env.ref('entintados_pdv.uom_tint_ounce')
        order, _location = self._prepare_delivery(containers=1, colorant_stock=10, confirm=False)
        wizard = self._stock_lookup(order, warehouse_id=order.warehouse_id.id)
        base = wizard.line_ids.filtered(lambda row: row.product_id == self.base)
        colorant = wizard.line_ids - base
        self.assertEqual(base.required_qty, 1)
        self.assertAlmostEqual(colorant.required_qty, 0.25)
        self.assertEqual(colorant.product_uom_id, self.colorant.uom_id)

    def test_only_base_product_with_notes_and_full_price(self):
        order = self._order()
        line = order._apply_tint(self.formula, self.base, 2)
        self.assertEqual(order.order_line, line)
        self.assertFalse(line.display_type)
        self.assertEqual(line.product_id, self.base)
        self.assertEqual(line.price_unit, 224)
        self.assertEqual(line.price_subtotal, 448)
        self.assertIn('Rojo Sangre prueba', line.name)
        color_description = '+ [%s] %s' % (self.color.code, self.color.name)
        self.assertEqual(line.name, self.base.display_name + '\n' + color_description)
        self.assertEqual(line.tint_display_name, self.base.display_name)
        self.assertEqual(line.tint_color_description, color_description)
        self.assertFalse(self.colorant.sale_ok)

    def test_native_margin_includes_tint_colorant_cost(self):
        self.base.standard_price = 100
        self.colorant.standard_price = 2
        order = self._order()
        line = order._apply_tint(self.formula, self.base, 2)
        self.assertAlmostEqual(line.osel_cost_amount, 248)
        self.assertAlmostEqual(line.margin, 200)
        self.assertAlmostEqual(line.margin_percent, 200 / 448)
        self.assertAlmostEqual(order.margin, 200)

    def test_normal_products_and_tints_stay_in_insertion_order(self):
        order = self._order()
        brush = self.env['product.product'].create({'name': 'Brocha', 'list_price': 50, 'taxes_id': [Command.clear()]})
        first = order._apply_tint(self.formula, self.base, 1)
        regular = self.env['sale.order.line'].create({'order_id': order.id, 'product_id': brush.id,
                                                   'sequence': first.sequence + 1})
        second = order._apply_tint(self.formula, self.base, 2)
        self.assertFalse(order.order_line.filtered('display_type'))
        self.assertEqual(order.order_line.sorted('sequence'), first | regular | second)
        self.assertEqual(order.amount_untaxed, 722)

    def test_two_tints_can_share_base(self):
        order = self._order()
        first = order._apply_tint(self.formula, self.base, 1)
        second = order._apply_tint(self.formula, self.base, 2)
        self.assertEqual(order.order_line, first | second)
        self.assertEqual(order.amount_untaxed, 672)

    def test_recipe_and_prices_are_frozen(self):
        order = self._order()
        line = order._apply_tint(self.formula, self.base, 1)
        self.formula.line_ids.points = 20
        self.base.list_price = 999
        order._recompute_pricing_rules()
        self.assertEqual(order.amount_untaxed, 224)
        self.assertEqual(line._tint_recipe()['doses'][0]['points'], 12)
        for values in ({'price_unit': 1}, {'discount': 10}, {'name': 'Otro'}, {'tint_container_qty': 3}):
            with self.assertRaises(ValidationError), self.cr.savepoint():
                line.write(values)

    def test_tint_line_price_origin_is_tint(self):
        line = self._order()._apply_tint(self.formula, self.base, 1)
        self.assertEqual(line.price_origin, 'tint')
        self.assertEqual(line.price_origin_label, self._list_chain(line))
        self.assertEqual(line.tint_snapshot['price_origin'], 'tint')
        self.assertEqual(line.tint_snapshot['price_origin_label'], line.price_origin_label)

    def test_tint_line_price_origin_survives_price_update(self):
        order = self._order()
        line = order._apply_tint(self.formula, self.base, 1)
        order.action_update_prices()
        self.assertEqual(line.price_origin, 'tint')
        self.assertEqual(line.price_unit, 224)

    def _tint_pricelist(self, **rule_values):
        pricelist = self.env['product.pricelist'].create({'name': 'Sucursal entintados ventas'})
        rule_values.setdefault('compute_price', 'percentage')
        rule_values.setdefault('tint_base_product_id', self.base.id)
        rule_values.setdefault('tint_color_id', self.color.id)
        rule = self.env['product.pricelist.item'].create({
            'pricelist_id': pricelist.id, 'display_applied_on': '4_entintado', **rule_values,
        })
        return pricelist, rule

    def _pricelist_order(self, pricelist):
        return self.env['sale.order'].create({'partner_id': self.partner.id, 'pricelist_id': pricelist.id})

    def test_tint_snapshot_keeps_pricelist_rule(self):
        pricelist, rule = self._tint_pricelist(percent_price=10)
        line = self._pricelist_order(pricelist)._apply_tint(self.formula, self.base, 2)

        snapshot = line.tint_snapshot
        self.assertAlmostEqual(line.price_unit, 201.6)
        self.assertAlmostEqual(snapshot['unit_price'], 201.6)
        self.assertEqual(snapshot['list_price'], 224)
        self.assertEqual(snapshot['base_list_price'], 200)
        self.assertEqual(snapshot['colorants_list_price'], 24)
        self.assertEqual(snapshot['gallery_id'], self.formula.gallery_id.id)
        self.assertEqual(snapshot['color_id'], self.color.id)
        self.assertEqual(snapshot['pricelist_id'], pricelist.id)
        self.assertEqual(snapshot['pricelist_rule_id'], rule.id)
        self.assertFalse(snapshot['pricelist_fixed'])
        self.assertEqual(snapshot['doses'][0]['unit_price'], 2)
        self.assertEqual(line.price_origin, 'tint_pricelist')
        self.assertEqual(line.price_origin_label, self._rule_chain(line, pricelist, rule, 201.6))
        self.assertEqual(snapshot['price_origin'], 'tint_pricelist')

    def test_tint_rule_min_quantity_uses_containers(self):
        pricelist, _rule = self._tint_pricelist(percent_price=10, min_quantity=2)
        order = self._pricelist_order(pricelist)

        self.assertEqual(order._apply_tint(self.formula, self.base, 1).price_unit, 224)
        self.assertAlmostEqual(order._apply_tint(self.formula, self.base, 2).price_unit, 201.6)

    # --- Cambio de envases en la línea -------------------------------------

    def test_container_change_reprices_like_new_tint(self):
        order = self._order()
        line = order._apply_tint(self.formula, self.base, 1)

        line.product_uom_qty = 3

        new = order._apply_tint(self.formula, self.base, 3)
        self.assertEqual(line.product_uom_qty, 3)
        self.assertEqual(line.tint_container_qty, 3)
        self.assertEqual(line.price_unit, new.price_unit)
        self.assertEqual(line.price_origin, new.price_origin)
        self.assertEqual(line.price_origin_label, new.price_origin_label)
        self.assertEqual(line.price_subtotal, new.price_subtotal)

    def test_container_change_in_form_shows_new_price_before_saving(self):
        pricelist, rule = self._tint_pricelist(percent_price=10, min_quantity=3)
        order = self._pricelist_order(pricelist)
        line = order._apply_tint(self.formula, self.base, 1)

        with Form(order) as order_form:
            with order_form.order_line.edit(0) as line_form:
                line_form.product_uom_qty = 3
                self.assertAlmostEqual(line_form.price_unit, 201.6)
                self.assertAlmostEqual(line_form.price_subtotal, 604.8)
                self.assertEqual(line_form.price_origin, 'tint_pricelist')
        self.assertEqual(line.tint_container_qty, 3)
        self.assertAlmostEqual(line.price_unit, 201.6)
        self.assertEqual(line.tint_snapshot['pricelist_rule_id'], rule.id)
        self.assertAlmostEqual(order.amount_untaxed, 604.8)

    def test_container_change_ignores_prices_sent_by_client(self):
        pricelist, _rule = self._tint_pricelist(percent_price=10, min_quantity=3)
        order = self._pricelist_order(pricelist)
        line = order._apply_tint(self.formula, self.base, 1)

        order.write({'order_line': [Command.update(line.id, {
            'product_uom_qty': 3, 'price_unit': 1, 'technical_price_unit': 1, 'discount': 50,
            'price_origin': 'manual', 'price_origin_label': 'Otro',
        })]})
        self.assertEqual(line.tint_container_qty, 3)
        self.assertAlmostEqual(line.price_unit, 201.6)
        self.assertEqual(line.discount, 0)
        self.assertEqual(line.price_origin, 'tint_pricelist')
        self.assertEqual(line.price_origin_label, line.tint_snapshot['price_origin_label'])

    def test_tint_line_fields_readonly_in_form(self):
        order = self._order()
        self.env['sale.order.line'].create({'order_id': order.id, 'product_id': self.base.id, 'product_uom_qty': 1})
        order._apply_tint(self.formula, self.base, 1)

        with Form(order) as order_form:
            with order_form.order_line.edit(1) as tint_form:
                for field, value in (('price_unit', 1), ('discount', 10), ('name', 'Otro'),
                                     ('product_id', self.colorant)):
                    with self.assertRaises(AssertionError, msg=field):
                        setattr(tint_form, field, value)
                tint_form.product_uom_qty = 2
            with order_form.order_line.edit(0) as plain_form:
                plain_form.name = 'Base sin entintar'
                plain_form.product_uom_qty = 2
        self.assertEqual(order.order_line.mapped('product_uom_qty'), [2, 2])

    def test_tint_line_fields_readonly_in_list(self):
        arch = self.env.ref('sale.view_order_form')._get_combined_arch()
        lines = arch.xpath("//field[@name='order_line']/list")[0]
        for field in ('product_id', 'product_template_id', 'name', 'product_uom_id', 'price_unit', 'discount'):
            readonly = lines.xpath("field[@name='%s']" % field)[0].get('readonly') or ''
            self.assertIn('tint_display_name', readonly, field)
        quantity = lines.xpath("field[@name='product_uom_qty']")[0].get('readonly') or ''
        self.assertIn("tint_display_name and (parent.state not in ('draft', 'sent')", quantity)

    def test_tint_quantity_readonly_in_confirmed_order(self):
        order = self._order()
        order._apply_tint(self.formula, self.base, 1)
        location = order.warehouse_id.lot_stock_id
        self.env['stock.quant']._update_available_quantity(self.base, location, 1)
        self.env['stock.quant']._update_available_quantity(self.colorant, location, 12)
        order.action_confirm()
        if order.locked:
            order.action_unlock()

        with Form(order) as order_form:
            with order_form.order_line.edit(0) as tint_form:
                with self.assertRaises(AssertionError):
                    tint_form.product_uom_qty = 3

    def test_container_change_follows_rule_min_quantity(self):
        pricelist, rule = self._tint_pricelist(percent_price=10, min_quantity=3)
        order = self._pricelist_order(pricelist)
        line = order._apply_tint(self.formula, self.base, 1)
        self.assertEqual(line.price_unit, 224)

        line.product_uom_qty = 3
        self.assertAlmostEqual(line.price_unit, 201.6)
        self.assertEqual(line.tint_snapshot['pricelist_rule_id'], rule.id)
        self.assertEqual(line.price_origin, 'tint_pricelist')

        line.product_uom_qty = 2
        self.assertEqual(line.price_unit, 224)
        self.assertFalse(line.tint_snapshot['pricelist_rule_id'])
        self.assertEqual(line.price_origin, 'tint')

    def test_container_change_rejects_invalid_quantity(self):
        line = self._order()._apply_tint(self.formula, self.base, 1)
        for quantity in (2.5, 0, -1):
            with self.assertRaises(ValidationError) as error, self.cr.savepoint():
                line.product_uom_qty = quantity
            self.assertEqual(error.exception.args[0], 'Indica un número entero de envases mayor que cero.')
        self.assertEqual(line.product_uom_qty, 1)
        self.assertEqual(line.tint_container_qty, 1)

    def test_container_change_only_in_unlocked_quotation(self):
        order = self._order()
        line = order._apply_tint(self.formula, self.base, 1)
        location = order.warehouse_id.lot_stock_id
        self.env['stock.quant']._update_available_quantity(self.base, location, 1)
        self.env['stock.quant']._update_available_quantity(self.colorant, location, 12)
        order.action_confirm()
        message = 'Solo se pueden cambiar los envases de un entintado en una cotización sin bloquear.'

        with self.assertRaises(ValidationError) as error, self.cr.savepoint():
            line.product_uom_qty = 3
        self.assertEqual(error.exception.args[0], message)
        order.action_lock()
        with self.assertRaises(ValidationError) as error, self.cr.savepoint():
            line.product_uom_qty = 3
        self.assertEqual(error.exception.args[0], message)
        self.assertEqual(line.tint_container_qty, 1)
        self.assertEqual(line.price_unit, 224)

    def test_same_containers_in_confirmed_order_change_nothing(self):
        order = self._order()
        line = order._apply_tint(self.formula, self.base, 2)
        location = order.warehouse_id.lot_stock_id
        self.env['stock.quant']._update_available_quantity(self.base, location, 2)
        self.env['stock.quant']._update_available_quantity(self.colorant, location, 24)
        order.action_confirm()
        self.env['res.partner.discount.rule'].create({
            'partner_id': self.partner.id, 'product_id': self.base.id, 'applied_on': '0_product',
            'tint_color_id': self.color.id, 'rule_type': 'discount', 'discount': 10,
        })

        line.write({'product_uom_qty': 2, 'sequence': 99})
        order.write({'order_line': [Command.update(line.id, {'product_uom_qty': 2})]})
        self.assertEqual(line.sequence, 99)
        self.assertEqual(line.discount, 0)
        self.assertEqual(line.price_subtotal, 448)
        self.assertEqual(order.amount_untaxed, 448)

    def test_container_change_keeps_price_without_list_prices(self):
        from odoo.addons.entintados_pdv.models.sale_tint import _TINT_OPERATION
        pricelist, _rule = self._tint_pricelist(percent_price=10, min_quantity=3)
        order = self._pricelist_order(pricelist)
        line = order._apply_tint(self.formula, self.base, 1)
        snapshot = dict(line.tint_snapshot)
        snapshot.pop('base_list_price')
        snapshot.pop('colorants_list_price')
        line.with_context(_tint_operation=_TINT_OPERATION).write({'tint_snapshot': snapshot})
        origin, label = line.price_origin, line.price_origin_label

        line.product_uom_qty = 3
        self.assertEqual(line.tint_container_qty, 3)
        self.assertEqual(line.price_unit, 224)
        self.assertEqual(line.price_origin, origin)
        self.assertEqual(line.price_origin_label, label)
        self.assertEqual(line.price_subtotal, 672)

    # --- Recálculo con la tarifa y el cliente del pedido ------------------

    def _half_price_pricelist(self):
        return self._tint_pricelist(percent_price=50)

    def test_pricelist_change_follows_new_pricelist(self):
        order = self._order()
        default_pricelist = order.pricelist_id
        line = order._apply_tint(self.formula, self.base, 1)
        self.assertEqual(line.price_unit, 224)
        pricelist, rule = self._half_price_pricelist()

        order.pricelist_id = pricelist
        self.assertEqual(line.price_unit, 112)
        self.assertEqual(order.amount_untaxed, 112)
        self.assertEqual(line.tint_snapshot['unit_price'], 112)
        self.assertEqual(line.tint_snapshot['pricelist_id'], pricelist.id)
        self.assertEqual(line.tint_snapshot['pricelist_rule_id'], rule.id)
        self.assertEqual(line.price_origin, 'tint_pricelist')
        self.assertEqual(line.price_origin_label, self._rule_chain(line, pricelist, rule, 112))

        order.pricelist_id = default_pricelist
        self.assertEqual(line.price_unit, 224)
        self.assertFalse(line.tint_snapshot['pricelist_rule_id'])
        self.assertEqual(line.price_origin, 'tint')
        self.assertEqual(line.price_origin_label, self._list_chain(line))

    def test_pricelist_change_keeps_saved_list_prices(self):
        order = self._order()
        line = order._apply_tint(self.formula, self.base, 1)
        self.base.lst_price = 300
        self.colorant.lst_price = 5

        order.action_update_prices()
        self.assertEqual(line.price_unit, 224)

        order.pricelist_id = self._half_price_pricelist()[0]
        self.assertEqual(line.price_unit, 112)

    def test_pricelist_change_in_form_reprices_tint(self):
        self.env.user.group_ids |= self.env.ref('product.group_product_pricelist')
        order = self._order()
        line = order._apply_tint(self.formula, self.base, 1)
        pricelist, rule = self._half_price_pricelist()

        with Form(order) as order_form:
            order_form.pricelist_id = pricelist
            self.assertEqual(order_form.order_line.edit(0).price_unit, 112)
        self.assertEqual(line.price_unit, 112)
        self.assertEqual(order.amount_untaxed, 112)
        self.assertEqual(line.tint_snapshot['pricelist_rule_id'], rule.id)

    def test_customer_change_applies_fixed_agreement(self):
        order = self._order()
        line = order._apply_tint(self.formula, self.base, 1)
        partner = self.env['res.partner'].create({
            'name': 'Cliente precio fijo entintado', 'is_customer': True, 'phone': '5512349999',
        })
        self.env['res.partner.discount.rule'].create({
            'partner_id': partner.id, 'product_id': self.base.id, 'applied_on': '0_product',
            'tint_color_id': self.color.id, 'rule_type': 'fixed_price', 'fixed_price': 174,
        })

        with Form(order) as order_form:
            order_form.partner_id = partner
        self.assertEqual(line.price_unit, 174)
        self.assertFalse(line.tint_snapshot['pricelist_rule_id'])
        self.assertEqual(line.price_origin, 'tint_fixed_price')
        self.assertEqual(line.pricing_rule_type, 'fixed_price')
        self.assertEqual(line.discount, 0)
        self.assertEqual(line.price_origin_label, 'Precio fijo de acuerdo del entintado: %s' % self._money(line, 174))

    def test_reprice_applies_range_after_rule(self):
        limits = self.env['lines.product.presentation'].create({
            'line_id': self.env['lines.product'].create({
                'name': 'Línea recálculo',
                'scheme': self.env['tint.schema'].create({'name': 'Esquema recálculo'}).id,
            }).id,
            'presentation_id': self.size.id, 'price_min': 150, 'price_max': 300,
        })
        self.base.product_tmpl_id.lines_product_id = limits.line_id
        order = self._order()
        line = order._apply_tint(self.formula, self.base, 1)
        self.assertEqual(line.price_unit, 224)

        half, half_rule = self._half_price_pricelist()
        order.pricelist_id = half
        self.assertEqual(line.price_unit, 150)
        self.assertEqual(line.price_origin, 'tint_pricelist')
        self.assertEqual(line.price_origin_label, '%s → Ajustado al mínimo de la presentación: %s' % (
            self._rule_chain(line, half, half_rule, 112), self._money(line, 150)))

        fixed, fixed_rule = self._tint_pricelist(
            compute_price='fixed', fixed_price=100)
        order.pricelist_id = fixed
        self.assertEqual(line.price_unit, 100)
        self.assertTrue(line.tint_snapshot['pricelist_fixed'])
        self.assertEqual(line.price_origin, 'tint_pricelist')
        self.assertEqual(line.price_origin_label, self._rule_chain(line, fixed, fixed_rule, 100, fixed=True))

    def test_rule_and_range_maximum_in_origin_label(self):
        limits = self.env['lines.product.presentation'].create({
            'line_id': self.env['lines.product'].create({
                'name': 'Línea máximo origen',
                'scheme': self.env['tint.schema'].create({'name': 'Esquema máximo origen'}).id,
            }).id,
            'presentation_id': self.size.id, 'price_min': 100, 'price_max': 180,
        })
        self.base.product_tmpl_id.lines_product_id = limits.line_id
        pricelist, rule = self._tint_pricelist(percent_price=10)
        line = self._pricelist_order(pricelist)._apply_tint(self.formula, self.base, 1)

        self.assertEqual(line.price_unit, 180)
        self.assertEqual(line.price_origin, 'tint_pricelist')
        self.assertEqual(line.price_origin_label, '%s → Ajustado al máximo de la presentación: %s' % (
            self._rule_chain(line, pricelist, rule, 201.6), self._money(line, 180)))

    def test_range_adjustment_updates_origin_label(self):
        line = self._order()._apply_tint(self.formula, self.base, 1)
        self.assertEqual(line.price_unit, 224)
        scheme = self.env['tint.schema'].create({'name': 'Esquema ajuste origen'})
        product_line = self.env['lines.product'].create({'name': 'Línea ajuste origen', 'scheme': scheme.id})
        self.base.product_tmpl_id.lines_product_id = product_line
        self.env['lines.product.presentation'].create({
            'line_id': product_line.id, 'presentation_id': self.size.id, 'price_min': 100, 'price_max': 200,
        })

        line.order_id.action_apply_tint_price_ranges()
        self.assertEqual(line.price_unit, 200)
        self.assertEqual(line.price_origin, 'tint')
        expected = '%s → Ajustado al máximo de la presentación: %s' % (
            self._list_chain(line), self._money(line, 200))
        self.assertEqual(line.price_origin_label, expected)
        self.assertEqual(line.tint_snapshot['price_origin_label'], expected)

        self.env['lines.product.presentation'].search([('line_id', '=', product_line.id)]).write({
            'price_min': 210, 'price_max': 300,
        })
        line.order_id.action_apply_tint_price_ranges()
        self.assertEqual(line.price_unit, 210)
        self.assertEqual(line.price_origin_label, '%s → Ajustado al mínimo de la presentación: %s' % (
            self._list_chain(line), self._money(line, 210)))

    def test_snapshot_without_price_origin_stays_tint(self):
        from odoo.addons.entintados_pdv.models.sale_tint import _TINT_OPERATION
        pricelist, _rule = self._tint_pricelist(percent_price=10)
        line = self._pricelist_order(pricelist)._apply_tint(self.formula, self.base, 1)
        snapshot = dict(line.tint_snapshot)
        snapshot.pop('price_origin')
        snapshot.pop('price_origin_label')
        line.with_context(_tint_operation=_TINT_OPERATION).write({'tint_snapshot': snapshot})

        self.assertEqual(line.price_origin, 'tint')
        self.assertEqual(line.price_origin_label, snapshot['pricelist_label'])

    def test_confirmed_order_keeps_tint_price(self):
        order = self._order()
        line = order._apply_tint(self.formula, self.base, 1)
        location = order.warehouse_id.lot_stock_id
        self.env['stock.quant']._update_available_quantity(self.base, location, 1)
        self.env['stock.quant']._update_available_quantity(self.colorant, location, 12)
        order.action_confirm()

        self.env['product.pricelist.item'].create({
            'pricelist_id': order.pricelist_id.id, 'display_applied_on': '4_entintado',
            'tint_base_product_id': self.base.id, 'tint_color_id': self.color.id,
            'compute_price': 'percentage', 'percent_price': 50,
        })
        order._recompute_prices()
        self.assertEqual(line.price_unit, 224)

    def test_snapshot_without_list_prices_keeps_price(self):
        from odoo.addons.entintados_pdv.models.sale_tint import _TINT_OPERATION
        order = self._order()
        line = order._apply_tint(self.formula, self.base, 1)
        snapshot = dict(line.tint_snapshot)
        snapshot.pop('base_list_price')
        snapshot.pop('colorants_list_price')
        line.with_context(_tint_operation=_TINT_OPERATION).write({'tint_snapshot': snapshot})

        order.pricelist_id = self._half_price_pricelist()[0]
        self.assertEqual(line.price_unit, 224)

    def test_tint_price_follows_pricelist_changes(self):
        pricelist, rule = self._tint_pricelist(percent_price=10)
        order = self._pricelist_order(pricelist)
        line = order._apply_tint(self.formula, self.base, 1)
        self.assertAlmostEqual(line.price_unit, 201.6)

        other = self._tint_pricelist(percent_price=30)[0]
        order.pricelist_id = other

        self.assertAlmostEqual(line.price_unit, 156.8)
        self.assertEqual(line.tint_snapshot['pricelist_id'], other.id)

    def test_range_adjustment_respects_fixed_pricelist_rule(self):
        scheme = self.env['tint.schema'].create({'name': 'Esquema rango tarifa fija'})
        line = self.env['lines.product'].create({'name': 'Línea rango tarifa fija', 'scheme': scheme.id})
        self.base.product_tmpl_id.lines_product_id = line
        self.env['lines.product.presentation'].create({
            'line_id': line.id, 'presentation_id': self.size.id, 'price_min': 100, 'price_max': 150,
        })
        pricelist, _rule = self._tint_pricelist(compute_price='fixed', fixed_price=280)
        order = self._pricelist_order(pricelist)
        tinted = order._apply_tint(self.formula, self.base, 1)

        self.assertEqual(tinted.price_unit, 280)
        self.assertTrue(tinted.tint_snapshot['pricelist_fixed'])
        self.assertFalse(order.has_tints_outside_range)
        order.action_apply_tint_price_ranges()
        self.assertEqual(tinted.price_unit, 280)

    def test_loose_colorants_and_forged_recipe_blocked(self):
        order = self._order()
        for values in ({'product_id': self.colorant.id},
                       {'product_id': self.base.id, 'tint_snapshot': {'base_only': True}}):
            with self.assertRaises(ValidationError), self.cr.savepoint():
                self.env['sale.order.line'].create({'order_id': order.id, **values})

    def test_invalid_quantity_and_base(self):
        order = self._order()
        for quantity in (0, -1, 1.5):
            with self.assertRaises(ValidationError), self.cr.savepoint():
                order._apply_tint(self.formula, self.base, quantity)
        with self.assertRaises(ValidationError), self.cr.savepoint():
            order._apply_tint(self.formula, self.colorant, 1)

    def test_delete_base_directly_removes_only_that_tint(self):
        order = self._order()
        first = order._apply_tint(self.formula, self.base, 1)
        second = order._apply_tint(self.formula, self.base, 2)
        first.unlink()
        self.assertEqual(order.order_line, second)
        self.assertEqual(order.amount_untaxed, 448)

    def test_delete_whole_draft_quotation(self):
        order = self._order()
        order._apply_tint(self.formula, self.base, 1)
        line_ids = order.order_line.ids
        order.unlink()
        self.assertFalse(order.exists())
        self.assertFalse(self.env['sale.order.line'].browse(line_ids).exists())

    def test_confirmed_base_cannot_be_deleted(self):
        order = self._order()
        line = order._apply_tint(self.formula, self.base, 1)
        order.state = 'sale'
        with self.assertRaises(ValidationError), self.cr.savepoint():
            line.unlink()

    def test_wizard_form_and_preview(self):
        order = self._order()
        with Form(self.env['sale.tint.wizard'].with_context(default_order_id=order.id)) as wizard:
            wizard.color_id = self.color
            self.assertEqual(wizard.formula_id, self.formula)
            self.assertEqual(wizard.base_id, self.base)
            wizard.quantity = 2
            self.assertEqual(wizard.amount_total, 448)
        wizard.record.action_apply()
        self.assertEqual(len(order.order_line), 1)
        self.assertEqual(order.amount_untaxed, 448)

    def test_wizard_shows_pricelist_breakdown(self):
        pricelist, rule = self._tint_pricelist(percent_price=10, min_quantity=2)
        order = self._pricelist_order(pricelist)
        with Form(self.env['sale.tint.wizard'].with_context(default_order_id=order.id)) as wizard:
            wizard.color_id = self.color
            self.assertEqual(wizard.unit_price, 224)
            self.assertNotIn(rule.name, wizard.preview_html)
            wizard.quantity = 2
            self.assertAlmostEqual(wizard.unit_price, 201.6)
            label = 'Tarifa «%s»: %s' % (pricelist.name, rule.name)
            self.assertIn(label, wizard.price_notice)
            self.assertIn(label, wizard.preview_html)
            self.assertIn('Precio de lista (base más colorantes)', wizard.preview_html)
        wizard.record.action_apply()
        self.assertAlmostEqual(order.order_line.price_unit, 201.6)

    def _tint_agreement(self, **values):
        values.setdefault('rule_type', 'discount')
        return self.env['res.partner.discount.rule'].create({
            'partner_id': self.partner.id, 'applied_on': '0_product',
            'product_id': self.base.id, 'tint_color_id': self.color.id,
            **values,
        })

    def test_wizard_shows_discount_agreement(self):
        self._tint_agreement(discount=10)
        order = self._order()
        with Form(self.env['sale.tint.wizard'].with_context(default_order_id=order.id)) as wizard:
            wizard.color_id = self.color
            wizard.quantity = 2
            self.assertEqual(wizard.unit_price, 224)
            self.assertAlmostEqual(wizard.amount_total, 403.2)
            self.assertIn('Acuerdo Entintado · 10%', wizard.price_notice)
            self.assertIn('Acuerdo Entintado · 10%', wizard.preview_html)
            self.assertIn('22.40', wizard.preview_html)
            self.assertIn('Precio neto por envase', wizard.preview_html)
        wizard.record.action_apply()
        line = order.order_line
        self.assertEqual((line.price_unit, line.discount), (224, 10))
        self.assertAlmostEqual(order.amount_untaxed, 403.2)

    def test_wizard_shows_fixed_price_agreement(self):
        self._tint_agreement(rule_type='fixed_price', fixed_price=150)
        order = self._order()
        with Form(self.env['sale.tint.wizard'].with_context(default_order_id=order.id)) as wizard:
            wizard.color_id = self.color
            self.assertEqual(wizard.unit_price, 150)
            self.assertEqual(wizard.amount_total, 150)
            self.assertIn('Precio fijo de acuerdo del entintado', wizard.price_notice)
            self.assertIn('Precio fijo de acuerdo', wizard.preview_html)
            self.assertNotIn('Precio de lista (base más colorantes)', wizard.preview_html)

    def test_button_tint_in_order_line_controls(self):
        from lxml import etree
        arch = etree.fromstring(self.env['sale.order'].get_view(view_type='form')['arch'])
        list_buttons = arch.xpath('//field[@name="order_line"]/list/control/button[@name="action_add_tint"]')
        self.assertTrue(list_buttons)
        preceding_list = [sibling.get('name') for sibling in list_buttons[0].itersiblings(preceding=True)]
        self.assertIn('add_product_control', preceding_list)

        kanban_buttons = arch.xpath('//field[@name="order_line"]/kanban/control/button[@name="action_add_tint"]')
        self.assertTrue(kanban_buttons)
        self.assertEqual(kanban_buttons[0].get('string'), 'Entintado')
        preceding_kanban = [sibling.get('name') for sibling in kanban_buttons[0].itersiblings(preceding=True)]
        self.assertIn('add_product_control', preceding_kanban)

        order = self._order()
        action = self.env['sale.order.line'].with_context(order_id=order.id).action_add_tint()
        self.assertEqual(action.get('res_model'), 'sale.tint.wizard')
        self.assertEqual(action.get('context', {}).get('default_order_id'), order.id)

    def test_report_has_only_color_without_recipe_or_automatic_sections(self):
        order = self._order()
        order._apply_tint(self.formula, self.base, 1)
        html, _ = self.env['ir.actions.report']._render_qweb_html('sale.action_report_saleorder', order.ids)
        self.assertIn('Rojo Sangre prueba', html.decode())
        self.assertNotIn('12 Pts.', html.decode())
        self.assertNotIn('Fórmula por envase:', html.decode())
        self.assertNotIn('Otros productos', html.decode())
        self.assertFalse(order.order_line.filtered('display_type'))

    def test_seller_can_add_existing_formula(self):
        seller = new_test_user(self.env, login='flat_tint_seller', groups='sales_team.group_sale_salesman')
        partner = self.env['res.partner'].create({'name': 'Cliente vendedor', 'is_customer': True,
                                                'phone': '5555555555', 'user_id': seller.id})
        order = self.env['sale.order'].with_user(seller).create({'partner_id': partner.id})
        self.env['sale.tint.wizard'].with_user(seller).create({
            'order_id': order.id, 'formula_id': self.formula.id, 'base_id': self.base.id, 'quantity': 1}).action_apply()
        self.assertEqual(order.amount_untaxed, 224)
        self.assertEqual(len(order.order_line), 1)

    def test_flat_base_can_be_reordered_without_changing_recipe(self):
        order = self._order()
        line = order._apply_tint(self.formula, self.base, 1)
        line.sequence = 99
        self.assertEqual(line.sequence, 99)
        self.assertEqual(line._tint_recipe()['doses'][0]['points'], 12)
        self.assertEqual(line.price_unit, 224)

    def _prepare_delivery(self, containers=2, colorant_stock=100, confirm=True):
        # Confirmar la venta valida la entrega en el mismo paso.
        order = self._order()
        location = order.warehouse_id.lot_stock_id
        self.env['stock.quant']._update_available_quantity(self.base, location, 100)
        if colorant_stock:
            self.env['stock.quant']._update_available_quantity(self.colorant, location, colorant_stock)
        order._apply_tint(self.formula, self.base, containers)
        if confirm:
            order.action_confirm()
        return order, location

    def _qty(self, product, location):
        return product.with_context(location=location.id).qty_available

    def test_delivery_consumes_colorants_without_sale_lines(self):
        order, location = self._prepare_delivery()
        picking = order.picking_ids
        self.assertEqual(picking.state, 'done')
        self.assertEqual(picking.move_ids.product_id, self.base | self.colorant)
        consumption = picking._tint_consumption_moves()
        self.assertEqual(consumption.product_id, self.colorant)
        self.assertEqual(consumption.quantity, 24)
        self.assertEqual(consumption.state, 'done')
        self.assertEqual(consumption.picking_id, picking)
        self.assertFalse(consumption.sale_line_id)
        self.assertFalse(order.order_line.filtered(lambda l: l.product_id == self.colorant))
        self.assertEqual(self._qty(self.colorant, location), 76)

    def test_delivery_native_validate(self):
        order, location = self._prepare_delivery()
        picking = order.picking_ids
        picking.move_ids.picked = True
        picking.with_context(skip_backorder=True, skip_sms=True).button_validate()
        self.assertEqual(picking.state, 'done')
        self.assertEqual(picking.move_ids.product_id, self.base | self.colorant)
        self.assertEqual(picking._tint_consumption_moves().description_picking, self.colorant.display_name)
        self.assertFalse(order.order_line.filtered(lambda line: line.product_id == self.colorant))
        self.assertEqual(self.colorant.with_context(location=location.id).qty_available, 76)

    def test_delivered_tint_invoice_and_material_consumption_are_consistent(self):
        self.base.invoice_policy = 'delivery'
        order, location = self._prepare_delivery()
        expected = self.base.display_name + ' + [%s] %s' % (self.color.code, self.color.name)
        picking = order.picking_ids
        self.assertEqual(picking.move_ids.filtered(lambda move: move.product_id == self.base).description_picking,
                         self.base.display_name)
        invoice = order._create_invoices()
        lines = invoice.invoice_line_ids.filtered(lambda line: line.display_type == 'product')
        self.assertEqual(lines.product_id, self.base)
        self.assertEqual(lines.quantity, 2)
        self.assertEqual(lines.price_unit, 224)
        self.assertEqual(lines.name, expected)
        self.assertEqual(invoice.amount_untaxed, 448)
        self.assertEqual(self._qty(self.base, location), 98)
        self.assertEqual(self._qty(self.colorant, location), 76)

    def test_colorant_shortage_leaves_delivery_waiting(self):
        order, location = self._prepare_delivery(colorant_stock=0)
        self.assertEqual(order.state, 'sale')
        self.assertTrue(order.delivery_waiting_stock)
        self.assertFalse(order.picking_ids)
        self.assertEqual(self._qty(self.base, location), 100)
        request = self.env['branch.purchase.request'].search([('sale_order_id', '=', order.id)])
        self.assertEqual(request.line_ids.mapped(lambda line: (line.product_id, line.quantity)), [(self.colorant, 24)])

        order.action_release_waiting_delivery()
        self.assertTrue(order.delivery_waiting_stock)
        self.assertFalse(order.picking_ids)

        self.env['stock.quant']._update_available_quantity(self.colorant, location, 100)
        self.env.invalidate_all()
        order.action_release_waiting_delivery()
        self.assertFalse(order.delivery_waiting_stock)
        self.assertEqual(order.picking_ids.state, 'done')
        self.assertEqual(self._qty(self.base, location), 98)
        self.assertEqual(self._qty(self.colorant, location), 76)

    def test_delivery_keeps_snapshot_after_formula_changes(self):
        order, location = self._prepare_delivery(confirm=False)
        self.formula.line_ids.points = 20
        order.action_confirm()
        self.assertEqual(self._qty(self.colorant, location), 76)

    def test_delivery_converts_points_to_ounce_inventory(self):
        self.colorant.uom_id = self.env.ref('entintados_pdv.uom_tint_ounce')
        self.colorant.list_price = 96
        __, location = self._prepare_delivery(colorant_stock=10)
        self.assertAlmostEqual(self._qty(self.colorant, location), 9.5)

    def test_two_tints_share_base_without_merging_their_recipes(self):
        order = self._order()
        location = order.warehouse_id.lot_stock_id
        for product in (self.base, self.colorant):
            self.env['stock.quant']._update_available_quantity(product, location, 100)
        order._apply_tint(self.formula, self.base, 1)
        self.formula.line_ids.points = 8
        order._apply_tint(self.formula, self.base, 1)
        order.action_confirm()
        self.assertEqual(self._qty(self.colorant, location), 80)
        self.assertEqual(sorted(order.picking_ids._tint_consumption_moves().mapped('quantity')), [8, 12])

    def test_return_restores_inventory_without_selling_colorants(self):
        order, location = self._prepare_delivery()
        delivery = order.picking_ids
        self.assertEqual(delivery.state, 'done')
        wizard = self.env['stock.return.picking'].create({'picking_id': delivery.id})
        self.assertNotIn(self.colorant, wizard.product_return_moves.product_id)
        wizard.product_return_moves.filtered(lambda line: line.product_id == self.base).quantity = 2
        returned = wizard._create_return()
        for move in returned.move_ids:
            move.quantity = move.product_uom_qty
            move.picked = True
        returned.with_context(skip_stock_return_credit=True)._action_done()
        self.assertEqual(self._qty(self.colorant, location), 100)
        self.assertFalse(order.order_line.filtered(lambda line: line.product_id == self.colorant))
        self.assertEqual(order.amount_untaxed, 448)

    def test_consumption_cannot_be_forged(self):
        order, _location = self._prepare_delivery()
        base_move = order.picking_ids.move_ids.filtered(lambda move: move.product_id == self.base)
        with self.assertRaises(ValidationError), self.cr.savepoint():
            base_move.copy({'tint_base_move_id': base_move.id})


@tagged('post_install', '-at_install')
class TestSaleTintBaseAgreements(TransactionCase):
    """Un entintado sin acuerdo con color toma los acuerdos de su base: el descuento de
    producto, línea o esquema sobre la parte de la base y el global completo."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        base_type = cls.env['tint.base.type'].search([('code', '=', 'W')], limit=1)
        size = cls.env['tint.size'].search([('code', '=', 'G')], limit=1)
        point = cls.env.ref('entintados_pdv.uom_tint_point')
        cls.scheme = cls.env['tint.schema'].create({'name': 'Esquema acuerdos base'})
        cls.product_line = cls.env['lines.product'].create({
            'name': 'Línea acuerdos base', 'scheme': cls.scheme.id})
        cls.base = cls.env['product.product'].create({
            'name': 'Base acuerdos base', 'default_code': 'TEST-BASE-AGR',
            'tint_role': 'base', 'tint_base_type_id': base_type.id, 'tint_size_id': size.id,
            'list_price': 240, 'taxes_id': [Command.clear()], 'is_storable': True,
            'lines_product_id': cls.product_line.id,
        })
        cls.colorant = cls.env['product.product'].create({
            'name': 'Colorante acuerdos base', 'default_code': 'TEST-COL-AGR',
            'tint_role': 'colorant', 'uom_id': point.id, 'list_price': 5,
            'taxes_id': [Command.clear()], 'is_storable': True,
        })
        gallery = cls.env['tint.gallery'].search([], limit=1)
        cls.color = cls.env['tint.color'].create({
            'name': 'Aguamarina acuerdos base', 'gallery_id': gallery.id, 'code_number': '9871'})
        cls.other_color = cls.env['tint.color'].create({
            'name': 'Ocre acuerdos base', 'gallery_id': gallery.id, 'code_number': '9872'})
        cls.formula, cls.other_formula = cls.env['tint.color.formula'].create([{
            'color_id': color.id, 'base_type_id': base_type.id, 'size_id': size.id,
            'line_ids': [Command.create({'colorant_id': cls.colorant.id, 'points': 12})],
        } for color in (cls.color, cls.other_color)])
        cls.partner = cls.env['res.partner'].create({
            'name': 'Cliente acuerdos base', 'is_customer': True, 'phone': '5555555556'})

    def _rule(self, **values):
        values.setdefault('applied_on', '0_product')
        values.setdefault('rule_type', 'discount')
        if values['applied_on'] == '0_product':
            values.setdefault('product_id', self.base.id)
        return self.env['res.partner.discount.rule'].create({'partner_id': self.partner.id, **values})

    def _tint(self, formula=None):
        order = self.env['sale.order'].create({'partner_id': self.partner.id})
        return order._apply_tint(formula or self.formula, self.base, 1)

    def test_product_discount_applies_on_base_share(self):
        self._rule(discount=10)
        line = self._tint()
        self.assertEqual((line.price_unit, line.discount), (300, 8))
        self.assertEqual(line.price_subtotal, 276)
        self.assertEqual(
            (line.pricing_rule_type, line.pricing_rule_origin), ('product', 'Base: Producto · 8%'))
        alone = line.order_id.order_line.create({
            'order_id': line.order_id.id, 'product_id': self.base.id, 'product_uom_qty': 1})
        self.assertEqual(alone.discount, 10)

    def test_line_and_scheme_discounts_apply_on_base_share(self):
        cases = [
            ({'applied_on': '1_line', 'line_id': self.product_line.id},
             'line', 'Base: Línea Línea acuerdos base · 8%'),
            ({'applied_on': '2_scheme', 'scheme_id': self.scheme.id},
             'scheme', 'Base: Esquema Esquema acuerdos base · 8%'),
        ]
        for values, rule_type, badge in cases:
            with self.subTest(rule_type=rule_type):
                rule = self._rule(discount=10, **values)
                line = self._tint()
                self.assertEqual(line.discount, 8)
                self.assertEqual((line.pricing_rule_type, line.pricing_rule_origin), (rule_type, badge))
                rule.unlink()

    def test_global_discount_applies_in_full(self):
        self.partner.discount = 0.1
        line = self._tint()
        self.assertEqual((line.discount, line.pricing_rule_type), (10, 'global'))
        self.assertEqual(line.price_subtotal, 270)

    def test_color_agreement_excludes_base_agreement(self):
        self._rule(discount=10)
        self._rule(discount=5, tint_color_id=self.color.id)
        line = self._tint()
        self.assertEqual((line.discount, line.pricing_rule_type), (5, 'tint'))
        self.assertEqual(line.pricing_rule_origin, 'Entintado · 5%')
        other = self._tint(self.other_formula)
        self.assertEqual((other.discount, other.pricing_rule_type), (8, 'product'))

    def test_zero_list_price_takes_no_base_discount(self):
        self._rule(discount=10)
        self.base.list_price = 0
        self.colorant.list_price = 0
        line = self._tint()
        self.assertEqual((line.discount, line.pricing_rule_type), (0, 'none'))

    def test_partner_change_takes_new_partner_base_agreement(self):
        other = self.env['res.partner'].create({
            'name': 'Otro cliente acuerdos base', 'is_customer': True, 'phone': '5555555557'})
        self.env['res.partner.discount.rule'].create({
            'partner_id': other.id, 'applied_on': '0_product', 'rule_type': 'discount',
            'product_id': self.base.id, 'discount': 10,
        })
        line = self._tint()
        order = line.order_id
        self.assertEqual((line.discount, line.pricing_rule_type), (0, 'none'))

        order.write({'partner_id': other.id})
        self.assertEqual((line.discount, line.pricing_rule_type), (8, 'product'))

        with Form(order) as order_form:
            order_form.partner_id = self.partner
        self.assertEqual((line.discount, line.pricing_rule_type), (0, 'none'))

    def test_pricelist_change_keeps_base_share_discount(self):
        self._rule(discount=10)
        pricelist = self.env['product.pricelist'].create({'name': 'Tarifa acuerdos base'})
        self.env['product.pricelist.item'].create({
            'pricelist_id': pricelist.id, 'display_applied_on': '4_entintado',
            'tint_base_product_id': self.base.id, 'compute_price': 'percentage', 'percent_price': 10,
        })
        line = self._tint()

        line.order_id.write({'pricelist_id': pricelist.id})

        self.assertEqual((line.price_unit, line.discount, line.pricing_rule_type), (270, 8, 'product'))
        self.assertAlmostEqual(line.price_subtotal, 248.4)

    def test_confirmed_order_keeps_discount_without_base_agreement(self):
        line = self._tint()
        order = line.order_id
        location = order.warehouse_id.lot_stock_id
        for product in (self.base, self.colorant):
            self.env['stock.quant']._update_available_quantity(product, location, 100)
        order.action_confirm()
        self._rule(discount=10)

        order._recompute_prices()

        self.assertEqual((line.discount, line.pricing_rule_type), (0, 'none'))

    def _wizard(self):
        order = self.env['sale.order'].create({'partner_id': self.partner.id})
        wizard = Form(self.env['sale.tint.wizard'].with_context(default_order_id=order.id))
        wizard.color_id = self.color
        wizard.formula_id = self.formula
        wizard.base_id = self.base
        return wizard

    def test_wizard_shows_base_discount_agreement(self):
        self._rule(discount=10)
        wizard = self._wizard()
        label = 'Acuerdo de la base: Producto 10% (8% del entintado)'
        self.assertEqual(wizard.unit_price, 300)
        self.assertAlmostEqual(wizard.amount_total, 276)
        self.assertIn(label, wizard.price_notice)
        self.assertIn(label, wizard.preview_html)
        self.assertIn('Precio neto por envase', wizard.preview_html)

    def test_wizard_shows_global_discount_agreement(self):
        self.partner.discount = 0.1
        wizard = self._wizard()
        self.assertAlmostEqual(wizard.amount_total, 270)
        self.assertIn('Acuerdo Cliente · 10%', wizard.preview_html)

    def test_wizard_shows_base_fixed_price(self):
        self._rule(rule_type='fixed_price', fixed_price=200)
        wizard = self._wizard()
        self.assertEqual(wizard.unit_price, 260)
        self.assertEqual(wizard.amount_total, 260)
        self.assertIn('Base (precio fijo de acuerdo)', wizard.preview_html)
        self.assertIn('Precio de lista (base más colorantes)', wizard.preview_html)

    def _parity_pricelist(self):
        pricelist = self.env['product.pricelist'].create({'name': 'Tarifa paridad acuerdos base'})
        self.env['product.pricelist.item'].create({
            'pricelist_id': pricelist.id, 'display_applied_on': '4_entintado',
            'tint_base_product_id': self.base.id, 'compute_price': 'percentage', 'percent_price': 10,
        })
        return self.env['sale.order'].create({'partner_id': self.partner.id, 'pricelist_id': pricelist.id})

    def test_same_base_discount_as_pos(self):
        """Mismos datos que la prueba de paridad de caja en `tint_order.test.js`: base 240,
        colorantes 60, regla -10 % y acuerdo de producto de la base del 10 %."""
        self._rule(discount=10)
        line = self._parity_pricelist()._apply_tint(self.formula, self.base, 1)
        self.assertEqual((line.price_unit, line.discount), (270, 8))

    def test_same_base_fixed_price_as_pos(self):
        self._rule(rule_type='fixed_price', fixed_price=200)
        line = self._parity_pricelist()._apply_tint(self.formula, self.base, 1)
        self.assertEqual((line.price_unit, line.discount, line.pricing_rule_type), (234, 0, 'base_fixed_price'))
