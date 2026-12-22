# -*- coding: utf-8 -*-

from uuid import uuid4

from odoo import Command
from odoo.exceptions import UserError
from odoo.tests.common import TransactionCase, tagged


@tagged('post_install', '-at_install')
class TestPosPricingPersistence(TransactionCase):
    """El pedido del PDV guarda su acuerdo, su promoción y el origen de su precio, y el
    servidor rechaza las combinaciones que no pueden darse en una línea."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.company = cls.env.company
        cls.partner = cls._create_customer('Cliente PDV precios')
        cls.pricelist = cls.env['product.pricelist'].create({
            'name': 'Tarifa PDV precios',
            'currency_id': cls.company.currency_id.id,
            'company_id': cls.company.id,
        })
        cls.config = cls.env['pos.config'].create({
            'name': 'Caja precios',
            'pricelist_id': cls.pricelist.id,
        })
        cls.session = cls.env['pos.session'].create({
            'config_id': cls.config.id,
            'user_id': cls.env.uid,
            'state': 'opened',
        })
        cls.product = cls._create_product('Esmalte PDV precios')
        cls.other_product = cls._create_product('Brocha PDV precios')

        white = cls.env['tint.base.type'].search([('code', '=', 'W')], limit=1)
        gallon = cls.env['tint.size'].search([('code', '=', 'G')], limit=1)
        cls.base = cls.env['product.template'].create({
            'name': 'Base W galón precios',
            'is_storable': True,
            'tint_role': 'base',
            'tint_base_type_id': white.id,
            'tint_size_id': gallon.id,
            'available_in_pos': True,
        }).product_variant_id
        cls.colorant = cls.env['product.template'].create({
            'name': 'Colorante precios',
            'uom_id': cls.env.ref('entintados_pdv.uom_tint_point').id,
            'is_storable': True,
            'tint_role': 'colorant',
        }).product_variant_id

        cls.program = cls.env['loyalty.program'].create({
            'name': 'Promoción PDV precios',
            'program_type': 'promotion',
            'applies_on': 'current',
        })
        cls.order_reward = cls.env['loyalty.reward'].create({
            'program_id': cls.program.id,
            'reward_type': 'discount',
            'discount': 20.0,
            'discount_mode': 'percent',
            'discount_applicability': 'order',
        })
        cls.line_reward = cls.env['loyalty.reward'].create({
            'program_id': cls.program.id,
            'reward_type': 'discount',
            'discount': 15.0,
            'discount_mode': 'percent',
            'discount_applicability': 'specific',
            'discount_product_ids': [Command.set(cls.product.ids)],
        })
        cls.combo_choices = []
        for name, base_price in (('Pintura', 500.0), ('Rodillo', 150.0), ('Brocha', 50.0)):
            product = cls._create_product(f'{name} combo precios')
            combo = cls.env['product.combo'].create({
                'name': f'{name} precios',
                'base_price': base_price,
                'combo_item_ids': [Command.create({'product_id': product.id})],
            })
            cls.combo_choices.append((product, combo))
        cls.combo_product = cls.env['product.product'].create({
            'name': 'Paquete combo precios',
            'type': 'combo',
            'list_price': 1000.0,
            'available_in_pos': True,
            'taxes_id': [Command.clear()],
            'combo_ids': [Command.set([combo.id for _product, combo in cls.combo_choices])],
        })

        cls.amount_reward = cls.env['loyalty.reward'].create({
            'program_id': cls.program.id,
            'reward_type': 'discount',
            'discount': 50.0,
            'discount_mode': 'per_order',
            'discount_applicability': 'order',
        })

    @classmethod
    def _create_customer(cls, name):
        return cls.env['res.partner'].create({
            'name': name,
            'is_customer': True,
            'phone': '5551234567',
        })

    @classmethod
    def _create_product(cls, name):
        return cls.env['product.product'].create({
            'name': name,
            'list_price': 100.0,
            'type': 'consu',
            'available_in_pos': True,
            'taxes_id': [Command.clear()],
        })

    def _line(self, product, line_uuid=None, **values):
        return (0, 0, {
            'uuid': line_uuid or str(uuid4()),
            'product_id': product.id,
            'qty': 1,
            'price_unit': 100.0,
            'price_subtotal': 100.0,
            'price_subtotal_incl': 100.0,
            'tax_ids': [],
            **values,
        })

    def _sync(self, lines, mapping=None, **order_values):
        order = {
            'uuid': str(uuid4()),
            'session_id': self.session.id,
            'partner_id': self.partner.id,
            'state': 'draft',
            'amount_paid': 0.0,
            'amount_return': 0.0,
            'amount_tax': 0.0,
            'amount_total': 0.0,
            'lines': lines,
            'payment_ids': [],
            **order_values,
        }
        if mapping:
            order['relations_uuid_mapping'] = {'pos.order.line': mapping}
        result = self.env['pos.order'].sync_from_ui([order])
        return self.env['pos.order'].browse(result['pos.order'][0]['id'])

    def _tinted(self, base_values=None, colorant_values=None):
        """Base entintada con un colorante hijo, como la envía la caja."""
        base_uuid, colorant_uuid = str(uuid4()), str(uuid4())
        lines = [
            self._line(self.base, base_uuid, **(base_values or {})),
            self._line(self.colorant, colorant_uuid, qty=24, price_unit=0.0,
                       price_subtotal=0.0, price_subtotal_incl=0.0, **(colorant_values or {})),
        ]
        return lines, {colorant_uuid: {'combo_parent_id': base_uuid}}

    def _combo(self, package_values=None, item_values=None):
        """Paquete de combo con sus tres productos, como lo envía la caja."""
        package_uuid = str(uuid4())
        lines = [self._line(self.combo_product, package_uuid, price_unit=0.0, price_subtotal=0.0,
                            price_subtotal_incl=0.0, **(package_values or {}))]
        mapping = {}
        item_values = item_values or [{}] * len(self.combo_choices)
        for (product, combo), values in zip(self.combo_choices, item_values):
            item_uuid = str(uuid4())
            lines.append(self._line(product, item_uuid, combo_item_id=combo.combo_item_ids.id, **values))
            mapping[item_uuid] = {'combo_parent_id': package_uuid}
        return lines, mapping

    def _create_order(self, line_values, **order_values):
        return self.env['pos.order'].create({
            'session_id': self.session.id,
            'partner_id': self.partner.id,
            'amount_total': 100.0,
            'amount_tax': 0.0,
            'amount_paid': 0.0,
            'amount_return': 0.0,
            'lines': [Command.create({
                'product_id': self.product.id,
                'qty': 1,
                'price_unit': 100.0,
                'price_subtotal': 100.0,
                'price_subtotal_incl': 100.0,
                **line_values,
            })],
            **order_values,
        })

    # --- Persistencia ---------------------------------------------------

    def test_line_promotion_is_persisted(self):
        order = self._sync(
            [self._line(self.product, discount=20.0, pricing_rule_type='promo',
                        promo_reward_id=self.order_reward.id)],
            order_promo_reward_id=self.order_reward.id,
        )
        self.assertEqual(order.order_promo_reward_id, self.order_reward)
        self.assertEqual(order.lines.promo_reward_id, self.order_reward)
        self.assertEqual(order.lines.pricing_rule_type, 'promo')

    def test_pos_promotion_counts_usage(self):
        initial = self.program.order_count
        self._create_order(
            {'discount': 15.0, 'pricing_rule_type': 'promo', 'promo_reward_id': self.line_reward.id},
            state='paid', amount_paid=85.0,
        )
        self.program.invalidate_recordset(['order_count'])
        self.assertEqual(self.program.order_count, initial + 1)

    def test_manual_pricing_rule_type_accepted(self):
        order = self._sync([self._line(self.product, discount=5.0, pricing_rule_type='manual',
                                       pricing_rule_origin='Manual · 5%')])
        self.assertEqual(order.lines.pricing_rule_type, 'manual')

    def test_selection_values_match_sales(self):
        pos_fields = self.env['pos.order.line']._fields
        sale_fields = self.env['sale.order.line']._fields
        for name in ('price_origin', 'pricing_rule_type'):
            pos_values = [value for value, _label in pos_fields[name].selection]
            sale_values = [value for value, _label in sale_fields[name].selection]
            self.assertEqual(pos_values, sale_values, name)
        origins = [value for value, _label in pos_fields['price_origin'].selection]
        self.assertNotIn('agreement', origins)
        self.assertNotIn('promo', origins)
        self.assertIn('manual', [value for value, _label in pos_fields['pricing_rule_type'].selection])

    # --- Coherencia (C1–C6) ---------------------------------------------

    def test_rejects_fixed_price_with_discount(self):
        with self.assertRaisesRegex(UserError, 'tiene precio fijo de acuerdo: no admite descuento'):
            self._sync([self._line(self.product, discount=10.0, pricing_rule_type='fixed_price')])

    def test_rejects_non_line_promotion_reward(self):
        with self.assertRaisesRegex(UserError, 'no es una promoción por línea'):
            self._sync([self._line(self.product, pricing_rule_type='promo',
                                   promo_reward_id=self.amount_reward.id)])

    def test_rejects_promotion_on_ineligible_line(self):
        # Producto de un combo: la promoción va en su paquete.
        package_uuid, item_uuid = str(uuid4()), str(uuid4())
        with self.assertRaisesRegex(UserError, 'no admite promociones'):
            self._sync(
                [self._line(self.other_product, package_uuid),
                 self._line(self.product, item_uuid, discount=15.0, pricing_rule_type='promo',
                            promo_reward_id=self.line_reward.id)],
                {item_uuid: {'combo_parent_id': package_uuid}},
            )
        # Colorante: lo detiene primero la regla propia del colorante.
        lines, mapping = self._tinted(colorant_values={
            'pricing_rule_type': 'promo', 'promo_reward_id': self.line_reward.id,
        })
        with self.assertRaisesRegex(UserError, 'no lleva acuerdo ni promoción'):
            self._sync(lines, mapping)
        # Anticipo: se revisa sobre el pedido, sin las reglas de cobro de anticipos.
        order = self._create_order({
            'pricing_rule_type': 'promo',
            'promo_reward_id': self.line_reward.id,
            'advance_source_ref': 1,
        })
        self.assertTrue(order.lines._is_accounting_advance_line())
        with self.assertRaisesRegex(UserError, 'no admite promociones'):
            order._check_pricing_coherence()

    def test_rejects_promo_type_without_reward(self):
        with self.assertRaisesRegex(UserError, 'indica una promoción que no trae'):
            self._sync([self._line(self.product, discount=10.0, pricing_rule_type='promo')])

    def test_rejects_agreement_on_colorant(self):
        lines, mapping = self._tinted(colorant_values={'pricing_rule_type': 'product', 'discount': 10.0})
        with self.assertRaisesRegex(UserError, 'no lleva acuerdo ni promoción'):
            self._sync(lines, mapping)

    def test_rejects_non_order_reward_on_order(self):
        with self.assertRaisesRegex(UserError, 'no es una promoción de pedido'):
            self._sync([self._line(self.product)], order_promo_reward_id=self.line_reward.id)

    def test_tinted_base_with_discount_accepted(self):
        lines, mapping = self._tinted(
            base_values={'discount': 10.0, 'pricing_rule_type': 'product',
                         'pricing_rule_origin': 'Producto · 10%'},
            colorant_values={'discount': 10.0, 'pricing_rule_type': 'none'},
        )
        order = self._sync(lines, mapping)
        colorant_line = order.lines.filtered(lambda line: line.product_id == self.colorant)
        self.assertEqual(colorant_line.combo_parent_id.product_id, self.base)
        self.assertEqual(colorant_line.discount, 10.0)

    def test_tinted_base_with_base_promotion_share_accepted(self):
        # La promoción de la base del 10 % deja en el entintado solo la parte de la base (8 %).
        reward = self.env['loyalty.reward'].create({
            'program_id': self.program.id,
            'reward_type': 'discount',
            'discount': 10.0,
            'discount_mode': 'percent',
            'discount_applicability': 'specific',
            'discount_product_ids': [Command.set(self.base.ids)],
        })
        lines, mapping = self._tinted(
            base_values={'discount': 8.0, 'pricing_rule_type': 'promo',
                         'pricing_rule_origin': 'Promo base: Promoción PDV precios · 8%',
                         'promo_reward_id': reward.id},
            colorant_values={'discount': 8.0, 'pricing_rule_type': 'none'},
        )
        order = self._sync(lines, mapping)
        base_line = order.lines.filtered(lambda line: line.product_id == self.base)
        self.assertEqual((base_line.discount, base_line.promo_reward_id), (8.0, reward))

    def test_tint_targets_loaded_in_pos(self):
        config = self.session.config_id
        for model in ('loyalty.rule', 'loyalty.reward'):
            fields = self.env[model]._load_pos_data_fields(config)
            for field in ('tint_target', 'tint_base_product_id', 'tint_color_id'):
                self.assertIn(field, fields, model)

    # --- Combos (C4 y C7) -----------------------------------------------

    def test_combo_items_with_package_promotion_accepted(self):
        promo = {'discount': 20.0, 'pricing_rule_type': 'promo', 'pricing_rule_origin': '↳ Promo · 20%'}
        lines, mapping = self._combo(
            package_values={'discount': 20.0, 'pricing_rule_type': 'promo',
                            'pricing_rule_origin': 'Promo · 20%', 'promo_reward_id': self.line_reward.id},
            item_values=[promo] * 3,
        )
        order = self._sync(lines, mapping)
        package = order.lines.filtered(lambda line: line.product_id == self.combo_product)
        items = order.lines - package
        self.assertEqual(package.promo_reward_id, self.line_reward)
        self.assertEqual(items.combo_parent_id, package)
        self.assertEqual(set(items.mapped('pricing_rule_type')), {'promo'})
        self.assertFalse(items.promo_reward_id)

    def test_combo_fixed_price_accepted(self):
        fixed = {'discount': 0.0, 'pricing_rule_type': 'fixed_price', 'pricing_rule_origin': '↳ Precio fijo',
                 'price_origin': 'combo'}
        lines, mapping = self._combo(
            package_values={'pricing_rule_type': 'fixed_price', 'pricing_rule_origin': 'Precio fijo',
                            'price_origin': 'fixed_price'},
            item_values=[dict(fixed, price_unit=price) for price in (142.86, 42.86, 14.28)],
        )
        order = self._sync(lines, mapping)
        items = order.lines.filtered('combo_item_id')
        self.assertEqual(items.mapped('price_unit'), [142.86, 42.86, 14.28])
        self.assertEqual(set(items.mapped('price_origin')), {'combo'})

    def test_rejects_combo_item_with_own_discount(self):
        agreement = {'discount': 15.0, 'pricing_rule_type': 'product', 'pricing_rule_origin': '↳ Producto · 15%'}
        lines, mapping = self._combo(
            package_values={'discount': 15.0, 'pricing_rule_type': 'product',
                            'pricing_rule_origin': 'Producto · 15%'},
            item_values=[dict(agreement, discount=10.0), agreement, agreement],
        )
        with self.assertRaisesRegex(UserError, 'no lleva el descuento de su paquete'):
            self._sync(lines, mapping)

    def test_rejects_combo_item_with_own_rule_type(self):
        lines, mapping = self._combo(item_values=[
            {'pricing_rule_type': 'product', 'pricing_rule_origin': 'Producto · 0%'}, {}, {},
        ])
        with self.assertRaisesRegex(UserError, 'del combo «Paquete combo precios»'):
            self._sync(lines, mapping)

    # --- Carga a la caja ------------------------------------------------

    def test_discount_rules_loaded_only_for_loaded_partners(self):
        Rule = self.env['res.partner.discount.rule']
        partners = self.partner | self._create_customer('Cliente PDV precios 2')
        unloaded = self._create_customer('Cliente PDV precios sin cargar')
        rules = Rule.create([
            {'partner_id': partner.id, 'applied_on': '0_product', 'product_id': self.product.id,
             'rule_type': 'discount', 'discount': 10.0}
            for partner in partners | unloaded
        ])
        data = {'res.partner': [{'id': partner.id} for partner in partners]}
        loaded = Rule.search(Rule._load_pos_data_domain(data, self.config))
        self.assertEqual(loaded & rules, rules.filtered(lambda rule: rule.partner_id in partners))

        # Un cliente que la caja busca después llega con sus reglas.
        response = self.env['res.partner'].get_new_partner(self.config.id, [('id', '=', unloaded.id)], 0)
        rule_ids = {rule['id'] for rule in response['res.partner.discount.rule']}
        self.assertEqual(rule_ids, set(rules.filtered(lambda rule: rule.partner_id == unloaded).ids))

    # --- Recompensas y cotización ---------------------------------------

    def test_reward_used_in_pos_is_archived(self):
        order = self._create_order({
            'discount': 15.0, 'pricing_rule_type': 'promo', 'promo_reward_id': self.line_reward.id,
        })
        self.line_reward.unlink()
        self.assertTrue(self.line_reward.exists())
        self.assertFalse(self.line_reward.active)
        self.assertEqual(order.lines.promo_reward_id, self.line_reward)

    def test_quotation_from_ticket_keeps_promotion(self):
        ticket = self._create_order(
            {'discount': 20.0, 'price_subtotal': 80.0, 'price_subtotal_incl': 80.0,
             'pricing_rule_type': 'promo', 'promo_reward_id': self.order_reward.id,
             'tax_ids': [Command.clear()]},
            pricelist_id=self.pricelist.id, amount_total=80.0, state='draft',
        )
        result = ticket.action_create_sale_quotation()
        quotation = self.env['sale.order'].browse(result['id'])
        self.assertEqual(quotation.order_line.promo_reward_id, self.order_reward)
        self.assertEqual(quotation.order_line.pricing_rule_type, 'promo')
        self.assertEqual(quotation.order_line.price_origin, ticket.lines.price_origin)

    def test_original_price_from_register_is_kept(self):
        order = self._sync([self._line(self.product, original_price_unit=90.0)])
        self.assertEqual(order.lines.original_price_unit, 90.0)

    def test_ticket_with_unrounded_price_matches_sale_order(self):
        """Un precio de tarifa con más decimales que la moneda da el mismo importe en la caja y en Ventas."""
        self.product.list_price = 12.25
        self.product.taxes_id = self.env['account.tax'].create({
            'name': 'IVA 16 precios', 'amount': 16.0, 'type_tax_use': 'sale'})
        self.pricelist.item_ids = [Command.create({
            'applied_on': '3_global', 'compute_price': 'percentage', 'percent_price': 3.33})]
        for qty in (1, 10, 100):
            with self.subTest(qty=qty):
                sale = self.env['sale.order'].create({
                    'partner_id': self.partner.id,
                    'pricelist_id': self.pricelist.id,
                    'order_line': [Command.create({'product_id': self.product.id, 'product_uom_qty': qty})],
                })
                sale_line = sale.order_line
                # El precio que calcula la caja, sin redondear.
                price = 12.25 - 12.25 * 0.0333
                self.assertAlmostEqual(sale_line.price_unit, price, places=6)
                order = self._create_order({
                    'product_id': self.product.id, 'qty': qty, 'price_unit': price, 'discount': 0.0,
                    'tax_ids': [Command.set(sale_line.tax_ids.ids)],
                })
                order._compute_prices()
                self.assertAlmostEqual(order.lines.price_unit, sale_line.price_unit, places=6)
                self.assertAlmostEqual(order.amount_tax, sale.amount_tax, places=2)
                self.assertAlmostEqual(order.amount_total, sale.amount_total, places=2)

    def test_missing_original_price_is_computed(self):
        self.base.list_price = 300.0
        self.colorant.list_price = 5.0
        order = self._sync([self._line(self.product, price_unit=70.0, price_extra=15.0)])
        self.assertEqual(order.lines.original_price_unit, 115.0)
        # Con todos sus decimales, como el precio que cobra la caja.
        self.product.list_price = 0.125
        order = self._sync([self._line(self.product, price_unit=0.125)])
        self.assertEqual(order.lines.original_price_unit, 0.125)

        lines, mapping = self._tinted(base_values={'qty': 2})
        order = self._sync(lines, mapping)
        base = order.lines.filtered(lambda line: line.product_id == self.base)
        # 24 puntos para 2 envases: 12 × 5 por envase.
        self.assertEqual(base.original_price_unit, 360.0)
        self.assertEqual((order.lines - base).original_price_unit, 0.0)

        lines, mapping = self._combo()
        order = self._sync(lines, mapping)
        package = order.lines.filtered(lambda line: line.product_id == self.combo_product)
        self.assertEqual(package.original_price_unit, 0.0)
        self.assertEqual(set((order.lines - package).mapped('original_price_unit')), {100.0})
