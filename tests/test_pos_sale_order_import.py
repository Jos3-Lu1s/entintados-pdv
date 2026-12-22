from uuid import uuid4

from odoo import Command
from odoo.exceptions import UserError
from odoo.tests.common import TransactionCase, tagged

from odoo.addons.entintados_pdv.models.sale_tint import _TINT_OPERATION


@tagged('post_install', '-at_install')
class TestPosSaleOrderImport(TransactionCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.env['loyalty.program'].search([]).active = False
        cls.pricelist = cls.env['product.pricelist'].create({
            'name': 'Tarifa traer cotización QA', 'currency_id': cls.env.company.currency_id.id,
        })
        # Diario propio: sin diario, Odoo trata el método de pago como cuenta de cliente.
        cash_journal = cls.env['account.journal'].create({
            'name': 'Efectivo traer cotización QA', 'code': 'TCQA', 'type': 'cash',
        })
        cls.cash = cls.env['pos.payment.method'].create({
            'name': 'Efectivo traer cotización QA', 'journal_id': cash_journal.id,
        })
        cls.config = cls.env['pos.config'].create({
            'name': 'Traer cotización QA', 'pricelist_id': cls.pricelist.id,
            'payment_method_ids': [Command.set(cls.cash.ids)],
        })
        cls.session = cls.env['pos.session'].create({'config_id': cls.config.id, 'state': 'opened'})
        cls.partner = cls.env['res.partner'].create({
            'name': 'Cliente traer cotización QA', 'phone': '5551234567', 'is_customer': True,
        })
        cls.partner.property_product_pricelist = cls.pricelist
        cls.product = cls._product('Brocha traer cotización QA', 100.0)
        cls.gift = cls._product('Regalo traer cotización QA', 50.0)

    @classmethod
    def _product(cls, name, price, **values):
        return cls.env['product.product'].create({
            'name': name, 'list_price': price, 'invoice_policy': 'order', 'available_in_pos': True,
            'taxes_id': [Command.clear()], **values,
        })

    def _quote(self, *products):
        return self.env['sale.order'].create({
            'partner_id': self.partner.id, 'pricelist_id': self.pricelist.id,
            'order_line': [Command.create({'product_id': product.id, 'product_uom_qty': 2})
                           for product in products],
        })

    def test_regular_quotation_loads(self):
        quote = self._quote(self.product)
        result = quote.load_sale_order_from_pos(self.config.id)
        self.assertEqual([order['id'] for order in result['sale.order']], quote.ids)

    def _combo_quote(self):
        """Cotización con un paquete de combo y su producto, ligados como los deja Ventas."""
        combo = self.env['product.combo'].create({
            'name': 'Combo traer cotización QA',
            'combo_item_ids': [Command.create({'product_id': self.product.id})],
        })
        package = self._product('Paquete traer cotización QA', 300.0, type='combo',
                                combo_ids=[Command.set(combo.ids)])
        quote = self._quote(self.product)
        package_line = self.env['sale.order.line'].create({
            'order_id': quote.id, 'product_id': package.id, 'product_uom_qty': 1,
        })
        item_line = self.env['sale.order.line'].create({
            'order_id': quote.id, 'product_id': self.product.id, 'product_uom_qty': 1,
            'combo_item_id': combo.combo_item_ids.id, 'linked_line_id': package_line.id,
        })
        return quote, package_line, item_line

    def test_quotation_with_combo_loads(self):
        quote, package_line, item_line = self._combo_quote()
        result = quote.load_sale_order_from_pos(self.config.id)
        loaded = {line['id']: line for line in result['sale.order.line']}
        self.assertLessEqual({package_line.id, item_line.id}, set(loaded))
        self.assertEqual(loaded[item_line.id]['linked_line_id'], package_line.id)
        self.assertEqual(loaded[item_line.id]['combo_item_id'], item_line.combo_item_id.id)
        self.assertIn('product_no_variant_attribute_value_ids', loaded[item_line.id])

    def test_combo_with_changed_configuration_is_rejected(self):
        quote, package_line, _item_line = self._combo_quote()
        other = self.env['product.combo'].create({
            'name': 'Otro combo traer cotización QA',
            'combo_item_ids': [Command.create({'product_id': self.gift.id})],
        })
        package_line.product_id.combo_ids = other
        with self.assertRaisesRegex(UserError, 'cambió su configuración'):
            quote.load_sale_order_from_pos(self.config.id)

    def test_combo_with_archived_product_is_rejected(self):
        quote, _package_line, item_line = self._combo_quote()
        item_line.product_id.active = False
        with self.assertRaisesRegex(UserError, 'tiene productos archivados'):
            quote.load_sale_order_from_pos(self.config.id)

    def test_combo_with_delivered_quantity_is_rejected(self):
        quote, _package_line, item_line = self._combo_quote()
        item_line.qty_delivered = 1
        with self.assertRaisesRegex(UserError, 'ya tiene entregas o facturas'):
            quote.load_sale_order_from_pos(self.config.id)

    def test_quotation_with_gift_is_rejected(self):
        program = self.env['loyalty.program'].create({
            'name': 'Regalo traer cotización QA', 'program_type': 'promotion', 'trigger': 'auto',
            'applies_on': 'current',
            'rule_ids': [Command.clear(), Command.create({
                'product_ids': [Command.set(self.product.ids)], 'minimum_qty': 2,
                'reward_point_mode': 'order', 'reward_point_amount': 1,
            })],
            'reward_ids': [Command.clear(), Command.create({
                'reward_type': 'product', 'reward_product_id': self.gift.id,
                'reward_product_qty': 1, 'required_points': 1,
            })],
        })
        quote = self._quote(self.product)
        quote._update_programs_and_rewards()
        coupon = quote.coupon_point_ids.coupon_id.filtered(lambda card: card.program_id == program)
        self.assertNotIn('error', quote._apply_program_reward(program.reward_ids, coupon))
        self.assertTrue(quote.order_line.filtered('reward_id'))
        with self.assertRaisesRegex(UserError, 'trae regalos de promoción'):
            quote.load_sale_order_from_pos(self.config.id)

    def _tinted_quote(self, colorant):
        quote = self._quote()
        snapshot = {'name': 'Azul QA', 'base_id': self.product.id, 'base_only': True, 'unit_price': 150.0,
                    'currency_id': quote.currency_id.id, 'color_code': 'QA-AZUL',
                    'doses': [{'product_id': colorant.id, 'points': 4, 'name': colorant.display_name,
                               'unit_price': 2.0}]}
        self.env['sale.order.line'].with_context(_tint_operation=_TINT_OPERATION).create({
            'order_id': quote.id, 'product_id': self.product.id, 'product_uom_qty': 1, 'price_unit': 150.0,
            'technical_price_unit': 150.0, 'tint_snapshot': snapshot, 'tint_container_qty': 1,
            'price_origin': 'tint',
        })
        return quote

    def test_tint_colorants_are_loaded_with_the_quotation(self):
        colorant = self._product('Colorante traer cotización QA', 2.0, available_in_pos=False)
        result = self._tinted_quote(colorant).load_sale_order_from_pos(self.config.id)
        product_ids = [product['id'] for product in result['product.product']]
        self.assertIn(colorant.id, product_ids)
        self.assertIn(self.product.id, product_ids)
        self.assertEqual(len(product_ids), len(set(product_ids)))

    def test_archived_tint_colorant_rejects_the_quotation(self):
        colorant = self._product('Colorante archivado traer cotización QA', 2.0)
        quote = self._tinted_quote(colorant)
        colorant.active = False
        with self.assertRaisesRegex(UserError, 'usa el colorante archivado Colorante archivado traer cotización QA'):
            quote.load_sale_order_from_pos(self.config.id)

    # --- Ventas queda con lo cobrado -------------------------------------

    def _pos_line(self, sale_line, price, discount=0.0, qty=None, **values):
        qty = sale_line.product_uom_qty if qty is None else qty
        subtotal = price * qty * (1 - discount / 100)
        return (0, 0, {
            'uuid': str(uuid4()), 'product_id': sale_line.product_id.id, 'qty': qty,
            'price_unit': price, 'discount': discount, 'price_subtotal': subtotal,
            'price_subtotal_incl': subtotal, 'tax_ids': [],
            'sale_order_origin_id': sale_line.order_id.id, 'sale_order_line_id': sale_line.id,
            **values,
        })

    def _charge(self, lines, state='paid', mapping=None, save_quotation=True):
        total = sum(line[2]['price_subtotal_incl'] for line in lines)
        paid = state == 'paid'
        order = {
            'uuid': str(uuid4()), 'session_id': self.session.id, 'partner_id': self.partner.id,
            'pricelist_id': self.pricelist.id, 'state': state, 'lines': lines,
            'amount_tax': 0.0, 'amount_total': total, 'amount_return': 0.0,
            'amount_paid': total if paid else 0.0,
            'payment_ids': [(0, 0, {'payment_method_id': self.cash.id, 'amount': total})] if paid else [],
        }
        if mapping:
            order['relations_uuid_mapping'] = {'pos.order.line': mapping}
        orders = self.env['pos.order']
        if state == 'draft' and save_quotation:
            orders = orders.with_context(pos_save_quotation_uuid=order['uuid'])
        result = orders.sync_from_ui([order])
        return self.env['pos.order'].browse(result['pos.order'][0]['id'])

    def test_draft_quotation_takes_charged_prices_before_confirmation(self):
        quote = self._quote(self.product)
        sale_line = quote.order_line
        self.assertEqual(sale_line.price_unit, 100.0)
        ticket = self._charge([self._pos_line(
            sale_line, 80.0, 5.0, price_origin='pricelist', price_origin_label='Tarifa QA',
            pricing_rule_type='manual', pricing_rule_origin='Manual 5%',
        )])
        self.assertEqual(ticket.state, 'paid')
        self.assertEqual(quote.state, 'sale')
        self.assertEqual(sale_line.price_unit, 80.0)
        self.assertEqual(sale_line.discount, 5.0)
        self.assertEqual(sale_line.price_origin, 'pricelist')
        self.assertEqual(sale_line.pricing_rule_type, 'manual')
        self.assertAlmostEqual(quote.amount_total, ticket.amount_total)
        self.assertEqual(quote.amount_unpaid, 0.0)
        self.assertTrue(quote.message_ids.filtered(
            lambda message: 'Precios actualizados con lo cobrado en el ticket' in message.body))

    def test_confirmed_quotation_without_invoice_takes_charged_prices(self):
        quote = self._quote(self._product('Servicio traer cotización QA', 100.0, type='service'))
        quote.action_confirm()
        self.assertEqual(quote.state, 'sale')
        ticket = self._charge([self._pos_line(quote.order_line, 90.0)])
        self.assertEqual(quote.order_line.price_unit, 90.0)
        self.assertAlmostEqual(quote.amount_total, ticket.amount_total)
        self.assertEqual(quote.amount_unpaid, 0.0)

    def _delivered_quote(self):
        """Pedido confirmado y entregado desde Ventas, con 10 piezas en existencia antes de entregar."""
        product = self._product('Almacenable traer cotización QA', 100.0, is_storable=True)
        location = self.config.picking_type_id.default_location_src_id
        self.env['stock.quant']._update_available_quantity(product, location, 10)
        quote = self._quote(product)
        quote.action_confirm()
        self.assertEqual(quote.order_line.move_ids.mapped('state'), ['done'])
        self.assertEqual(self._available(product, location), 8)
        return quote, product, location

    def test_charging_an_order_delivered_from_sales_is_rejected(self):
        quote, product, location = self._delivered_quote()
        # `assertRaises` revierte lo escrito, como la petición rechazada.
        with self.assertRaises(UserError) as error:
            self._charge([self._pos_line(quote.order_line, 90.0)])
        self.assertIn('se confirmó en Ventas mientras estaba abierto', str(error.exception))
        self.assertEqual(self._available(product, location), 8)
        self.assertEqual(quote.order_line.qty_delivered, 2)
        self.assertEqual(quote.order_line.price_unit, 100.0)
        self.assertFalse(quote.order_line.pos_order_line_ids)

    def test_returned_delivery_can_be_charged_and_keeps_its_quantity(self):
        quote, product, location = self._delivered_quote()
        sale_line = quote.order_line
        wizard = self.env['stock.return.picking'].create({'picking_id': quote.picking_ids.id})
        wizard.product_return_moves.quantity = 2
        returned = wizard._create_return()
        returned.move_ids.write({'quantity': 2, 'picked': True})
        returned.with_context(skip_stock_return_credit=True)._action_done()
        self.assertEqual(self._available(product, location), 10)
        self._charge([self._pos_line(sale_line, 90.0)])
        self.assertEqual(self._available(product, location), 8)
        self.assertEqual((sale_line.price_unit, sale_line.product_uom_qty), (90.0, 2.0))

    def test_tinted_quotation_line_takes_charged_price_and_snapshot(self):
        quote = self._quote()
        snapshot = {'name': 'Rojo QA', 'base_id': self.product.id, 'base_only': True, 'unit_price': 200.0,
                    'currency_id': quote.currency_id.id, 'color_code': 'QA-ROJO', 'doses': []}
        sale_line = self.env['sale.order.line'].with_context(_tint_operation=_TINT_OPERATION).create({
            'order_id': quote.id, 'product_id': self.product.id, 'product_uom_qty': 1, 'price_unit': 200.0,
            'technical_price_unit': 200.0, 'tint_snapshot': snapshot, 'tint_container_qty': 1,
            'price_origin': 'tint',
        })
        ticket = self._charge([self._pos_line(sale_line, 224.0, price_origin='tint')])
        self.assertEqual(sale_line.price_unit, 224.0)
        self.assertEqual(sale_line.tint_snapshot['unit_price'], 224.0)
        self.assertEqual(sale_line.tint_snapshot['color_code'], 'QA-ROJO')
        self.assertAlmostEqual(quote.amount_total, ticket.amount_total)
        self.assertEqual(quote.amount_unpaid, 0.0)

    def test_line_promotion_is_written_to_the_quotation(self):
        program = self.env['loyalty.program'].create({
            'name': 'Promoción línea traer cotización QA', 'program_type': 'promotion',
            'trigger': 'auto', 'applies_on': 'current',
            'rule_ids': [Command.clear(), Command.create({
                'reward_point_mode': 'order', 'reward_point_amount': 1,
            })],
            'reward_ids': [Command.clear(), Command.create({
                'reward_type': 'discount', 'discount': 15.0, 'discount_mode': 'percent',
                'discount_applicability': 'specific',
                'discount_product_ids': [Command.set(self.product.ids)],
            })],
        })
        reward = program.reward_ids
        quote = self._quote(self.product)
        ticket = self._charge([self._pos_line(
            quote.order_line, 100.0, 15.0, pricing_rule_type='promo', promo_reward_id=reward.id,
            pricing_rule_origin='Promoción línea traer cotización QA 15%',
        )])
        self.assertEqual(quote.order_line.promo_reward_id, reward)
        self.assertEqual(quote.order_line.pricing_rule_type, 'promo')
        self.assertEqual(quote.order_line.discount, 15.0)
        self.assertAlmostEqual(quote.amount_total, ticket.amount_total)
        self.assertEqual(quote.amount_unpaid, 0.0)

    def test_draft_ticket_updates_quotation_without_recording_payment(self):
        quote = self._quote(self.product)
        self._charge([self._pos_line(quote.order_line, 80.0, qty=3)], state='draft')
        self.assertEqual(quote.state, 'draft')
        self.assertEqual(quote.order_line.price_unit, 80.0)
        self.assertEqual(quote.order_line.product_uom_qty, 3.0)
        self.assertAlmostEqual(quote.amount_unpaid, quote.amount_total)

    def test_background_sync_keeps_sales_quote_unchanged_before_discard(self):
        quote = self._quote(self.product)
        original_values = (quote.order_line.price_unit, quote.order_line.product_uom_qty)
        ticket = self._charge(
            [self._pos_line(quote.order_line, 80.0, qty=3)], state='draft', save_quotation=False,
        )
        self.assertEqual(ticket.lines.qty, 3)
        self.assertEqual((quote.order_line.price_unit, quote.order_line.product_uom_qty), original_values)
        ticket.action_pos_order_cancel()
        self.assertEqual((quote.order_line.price_unit, quote.order_line.product_uom_qty), original_values)

    def test_draft_ticket_adds_and_removes_quotation_products(self):
        quote = self._quote(self.product)
        original = quote.order_line
        extra = self._pos_line(original, 50.0, qty=1, product_id=self.gift.id,
                               sale_order_line_id=False, sale_order_origin_id=False)
        ticket = self._charge([self._pos_line(original, 100.0), extra], state='draft')
        self.assertEqual(quote.order_line.product_id, self.product | self.gift)
        self.assertEqual(ticket.lines.filtered(lambda line: line.product_id == self.gift).sale_order_line_id.product_id,
                         self.gift)
        self.env['pos.order'].with_context(pos_save_quotation_uuid=ticket.uuid).sync_from_ui([{
            'uuid': ticket.uuid, 'access_token': ticket.access_token, 'session_id': ticket.session_id.id,
            'state': 'draft', 'lines': [Command.delete(ticket.lines.filtered(
                lambda line: line.sale_order_line_id == original).id)],
            'amount_paid': 0, 'amount_tax': 0, 'amount_total': 50, 'amount_return': 0,
        }])
        self.assertFalse(original.exists())
        self.assertEqual(quote.order_line.product_id, self.gift)
        self.assertAlmostEqual(quote.amount_unpaid, 50)

    def test_repeated_product_updates_existing_line_even_after_a_cancelled_ticket(self):
        quote = self._quote(self.product)
        original = quote.order_line
        cancelled = self._charge([self._pos_line(original, 100.0)], state='draft')
        cancelled.action_pos_order_cancel()
        extra = self._pos_line(original, 100.0, qty=1, sale_order_line_id=False, sale_order_origin_id=False)
        ticket = self._charge([self._pos_line(original, 100.0), extra], state='draft')
        self.assertEqual(ticket.state, 'draft')
        self.assertEqual(quote.order_line, original)
        self.assertEqual(original.product_uom_qty, 3.0)
        self.assertEqual(ticket.lines.sale_order_line_id, original)
        self.assertAlmostEqual(quote.amount_unpaid, 300)

    def test_split_lines_with_different_prices_leave_the_sale_line(self):
        quote = self._quote(self.product)
        sale_line = quote.order_line
        self._charge([self._pos_line(sale_line, 80.0, qty=1), self._pos_line(sale_line, 90.0, qty=1)])
        self.assertEqual(sale_line.price_unit, 100.0)
        self.assertTrue(quote.message_ids.filtered(lambda message: 'No se actualizaron' in message.body))

    def test_combo_quotation_takes_charged_prices(self):
        quote, package_line, item_line = self._combo_quote()
        regular_line = quote.order_line - package_line - item_line
        agreement = {'discount': 5.0, 'pricing_rule_type': 'manual'}
        package = self._pos_line(package_line, 0.0, pricing_rule_origin='Manual 5%', price_origin='list', **agreement)
        item = self._pos_line(item_line, 280.0, pricing_rule_origin='↳ Manual 5%', price_origin='combo',
                              combo_item_id=item_line.combo_item_id.id, **agreement)
        ticket = self._charge(
            [package, item, self._pos_line(regular_line, 100.0)],
            mapping={item[2]['uuid']: {'combo_parent_id': package[2]['uuid']}},
        )
        self.assertEqual(ticket.lines.filtered('combo_item_id').combo_parent_id.sale_order_line_id, package_line)
        self.assertEqual(package_line.price_unit, 0.0)
        self.assertEqual((item_line.price_unit, item_line.discount, item_line.pricing_rule_type),
                         (280.0, 5.0, 'manual'))
        self.assertEqual(item_line.price_origin, 'combo')
        self.assertAlmostEqual(quote.amount_total, ticket.amount_total)
        self.assertEqual(quote.amount_unpaid, 0.0)
        self.assertTrue(quote.message_ids.filtered(
            lambda message: 'Precios actualizados con lo cobrado en el ticket' in message.body))

    # --- Hijas de colorante de un entintado traído -------------------------

    def _tinted_ticket(self):
        """Ticket cobrado con una base traída de Ventas y sus 2 hijas de colorante a $0."""
        point = self.env.ref('entintados_pdv.uom_tint_point')
        base = self._product('Base traer cotización QA', 150.0, tint_role='base', is_storable=True,
                             tint_base_type_id=self.env['tint.base.type'].search([('code', '=', 'W')], limit=1).id,
                             tint_size_id=self.env['tint.size'].search([], limit=1).id)
        colorants = [self._product(name, 2.0, tint_role='colorant', is_storable=True, uom_id=point.id)
                     for name in ('Colorante A traer cotización QA', 'Colorante B traer cotización QA')]
        location = self.config.picking_type_id.default_location_src_id
        quant = self.env['stock.quant']
        quant._update_available_quantity(base, location, 2)
        for colorant in colorants:
            quant._update_available_quantity(colorant, location, 20)
        quote = self._quote()
        snapshot = {'name': 'Verde QA', 'base_id': base.id, 'base_only': True, 'unit_price': 164.0,
                    'currency_id': quote.currency_id.id, 'color_code': 'QA-VERDE',
                    'doses': [{'product_id': colorants[0].id, 'points': 4, 'name': colorants[0].name},
                              {'product_id': colorants[1].id, 'points': 3, 'name': colorants[1].name}]}
        sale_line = self.env['sale.order.line'].with_context(_tint_operation=_TINT_OPERATION).create({
            'order_id': quote.id, 'product_id': base.id, 'product_uom_qty': 2, 'price_unit': 164.0,
            'technical_price_unit': 164.0, 'tint_snapshot': snapshot, 'tint_container_qty': 2,
            'price_origin': 'tint',
        })
        # Only the ticket's own stock is under test, not the quotation confirmation.
        ticket = self.env['pos.order'].create({
            'session_id': self.session.id, 'partner_id': self.partner.id, 'pricelist_id': self.pricelist.id,
            'amount_total': 328.0, 'amount_tax': 0, 'amount_paid': 328.0, 'amount_return': 0,
            'lines': [Command.create({
                'product_id': base.id, 'qty': 2, 'price_unit': 164.0, 'price_subtotal': 328.0,
                'price_subtotal_incl': 328.0, 'tint_color_code': 'QA-VERDE', 'tax_ids': [Command.clear()],
                'sale_order_line_id': sale_line.id, 'sale_order_origin_id': quote.id,
            })],
        })
        for colorant, points in zip(colorants, (4, 3)):
            self.env['pos.order.line'].create({
                'order_id': ticket.id, 'product_id': colorant.id, 'qty': points * 2, 'price_unit': 0,
                'price_subtotal': 0, 'price_subtotal_incl': 0, 'combo_parent_id': ticket.lines[0].id,
                'tax_ids': [Command.clear()],
            })
        ticket.state = 'paid'
        return ticket, base, colorants, location

    def _available(self, product, location):
        return self.env['stock.quant']._get_available_quantity(product, location)

    def test_imported_tint_colorant_children_do_not_move_stock(self):
        ticket, base, colorants, location = self._tinted_ticket()
        base_line = ticket.lines.filtered(lambda line: not line.combo_parent_id)
        self.assertFalse(base_line._is_imported_tint_colorant())
        self.assertTrue(all(child._is_imported_tint_colorant() for child in base_line.combo_line_ids))
        ticket._create_order_picking()
        picking = ticket.picking_ids
        consumption = picking._tint_consumption_moves()
        self.assertEqual((picking.move_ids - consumption).product_id, base)
        self.assertEqual({move.product_id: move.quantity for move in consumption},
                         {colorants[0]: 8, colorants[1]: 6})
        self.assertEqual(self.env['stock.move'].search([('product_id', 'in', [c.id for c in colorants])]),
                         consumption)
        self.assertEqual(self._available(colorants[0], location), 12)
        self.assertEqual(self._available(colorants[1], location), 14)

    def test_refund_of_imported_tint_restores_colorants_from_its_recipe(self):
        ticket, base, colorants, location = self._tinted_ticket()
        ticket._create_order_picking()
        base_line = ticket.lines.filtered(lambda line: not line.combo_parent_id)
        refund = self.env['pos.order'].create({
            'session_id': self.session.id, 'partner_id': self.partner.id, 'pricelist_id': self.pricelist.id,
            'amount_total': -328.0, 'amount_tax': 0, 'amount_paid': 0, 'amount_return': 0,
            'lines': [Command.create({
                'product_id': base.id, 'qty': -2, 'price_unit': 164.0, 'price_subtotal': -328.0,
                'price_subtotal_incl': -328.0, 'refunded_orderline_id': base_line.id, 'tax_ids': [Command.clear()],
            })],
        })
        for child in base_line.combo_line_ids:
            self.env['pos.order.line'].create({
                'order_id': refund.id, 'product_id': child.product_id.id, 'qty': -child.qty, 'price_unit': 0,
                'price_subtotal': 0, 'price_subtotal_incl': 0, 'combo_parent_id': refund.lines[0].id,
                'refunded_orderline_id': child.id, 'tax_ids': [Command.clear()],
            })
        refund_children = refund.lines.filtered('combo_parent_id')
        self.assertEqual(len(refund_children), 2)
        self.assertTrue(all(child._is_imported_tint_colorant() for child in refund_children))
        refund.state = 'paid'
        refund._create_order_picking()
        picking = refund.picking_ids
        restored = picking._tint_consumption_moves()
        self.assertEqual((picking.move_ids - restored).product_id, base)
        self.assertEqual({move.product_id: move.quantity for move in restored},
                         {colorants[0]: 8, colorants[1]: 6})
        self.assertEqual(self._available(colorants[0], location), 20)
        self.assertEqual(self._available(colorants[1], location), 20)

    # --- Precio original --------------------------------------------------

    def test_quotation_takes_original_price_of_the_ticket(self):
        quote = self._quote(self.product)
        self.product.list_price = 140.0
        self._charge([self._pos_line(quote.order_line, 80.0, qty=3, original_price_unit=120.0)], state='draft')
        self.assertEqual(quote.order_line.product_uom_qty, 3.0)
        self.assertEqual(quote.order_line.original_price_unit, 120.0)

    def test_original_price_is_converted_to_the_sale_unit(self):
        dozen = self.env.ref('uom.product_uom_dozen')
        self.product.uom_ids = [Command.link(dozen.id)]
        quote = self._quote(self.product)
        quote.order_line.product_uom_id = dozen
        self._charge([self._pos_line(quote.order_line, 80.0, qty=24, original_price_unit=110.0)], state='draft')
        self.assertEqual(quote.order_line.product_uom_qty, 2.0)
        self.assertAlmostEqual(quote.order_line.price_unit, 960.0)
        self.assertAlmostEqual(quote.order_line.original_price_unit, 1320.0)

    def test_original_price_conversion_is_not_rounded(self):
        dozen = self.env.ref('uom.product_uom_dozen')
        unit = self.env.ref('uom.product_uom_unit')
        product = self.env['product.product'].create({
            'name': 'Por docena', 'list_price': 100.0, 'uom_id': dozen.id, 'uom_ids': [Command.link(unit.id)],
            'available_in_pos': True})
        quote = self._quote(product)
        quote.order_line.product_uom_id = unit
        self._charge([self._pos_line(quote.order_line, 90.0, qty=1, original_price_unit=100.0)], state='draft')
        self.assertAlmostEqual(quote.order_line.original_price_unit, 100.0 / 12, 6)

    def test_only_original_price_changes_without_notice(self):
        quote = self._quote(self.product)
        line = quote.order_line
        charge = self._pos_line(line, 100.0, original_price_unit=130.0, price_origin=line.price_origin,
                                price_origin_label=line.price_origin_label,
                                pricing_rule_type=line.pricing_rule_type,
                                pricing_rule_origin=line.pricing_rule_origin)
        self._charge([charge], state='draft')
        self.assertEqual(line.original_price_unit, 130.0)
        self.assertFalse(quote.message_ids.filtered(lambda message: 'Cotización actualizada' in message.body))

    def test_conflicting_prices_leave_the_original_of_the_sale_price(self):
        quote = self._quote(self.product)
        line = quote.order_line
        self.product.list_price = 140.0
        self._charge([self._pos_line(line, 80.0, qty=1, original_price_unit=140.0),
                      self._pos_line(line, 90.0, qty=2, original_price_unit=140.0)], state='draft')
        self.assertEqual(line.product_uom_qty, 3.0)
        # La línea no toma ninguno de los dos precios del ticket: Ventas la valúa por su cantidad.
        self.assertEqual((line.price_unit, line.original_price_unit), (140.0, 140.0))

    def test_line_added_in_the_ticket_carries_its_original_price(self):
        quote = self._quote(self.product)
        added = self._pos_line(quote.order_line, 45.0, qty=1, original_price_unit=60.0)
        added[2].update(product_id=self.gift.id, sale_order_line_id=False)
        self._charge([self._pos_line(quote.order_line, 100.0, original_price_unit=100.0), added], state='draft')
        new_line = quote.order_line.filtered(lambda line: line.product_id == self.gift)
        self.assertEqual((new_line.price_unit, new_line.original_price_unit), (45.0, 60.0))

    def test_refund_takes_original_price_of_the_refunded_line(self):
        quote = self._quote(self.product)
        ticket = self._charge([self._pos_line(quote.order_line, 80.0, original_price_unit=120.0)], state='draft')
        self.product.list_price = 140.0
        self.assertEqual(ticket._refund().lines.original_price_unit, 120.0)

    def test_replacement_ticket_takes_original_price_of_its_source(self):
        quote = self._quote(self.product)
        ticket = self._charge([self._pos_line(quote.order_line, 80.0, original_price_unit=120.0)], state='draft')
        self.product.list_price = 140.0
        Order = self.env['pos.order']
        for rows in (Order._reinvoice_pos_lines(ticket), Order._reinvoice_sale_lines(quote)):
            self.assertEqual([vals['original_price_unit'] for _key, _parent, vals in rows], [120.0])

    def test_quotation_sends_its_original_price_to_the_register(self):
        quote = self._quote(self.product)
        result = quote.load_sale_order_from_pos(self.config.id)
        self.assertEqual(result['sale.order.line'][0]['original_price_unit'], 100.0)
