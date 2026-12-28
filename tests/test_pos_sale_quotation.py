import json
from urllib.parse import parse_qs, urlsplit


from odoo import Command
from odoo.exceptions import AccessError, UserError
from odoo.tests.common import TransactionCase, new_test_user, tagged


@tagged('post_install', '-at_install')
class TestPosSaleQuotation(TransactionCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.partner = cls.env['res.partner'].create({'name': 'Cliente cotización caja', 'phone': '5551234567', 'is_customer': True})
        cls.pricelist = cls.env['product.pricelist'].create({'name': 'Cotización caja QA', 'currency_id': cls.env.company.currency_id.id})
        cls.config = cls.env['pos.config'].create({'name': 'Cotizaciones POS QA', 'pricelist_id': cls.pricelist.id})
        cls.session = cls.env['pos.session'].create({'config_id': cls.config.id, 'state': 'opened'})
        cls.product = cls.env['product.product'].create({'name': 'Brocha cotización QA', 'list_price': 100,
            'available_in_pos': True, 'is_storable': True, 'taxes_id': [Command.clear()]})
        cls.point = cls.env.ref('entintados_pdv.uom_tint_point')
        cls.base = cls.env['product.product'].create({'name': 'Base cotización caja QA', 'tint_role': 'base',
            'tint_base_type_id': cls.env['tint.base.type'].search([('code', '=', 'W')], limit=1).id,
            'tint_size_id': cls.env['tint.size'].search([], limit=1).id, 'available_in_pos': True,
            'is_storable': True, 'taxes_id': [Command.clear()]})
        cls.colorant = cls.env['product.product'].create({'name': 'Colorante caja QA', 'tint_role': 'colorant',
            'uom_id': cls.point.id, 'is_storable': True, 'taxes_id': [Command.clear()]})

        gallery = cls.env['tint.gallery'].create({'name': 'Carta cotización caja QA', 'code_prefix': 'QCC'})
        cls.color = cls.env['tint.color'].create({
            'name': 'Rojo catálogo QA', 'gallery_id': gallery.id, 'code': 'QA-ROJO'})

    def _ticket(self, tinted=False, discount=0, taxes=None):
        product = self.base if tinted else self.product
        price = 224 if tinted else 100
        taxes = taxes or self.env['account.tax']
        totals = taxes.compute_all(price * (1 - discount / 100), self.env.company.currency_id, 2, product=product)
        order = self.env['pos.order'].create({'session_id': self.session.id, 'partner_id': self.partner.id,
            'pricelist_id': self.pricelist.id, 'amount_total': totals['total_included'],
            'amount_tax': totals['total_included'] - totals['total_excluded'], 'amount_paid': 0, 'amount_return': 0,
            'lines': [Command.create({'product_id': product.id, 'qty': 2, 'price_unit': price,
                'discount': discount, 'price_subtotal': totals['total_excluded'], 'price_subtotal_incl': totals['total_included'],
                'tax_ids': [Command.set(taxes.ids)], 'tint_color_code': 'QA-ROJO' if tinted else False,
                'tint_color_name': 'Rojo caja QA' if tinted else False,
                'tint_color_id': self.color.id if tinted else False,
                'customer_note': False if tinted else 'Para fachada'})]})
        if tinted:
            self.env['pos.order.line'].create({'order_id': order.id, 'product_id': self.colorant.id,
                'qty': 24, 'price_unit': 0, 'price_subtotal': 0, 'price_subtotal_incl': 0,
                'combo_parent_id': order.lines.id, 'tax_ids': [Command.clear()]})
        return order

    def test_regular_ticket_creates_unpaid_draft_and_is_idempotent(self):
        ticket = self._ticket(discount=10)
        result = ticket.action_create_sale_quotation()
        quote = self.env['sale.order'].browse(result['id'])
        self.assertEqual(quote.state, 'draft')
        self.assertEqual(quote.partner_id, ticket.partner_id)
        self.assertEqual(quote.order_line.product_id, self.product)
        self.assertEqual(quote.amount_total, 180)
        self.assertEqual(quote.order_line.discount, 10)
        self.assertIn('fachada', quote.order_line.name)
        self.assertFalse(quote.picking_ids | ticket.picking_ids)
        self.assertFalse(quote.invoice_ids)
        self.assertEqual(ticket.state, 'cancel')
        self.assertEqual(ticket.action_create_sale_quotation(), result)
        self.assertEqual(ticket.get_generated_sale_quotation(), result)
        with self.assertRaises(UserError):
            ticket.write({'state': 'draft'})

    def test_quotation_ignores_default_sale_state(self):
        ticket = self._ticket()
        ticket.with_context(default_state='sale').action_create_sale_quotation()
        self.assertEqual(ticket.generated_quotation_id.state, 'draft')

    def test_ui_retry_recovers_quotation_by_uuid_without_syncing_cancelled_ticket(self):
        ticket = self._ticket()
        expected = ticket.action_create_sale_quotation()
        result = self.env['pos.order'].create_sale_quotation_from_ui({'uuid': ticket.uuid, 'state': 'draft'})
        self.assertEqual(result, expected)

    def test_ui_rejects_paid_order_before_sync(self):
        ticket = self._ticket()
        with self.assertRaises(UserError):
            self.env['pos.order'].create_sale_quotation_from_ui({'uuid': ticket.uuid, 'state': 'paid'})
        self.assertFalse(ticket.generated_quotation_id)

    def test_tinted_ticket_accepts_omitted_component_discount_from_pos(self):
        ticket = self._ticket(tinted=True, discount=10)
        expected = {
            'partner_id': ticket.partner_id.id, 'pricelist_id': ticket.pricelist_id.id,
            'fiscal_position_id': ticket.fiscal_position_id.id,
            'lines': [[line.uuid, line.product_id.id, line.qty, line.price_unit,
                       None if line.combo_parent_id else line.discount,
                       line.combo_parent_id.uuid or False, line.customer_note or '',
                       line.tint_color_code or False] for line in ticket.lines],
        }
        ticket.action_create_sale_quotation(expected)
        self.assertEqual(ticket.generated_quotation_id.state, 'draft')
        self.assertEqual(ticket.generated_quotation_id.order_line._tint_recipe()['doses'][0]['points'], 12)

    def test_tinted_ticket_keeps_price_discount_and_frozen_doses(self):
        ticket = self._ticket(tinted=True, discount=10)
        ticket.action_create_sale_quotation()
        quote = ticket.generated_quotation_id
        self.assertEqual(len(quote.order_line), 1)
        self.assertEqual(quote.order_line.product_id, self.base)
        self.assertAlmostEqual(quote.amount_total, 403.2)
        self.assertEqual(quote.order_line._tint_recipe()['doses'][0]['points'], 12)
        self.assertIn('Rojo caja QA', quote.order_line.name)
        self.assertFalse(any('"doses"' in str(message.body) for message in quote.message_ids))
        quote._recompute_pricing_rules()
        self.assertAlmostEqual(quote.amount_total, 403.2)
        self.assertFalse(ticket.picking_ids | quote.picking_ids)

    def test_reinvoice_ticket_keeps_tint_color(self):
        ticket = self._ticket(tinted=True)
        rows = {row[2]['product_id']: row[2] for row in ticket._reinvoice_pos_lines(ticket)}
        fields = ('tint_color_code', 'tint_color_name', 'tint_color_id')
        self.assertEqual([rows[self.base.id][field] for field in fields],
                         ['QA-ROJO', 'Rojo caja QA', self.color.id])
        self.assertFalse(any(rows[self.colorant.id][field] for field in fields))
        self.assertIn('tint_color_name', self.env['pos.order.line']._load_pos_data_fields(self.config))

    def test_tint_color_reaches_quotation_recipe_and_reinvoice(self):
        ticket = self._ticket(tinted=True)
        self.assertEqual(ticket.lines.filtered('tint_color_code').tint_group_name,
                         '%s + [QA-ROJO] Rojo caja QA' % self.base.display_name)
        ticket.action_create_sale_quotation()
        quote = ticket.generated_quotation_id
        recipe = quote.order_line._tint_recipe()
        self.assertEqual([recipe[key] for key in ('color_id', 'color_code', 'color_name')],
                         [self.color.id, 'QA-ROJO', 'Rojo caja QA'])
        self.assertEqual(quote.order_line.name, '%s\n+ [QA-ROJO] Rojo caja QA' % self.base.display_name)
        values = ticket._reinvoice_sale_lines(quote)[0][2]
        self.assertEqual([values[key] for key in ('tint_color_id', 'tint_color_code', 'tint_color_name')],
                         [self.color.id, 'QA-ROJO', 'Rojo caja QA'])

    def test_tint_invoice_keeps_only_real_notes(self):
        ticket = self._ticket(tinted=True)
        base_line = ticket.lines.filtered('tint_color_code')
        for note in (False, 'Para fachada', '+ brocha de regalo', 'Color: igual al de la muestra'):
            base_line.customer_note = note
            values = [command[2] for command in ticket._prepare_invoice_lines('out_invoice')]
            self.assertEqual(values[0]['name'], '%s + [QA-ROJO] Rojo caja QA' % self.base.display_name)
            self.assertEqual([item['name'] for item in values if item.get('display_type') == 'line_note'],
                             [note] if note else [])

    def test_quotation_from_ticket_keeps_tint_note(self):
        ticket = self._ticket(tinted=True)
        ticket.lines.filtered('tint_color_code').customer_note = 'Para fachada'
        ticket.action_create_sale_quotation()
        line = ticket.generated_quotation_id.order_line
        self.assertEqual(line.name, '%s\n+ [QA-ROJO] Rojo caja QA\nPara fachada' % self.base.display_name)
        self.assertEqual(line.tint_note, 'Para fachada')
        self.assertEqual(ticket._reinvoice_sale_lines(line.order_id)[0][2]['customer_note'], 'Para fachada')
        self.base.name = 'Base renombrada QA'
        self.assertFalse(line.tint_note)

    def test_tint_added_to_existing_quotation_keeps_sale_format(self):
        quote = self.env['sale.order'].create({
            'partner_id': self.partner.id, 'pricelist_id': self.pricelist.id,
            'order_line': [Command.create({'product_id': self.product.id, 'product_uom_qty': 1})]})
        ticket = self._ticket(tinted=True)
        tint = ticket.lines.filtered('tint_color_code')
        self.env['pos.order.line'].create({
            'order_id': ticket.id, 'product_id': self.product.id, 'qty': 1, 'price_unit': 100,
            'price_subtotal': 100, 'price_subtotal_incl': 100, 'tax_ids': [Command.clear()],
            'sale_order_origin_id': quote.id, 'sale_order_line_id': quote.order_line.id})
        description = '%s\n+ [QA-ROJO] Rojo caja QA' % self.base.display_name

        def save(note):
            tint.customer_note = note
            ticket.with_context(pos_save_quotation_uuid=ticket.uuid)._sync_pos_sale_changes(True)
            return quote.order_line.filtered('tint_snapshot').name

        self.assertEqual(save(False), description)
        self.assertEqual(save(False), description)
        # El texto de la nota también aparece en el color, pero no como renglón propio.
        self.assertEqual(save('Rojo caja QA'), description + '\nRojo caja QA')
        self.assertEqual(save('Rojo caja QA'), description + '\nRojo caja QA')
        self.assertEqual(save('Para sala'), description + '\nPara sala')
        self.assertEqual(save(False), description)
        self.assertEqual(quote.order_line.filtered('tint_snapshot').tint_snapshot['color_id'], self.color.id)

    def test_tint_sales_report_groups_sale_and_pos_color(self):
        quoted, sold = self._ticket(tinted=True), self._ticket(tinted=True)
        quoted.action_create_sale_quotation()
        sold.write({'state': 'paid', 'lines': [
            Command.update(sold.lines.filtered('tint_color_code').id, {'customer_note': 'Para fachada'})]})
        self.env.flush_all()
        rows = self.env['tint.sales.report'].search([
            '|', ('sale_order_id', '=', quoted.generated_quotation_id.id), ('pos_order_id', '=', sold.id)])
        self.assertEqual(sorted(rows.mapped('source')), ['pos', 'sale'])
        self.assertEqual(rows.mapped('color'), ['[QA-ROJO] Rojo caja QA'] * 2)
        self.assertEqual(rows.filtered(lambda row: row.source == 'pos').color_id, self.color)

    def test_pos_ticket_tint_line_price_origin_is_tint(self):
        ticket = self._ticket(tinted=True)
        self.env['pos.order.line'].create({'order_id': ticket.id, 'product_id': self.product.id,
            'qty': 2, 'price_unit': 100, 'price_subtotal': 200, 'price_subtotal_incl': 200,
            'price_origin': 'manual', 'tax_ids': [Command.clear()]})
        ticket.amount_total += 200
        ticket.action_create_sale_quotation()
        lines = ticket.generated_quotation_id.order_line
        tinted = lines.filtered('tint_snapshot')
        regular = lines - tinted
        self.assertEqual(tinted.price_origin, 'tint')
        self.assertEqual(tinted.price_origin_label, 'Precio del entintado: base más colorantes')
        self.assertEqual(regular.price_origin, 'manual')
        self.assertEqual(regular.price_origin_label, 'Precio conservado del Punto de Venta')

    def test_pos_ticket_tint_keeps_cashier_price_origin(self):
        ticket = self._ticket(tinted=True)
        label = 'Base $200.00 + colorantes $24.00 = $224.00 → Tarifa «Caja», regla «Entintado»: $224.00'
        ticket.lines.filtered('tint_color_code').write({
            'price_origin': 'tint_pricelist', 'price_origin_label': label,
        })
        ticket.action_create_sale_quotation()
        tinted = ticket.generated_quotation_id.order_line
        self.assertEqual(tinted.price_origin, 'tint_pricelist')
        self.assertEqual(tinted.price_origin_label, label)
        self.assertEqual(tinted.tint_snapshot['price_origin'], 'tint_pricelist')

    def test_tint_quote_keeps_pos_points_for_colorant_stocked_in_ounces(self):
        self.colorant.uom_id = self.env.ref('entintados_pdv.uom_tint_ounce')
        ticket = self._ticket(tinted=True)
        ticket.action_create_sale_quotation()
        quotation = ticket.generated_quotation_id
        self.assertEqual(quotation.state, 'draft')
        self.assertEqual(quotation.order_line._tint_recipe()['doses'][0]['points'], 12)
        wizard = self.env['product.stock.lookup'].create({
            'sale_order_id': quotation.id, 'sale_line_id': quotation.order_line.id,
            'warehouse_id': quotation.warehouse_id.id,
        })
        colorant = wizard.line_ids.filtered(lambda row: row.product_id == self.colorant)
        self.assertAlmostEqual(colorant.required_qty, 0.5)
        self.assertFalse(ticket.picking_ids | quotation.picking_ids)

    def test_tint_sales_report_counts_only_sold_bases_and_deduplicates_pos_payment(self):
        report = self.env['tint.sales.report']
        color = self.color
        ticket = self._ticket(tinted=True)
        ticket.action_create_sale_quotation()
        quote = ticket.generated_quotation_id
        self.env.flush_all()
        quotation_rows = report.search([('base_id', '=', self.base.id)])
        self.assertEqual(quotation_rows.status, 'quotation')
        self.assertEqual(quotation_rows.quantity, 2)
        self.assertTrue(quotation_rows.pos_quotation)
        self.assertEqual(quotation_rows.color_id, color)
        self.assertEqual(color.sold_quantity, 0)
        quote.state = 'sale'
        direct = self._ticket(tinted=True)
        direct.state = 'paid'
        linked = self._ticket(tinted=True)
        linked.lines.filtered(lambda line: not line.combo_parent_id).sale_order_line_id = quote.order_line
        linked.state = 'paid'
        self.env.flush_all()
        report.invalidate_model()
        rows = report.search([('base_id', '=', self.base.id)])
        self.assertEqual(len(rows), 2)
        self.assertEqual(set(rows.mapped('source')), {'sale', 'pos'})
        for module, group in (
            ('pos', 'point_of_sale.group_pos_manager'),
            ('sale', 'sales_team.group_sale_manager'),
            ('account', 'account.group_account_readonly'),
        ):
            action = self.env.ref(f'entintados_pdv.action_tint_sales_report_{module}')
            self.assertEqual(action.domain, '[]')
            user = new_test_user(self.env, login=f'tint_report_{module}', groups=f'base.group_user,{group}')
            visible = report.with_user(user).search([('base_id', '=', self.base.id)])
            self.assertEqual(set(visible.ids), set(rows.ids))
            for export in ('excel', 'pdf'):
                export_action = self.env.ref(f'entintados_pdv.action_tint_sales_selected_{export}')
                result = export_action.with_user(user).with_context(
                    active_model=report._name, active_ids=visible.ids).run()
                self.assertEqual(result['type'], 'ir.actions.act_url')
                params = parse_qs(urlsplit(result['url']).query)
                self.assertEqual(json.loads(params['domain'][0]), [['id', 'in', visible.ids]])
                self.assertEqual(params['show_margin'], ['0'])
                result = export_action.with_user(user).with_context(
                    active_model=report._name, active_ids=visible.ids, tint_show_margin=True).run()
                self.assertEqual(parse_qs(urlsplit(result['url']).query)['show_margin'], ['1'])
        self.assertEqual(set(rows.mapped('status')), {'pending'})
        self.assertEqual(sum(rows.mapped('quantity')), 4)
        color.invalidate_recordset(['sold_quantity'])
        self.assertEqual(color.sold_quantity, 4)
        sold_action = color.action_open_sold_tints()
        self.assertEqual(set(report.search(sold_action['domain']).ids), set(rows.ids))
        self.assertEqual(rows.partner_id, self.partner)
        self.assertEqual(rows.base_type_id, self.base.tint_base_type_id)
        self.assertTrue(all('QA-ROJO' in row.base_color for row in rows))
        self.assertFalse(rows.filtered('invoiced'))

        invoice = self.env['account.move'].create({
            'move_type': 'out_invoice',
            'partner_id': quote.partner_id.id,
            'invoice_line_ids': [Command.create({
                'product_id': self.base.id, 'quantity': 1, 'price_unit': 224,
                'sale_line_ids': [Command.link(quote.order_line.id)],
            })],
        })
        self.env.flush_all()
        self.assertFalse(report.search([('base_id', '=', self.base.id), ('invoiced', '=', True)]))
        invoice.action_post()
        self.env.flush_all()
        report.invalidate_model()
        billed = report.search([('base_id', '=', self.base.id), ('invoiced', '=', True)])
        pending = report.search([('base_id', '=', self.base.id), ('invoiced', '=', False)])
        self.assertEqual(billed.quantity, 1)
        self.assertEqual(billed.invoiced_amount, invoice.invoice_line_ids.price_subtotal)
        self.assertEqual(billed.sale_price, quote.order_line.price_unit)
        self.assertEqual(billed.document_id, quote)
        self.assertIn(f'id={quote.id}&model=sale.order', billed.document_url)
        for action in (billed.action_export_excel(), billed.action_open_pdf()):
            params = parse_qs(urlsplit(action['url']).query)
            self.assertEqual(json.loads(params['domain'][0]), [['id', 'in', billed.ids]])
        self.assertEqual(sum(pending.mapped('quantity')), 3)
        color.invalidate_recordset(['sold_quantity'])
        self.assertEqual(color.sold_quantity, 4)
        report_action = self.env.ref('entintados_pdv.action_tint_sales_pdf')
        self.assertEqual(report_action.paperformat_id.orientation, 'Landscape')
        html, _ = report_action._render_qweb_html(report_action.report_name, billed.ids)
        self.assertIn(b'Facturado', html)
        self.assertNotIn(b'>Pendiente<', html)
        self.assertNotIn(b'>Margen</th>', html)
        self.assertIn(b'>Importe</th>', html)
        html, _ = report_action.with_context(tint_show_margin=True)._render_qweb_html(
            report_action.report_name, billed.ids)
        self.assertIn(b'>Margen</th>', html)

    def test_tax_amounts_preserved(self):
        tax = self.env['account.tax'].create({'name': 'IVA caja QA', 'amount': 16, 'type_tax_use': 'sale'})
        ticket = self._ticket(taxes=tax)
        ticket.action_create_sale_quotation()
        self.assertEqual(ticket.generated_quotation_id.amount_total, 232)
        self.assertEqual(ticket.generated_quotation_id.amount_tax, 32)

    def test_manual_ticket_price_survives_sales_recalculation(self):
        ticket = self._ticket()
        # La caja marca así el precio que teclea el cajero.
        ticket.lines.write({'price_unit': 85, 'price_subtotal': 170, 'price_subtotal_incl': 170,
                            'price_origin': 'manual'})
        ticket.amount_total = 170
        ticket.action_create_sale_quotation()
        ticket.generated_quotation_id._recompute_pricing_rules()
        self.assertEqual(ticket.generated_quotation_id.amount_total, 170)

    def test_empty_quotation_reference_from_pos_sync_is_allowed(self):
        ticket = self._ticket()
        ticket.write({'generated_quotation_id': False, 'amount_total': 200})
        self.assertFalse(ticket.generated_quotation_id)
        ticket.action_create_sale_quotation()
        self.assertTrue(ticket.generated_quotation_id)

    def test_pos_without_pricelists_creates_and_reuses_currency_bridge(self):
        ticket = self._ticket()
        ticket.pricelist_id = False
        self.config.pricelist_id = False
        lists = self.env['product.pricelist'].search([
            ('currency_id', '=', ticket.currency_id.id),
            '|', ('company_id', '=', False), ('company_id', '=', ticket.company_id.id)])
        lists.active = False
        ticket.action_create_sale_quotation()
        bridge = ticket.generated_quotation_id.pricelist_id
        self.assertEqual(bridge.currency_id, ticket.currency_id)
        self.assertEqual(bridge.company_id, ticket.company_id)
        self.assertEqual(ticket.generated_quotation_id.amount_total, 200)
        self.assertFalse(self.config.pricelist_id)
        another = self._ticket()
        another.pricelist_id = False
        another.action_create_sale_quotation()
        self.assertEqual(another.generated_quotation_id.pricelist_id, bridge)

    def test_no_customer_and_closed_session_rejected(self):
        ticket = self._ticket()
        ticket.partner_id = False
        with self.assertRaises(UserError):
            ticket.action_create_sale_quotation()
        ticket.partner_id = self.partner
        self.session.state = 'closing_control'
        with self.assertRaises(UserError):
            ticket.action_create_sale_quotation()
        self.assertFalse(ticket.generated_quotation_id)

    def test_paid_or_existing_sale_link_rejected(self):
        ticket = self._ticket()
        ticket.amount_paid = 1
        with self.assertRaises(UserError):
            ticket.action_create_sale_quotation()
        ticket.amount_paid = 0
        quote = self.env['sale.order'].create({'partner_id': self.partner.id})
        ticket.lines.sale_order_origin_id = quote
        with self.assertRaises(UserError):
            ticket.action_create_sale_quotation()

    def test_no_sales_rights_and_forged_reference_rejected(self):
        ticket = self._ticket()
        user = new_test_user(self.env, login='pos_quotation_no_sales', groups='base.group_user,point_of_sale.group_pos_user')
        with self.assertRaises(AccessError):
            ticket.with_user(user).action_create_sale_quotation()
        with self.assertRaises(UserError):
            ticket.generated_quotation_id = self.env['sale.order'].create({'partner_id': self.partner.id})

    def test_cashier_with_sales_rights_can_create_and_recover_native_quotation(self):
        ticket = self._ticket(tinted=True)
        user = new_test_user(self.env, login='pos_quotation_sales_user',
                             groups='base.group_user,point_of_sale.group_pos_user,sales_team.group_sale_salesman')
        ticket.partner_id = self.env['res.partner'].create({'name': 'Cliente del cajero QA',
            'phone': '5555551234', 'is_customer': True, 'user_id': user.id})
        result = ticket.with_user(user).action_create_sale_quotation()
        quote = self.env['sale.order'].browse(result['id']).with_user(user)
        self.assertEqual(quote.user_id, user)
        self.assertNotIn('accounting_return_ids', ticket.with_user(user)._load_pos_data_fields(self.config))
        data = quote.load_sale_order_from_pos(self.config.id)
        self.assertTrue(data['sale.order.line'][0]['tint_snapshot']['base_only'])

    def test_total_mismatch_rolls_back_quote_and_keeps_ticket(self):
        ticket = self._ticket()
        ticket.amount_total = 999
        before = self.env['sale.order'].search_count([])
        with self.assertRaises(UserError):
            ticket.action_create_sale_quotation()
        self.assertEqual(self.env['sale.order'].search_count([]), before)
        self.assertEqual(ticket.state, 'draft')

    def test_outdated_ticket_snapshot_cannot_quote_old_lines(self):
        ticket = self._ticket()
        line = ticket.lines
        expected = {'partner_id': self.partner.id, 'pricelist_id': self.pricelist.id,
                    'fiscal_position_id': False,
                    'lines': [[line.uuid, self.product.id, 3, 100, 0, False, 'Para fachada', False]]}
        with self.assertRaises(UserError):
            ticket.action_create_sale_quotation(expected)
        self.assertEqual(ticket.state, 'draft')
        self.assertFalse(ticket.generated_quotation_id)
        expected['lines'][0][2] = 2
        result = ticket.action_create_sale_quotation(expected)
        self.assertEqual(ticket.get_generated_sale_quotation(expected), result)

    def test_tint_quotation_consumes_once_when_confirmation_delivers(self):
        ticket = self._ticket(tinted=True)
        ticket.action_create_sale_quotation()
        quote = ticket.generated_quotation_id
        location = quote.warehouse_id.lot_stock_id
        self.env['stock.quant']._update_available_quantity(self.base, location, 2)
        self.env['stock.quant']._update_available_quantity(self.colorant, location, 24)
        # La cotización no aparta ni consume; la confirmación entrega sola.
        self.assertEqual(self.env['stock.quant']._get_available_quantity(self.colorant, location), 24)
        quote.action_confirm()
        picking = quote.picking_ids
        self.assertEqual(picking.state, 'done')
        self.assertEqual(quote.order_line.qty_delivered, 2)
        self.assertEqual(picking._tint_consumption_moves().quantity, 24)
        for product in (self.base, self.colorant):
            self.assertEqual(self.env['stock.quant']._get_available_quantity(product, location), 0)

    def test_native_pos_pickings_consume_tint_from_quotation(self):
        ticket = self._ticket(tinted=True)
        ticket.action_create_sale_quotation()
        quote = ticket.generated_quotation_id
        location = self.config.picking_type_id.default_location_src_id
        self.env['stock.quant']._update_available_quantity(self.base, location, 2)
        self.env['stock.quant']._update_available_quantity(self.colorant, location, 24)
        recovered = self._ticket()
        recovered.lines.write({'product_id': self.base.id, 'price_unit': 224,
                               'sale_order_line_id': quote.order_line.id, 'sale_order_origin_id': quote.id})
        recovered.state = 'paid'
        recovered._create_order_picking()
        self.assertEqual(recovered.picking_ids.state, 'done')
        # Un movimiento de la base y uno de su colorante, en la misma entrega.
        consumption = recovered.picking_ids._tint_consumption_moves()
        self.assertEqual(consumption.quantity, 24)
        base_move = recovered.picking_ids.move_ids - consumption
        self.assertEqual((base_move.product_id, base_move.quantity), (self.base, 2))
        self.assertEqual(self.env['stock.quant']._get_available_quantity(self.colorant, location), 0)
        self.assertEqual(quote.order_line.qty_delivered, 2)
        quote.action_confirm()
        self.assertEqual(quote.state, 'sale')
        # La confirmación no vuelve a entregar lo que ya salió en la caja.
        self.assertFalse(quote.picking_ids.move_ids - recovered.picking_ids.move_ids)
        self.assertEqual(quote.order_line.qty_delivered, 2)

    def test_quotation_keeps_original_price_of_the_ticket(self):
        ticket = self._ticket()
        ticket.lines.original_price_unit = 130.0
        self.product.list_price = 150.0
        quote = self.env['sale.order'].browse(ticket.action_create_sale_quotation()['id'])
        self.assertEqual(quote.order_line.original_price_unit, 130.0)
        quote.action_confirm()
        invoice = quote._create_invoices()
        self.assertEqual(invoice.invoice_line_ids.original_price_unit, 130.0)

    def test_tinted_quotation_keeps_original_price_of_the_ticket(self):
        ticket = self._ticket(tinted=True)
        ticket.lines.filtered(lambda line: line.product_id == self.base).original_price_unit = 400.0
        quote = self.env['sale.order'].browse(ticket.action_create_sale_quotation()['id'])
        self.assertEqual(quote.order_line.original_price_unit, 400.0)
        quote.action_confirm()
        self.assertEqual(quote.order_line.original_price_unit, 400.0)
