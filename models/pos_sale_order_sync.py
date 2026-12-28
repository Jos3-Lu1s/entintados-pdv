import math

from odoo import _, api, Command, models
from odoo.exceptions import UserError

from .sale_order_line import POS_CHARGED_PRICES
from .sale_tint import _TINT_OPERATION

# Precio, descuento y origen que la caja cobró y que la línea de venta debe reflejar.
_CHARGED_PRICE_FIELDS = ('discount', 'price_origin', 'price_origin_label', 'pricing_rule_type',
                         'pricing_rule_origin', 'pricing_rule_id', 'promo_reward_id')


class PosOrderSaleSync(models.Model):
    _inherit = 'pos.order'

    @api.model
    def sync_from_ui(self, orders):
        # `pos_sale` confirms the quotation after processing the ticket; that confirmation
        # re-evaluates promotions while the ticket already counts as invoiced on the line.
        return super(PosOrderSaleSync, self.with_context(pos_charged_prices=POS_CHARGED_PRICES)).sync_from_ui(orders)

    def _process_saved_order(self, draft):
        self.ensure_one()
        save_quotation = self.env.context.get('pos_save_quotation_uuid') == self.uuid
        if self.state != 'cancel' and not self.is_refund and not draft:
            self._check_sale_not_delivered()
        if self.state != 'cancel' and not self.is_refund and (not draft or save_quotation):
            self._sync_pos_sale_changes(draft)
        return super()._process_saved_order(draft)

    def _check_sale_not_delivered(self):
        """Rechaza cobrar lo que Ventas ya entregó: el ticket genera su propia salida.

        La carga en la caja ya lo impide; esto cubre el pedido que se confirma en Ventas con la
        cotización abierta en la caja.
        """
        self.ensure_one()
        sale_lines = self.lines.filtered(lambda line: line.qty > 0).sale_order_line_id
        if not sale_lines:
            return
        self.env['res.company']._with_locked_records(sale_lines.order_id)
        sale_lines.invalidate_recordset(['move_ids'])
        delivered = sale_lines.sudo().filtered(lambda line: line._has_net_delivery())
        if delivered:
            raise UserError(_(
                'El pedido %(orders)s se confirmó en Ventas mientras estaba abierto en la caja y su material '
                'ya se entregó: %(products)s. No se registró el cobro. Quita la cotización del ticket y '
                'cobra el pedido desde Ventas.',
                orders=', '.join(delivered.order_id.mapped('name')),
                products=', '.join(delivered.product_id.mapped('display_name')),
            ))

    def _sync_pos_sale_changes(self, draft):
        self.ensure_one()
        previous = self.env['sale.order.line'].browse(self.env.context.get('previous_pos_sale_line_ids', [])).exists()
        baseline_ids = self.env.context.get('pos_quotation_line_ids', [])
        baseline = self.env['sale.order.line']
        if isinstance(baseline_ids, (list, tuple)):
            baseline = baseline.browse([
                line_id for line_id in baseline_ids if type(line_id) is int and line_id > 0
            ]).exists()
        origins = self.lines.sale_order_line_id.order_id | previous.order_id
        explicit_save = self.env.context.get('pos_save_quotation_uuid') == self.uuid
        if not origins and baseline and explicit_save:
            # Si se reemplazaron todas las líneas, la cotización solo viene del cliente.
            origins = baseline.order_id
            origins.check_access('write')
        if len(origins) != 1:
            if explicit_save:
                raise UserError(_('No se pudo identificar una única cotización de origen para guardar los cambios.'))
            return
        sale_order = origins
        sale_order.check_access('read')
        if (sale_order.company_id != self.company_id or sale_order.currency_id != self.currency_id
                or sale_order.partner_id != self.partner_id):
            if explicit_save:
                raise UserError(_('La compañía, moneda o cliente del ticket no coincide con la cotización de origen.'))
            return
        previous |= sale_order.order_line & baseline
        self.env['res.company']._with_locked_records(sale_order)
        sale_order.invalidate_recordset()
        invoice_lines = sale_order.sudo().order_line.filtered(lambda line: not line.is_downpayment).invoice_lines
        invoices = invoice_lines.move_id.filtered(lambda move: move.move_type == 'out_invoice'
                                                  and not move.is_advance_invoice)
        if sale_order.state == 'cancel' or invoices.filtered(
            lambda move: move.state in ('draft', 'posted')
            or move.l10n_mx_edi_cfdi_state in ('sent', 'global_sent', 'cancel_requested')
        ):
            if explicit_save:
                raise UserError(_('La cotización está cancelada o tiene una factura activa y no se puede actualizar.'))
            return

        SaleLine = self.env['sale.order.line'].sudo().with_company(sale_order.company_id).with_context(
            _tint_operation=_TINT_OPERATION, skip_manual_discount_breakdown=True,
            pos_charged_prices=POS_CHARGED_PRICES,
        )
        lines = self.lines.filtered(lambda line: line.qty > 0 and not line.combo_parent_id
                                    and not line.is_reward_line and not line.advance_source_ref
                                    and line.product_id != self.config_id.down_payment_product_id
                                    and not line.product_id.is_accounting_advance)
        if explicit_save and lines.filtered(lambda line: line.product_id.type == 'combo'
                                           and not line.sale_order_line_id):
            raise UserError(_('Agrega los combos comerciales nuevos desde Ventas antes de imprimir la cotización actualizada.'))
        regular_sale_lines = SaleLine.browse(sale_order.order_line.ids).filtered(
            lambda line: line._is_regular_product_line() and not line.tint_snapshot)
        by_product = {line.product_id.id: line for line in regular_sale_lines}
        for line in lines.filtered(lambda line: not line.sale_order_line_id and not line.combo_line_ids
                                   and not line.tint_color_code):
            sale_line = by_product.get(line.product_id.id)
            if sale_line and (not line.sale_order_origin_id or line.sale_order_origin_id == sale_order):
                line.write({'sale_order_line_id': sale_line.id, 'sale_order_origin_id': sale_order.id})
        # Los productos de un combo llevan su precio; van después de su paquete, que al escribirse
        # les copia acuerdo y cantidad.
        combo_items = lines.combo_line_ids.filtered(lambda line: line.qty > 0 and line.combo_item_id)
        linked = (lines | combo_items).filtered(
            lambda line: line.sale_order_line_id.order_id == sale_order
            and line.sale_order_line_id.product_id == line.product_id
            and not line.sale_order_line_id.is_downpayment
            and not line.sale_order_line_id.display_type)
        items = linked.grouped('sale_order_line_id')
        previous_notes = self.env.context.get('previous_pos_sale_notes', {})
        updated, conflicting = [], []
        for sale_line, pos_lines in items.items():
            sale_line = sale_line.with_env(SaleLine.env)
            if (sale_line.invoice_lines.filtered(lambda line: line.parent_state != 'cancel')
                    or (sale_line.pos_order_line_ids.order_id - self).filtered(lambda order: order.state != 'cancel')):
                continue
            qty = sum(line.product_id.uom_id._compute_quantity(
                line.qty, sale_line.product_uom_id, round=False) for line in pos_lines)
            # Lo ya entregado conserva su cantidad: del ticket solo toma lo cobrado.
            delivered = bool(sale_line.move_ids.filtered(lambda move: move.state == 'done'))
            if delivered:
                if draft:
                    continue
                qty = sale_line.product_uom_qty
            values = {pos_line._charged_sale_line_values(sale_line) for pos_line in pos_lines}
            if len(values) != 1:
                if qty != sale_line.product_uom_qty:
                    vals = {'product_uom_qty': qty}
                    if sale_line.tint_snapshot:
                        vals['tint_container_qty'] = qty
                    sale_line.write(vals)
                conflicting.append(sale_line)
                continue
            vals = dict(values.pop())
            taxes = pos_lines[0].tax_ids_after_fiscal_position
            vals.update(product_uom_qty=qty)
            name = sale_line.name
            if previous_note := sale_line.tint_note or previous_notes.get(sale_line.id):
                name = name.removesuffix('\n' + previous_note)
            # La nota de un entintado puede repetir parte del color: se compara por renglón completo.
            note = pos_lines[0].customer_note
            has_note = '\n%s\n' % note in '\n%s\n' % name if sale_line.tint_snapshot else note and note in name
            if note and not has_note:
                name += '\n' + note
            vals['name'] = name
            if sale_line.tint_snapshot:
                vals['tint_snapshot'] = dict(sale_line.tint_snapshot, unit_price=vals['price_unit'])
                vals['tint_container_qty'] = qty
            changes = {key: value for key, value in vals.items()
                       if (sale_line[key].id if isinstance(sale_line[key], models.BaseModel)
                           else sale_line[key]) != value}
            if set(sale_line.tax_ids.ids) != set(taxes.ids):
                changes['tax_ids'] = [Command.set(taxes.ids)]
            original_price = pos_lines[0]._original_price_for_sale(sale_line.product_uom_id)
            if changes or sale_line.original_price_unit != original_price:
                # Siempre explícito: cambiar la cantidad lo volvería a capturar con la lista de hoy.
                sale_line.write(dict(changes, original_price_unit=original_price))
            if changes:
                updated.append(sale_line)
        for line in lines.filtered(lambda line: not line.sale_order_line_id and line.product_id.type != 'combo'
                                   and (not line.sale_order_origin_id or line.sale_order_origin_id == sale_order)
                                   and all(child.product_id.tint_role == 'colorant' for child in line.combo_line_ids)):
            vals = dict(line._charged_sale_line_values(SaleLine.new({'product_uom_id': line.product_id.uom_id.id})))
            vals.update(order_id=sale_order.id, product_id=line.product_id.id,
                        product_uom_id=line.product_id.uom_id.id, product_uom_qty=line.qty,
                        original_price_unit=line.original_price_unit,
                        tax_ids=[Command.set(line.tax_ids_after_fiscal_position.ids)])
            description = line.full_product_name or line.product_id.display_name
            if snapshot := self._quotation_tint_snapshot(line):
                vals.update(tint_snapshot=snapshot, tint_container_qty=line.qty)
                description = sale_order._tint_base_description(snapshot)
            vals['name'] = '\n'.join(filter(None, [description, line.customer_note]))
            sale_line = SaleLine.create(vals)
            line.write({'sale_order_line_id': sale_line.id, 'sale_order_origin_id': sale_order.id})
            updated.append(sale_line)
        removed = (previous - self.lines.sale_order_line_id).filtered(
            lambda line: not line.display_type and not line.is_downpayment
            and not line.qty_delivered and not line.qty_invoiced
            and not line.pos_order_line_ids.filtered(lambda pos_line: pos_line.order_id.state != 'cancel'))
        if removed:
            removed = SaleLine.browse(removed.ids)
            if sale_order.state in ('draft', 'sent'):
                removed.unlink()
            else:
                removed.write({'product_uom_qty': 0})
        if draft:
            sale_order.sudo()._apply_tint_price_ranges()
        if not updated and not conflicting and not removed:
            return
        reference = self.pos_reference or self.name
        body = (_('Cotización actualizada con el ticket pendiente %s.', reference) if draft
                else _('Precios actualizados con lo cobrado en el ticket %s.', reference))
        if conflicting:
            body += ' ' + _(
                'No se actualizaron los precios de %(lines)s: el ticket contiene precios o descuentos distintos.',
                lines=', '.join(line.display_name for line in conflicting),
            )
        sale_order.sudo().message_post(body=body)


class SaleOrderPosPendingBalance(models.Model):
    _inherit = 'sale.order'

    @api.depends('order_line.pos_order_line_ids.order_id.state',
                 'order_line.pos_order_line_ids.price_subtotal_incl')
    def _compute_amount_unpaid(self):
        super()._compute_amount_unpaid()
        for order in self:
            pos_lines = order.order_line.filtered(lambda line: not line.display_type).pos_order_line_ids
            pos_lines |= pos_lines.refund_orderline_ids
            if not pos_lines.filtered(lambda line: line.order_id.state in ('draft', 'cancel')):
                continue
            online_invoices = order.transaction_ids.filtered(
                lambda transaction: transaction.state in ('authorized', 'done')).invoice_ids
            invoice_lines = order.order_line.invoice_lines.filtered(
                lambda line: line.parent_state in ('draft', 'posted') and line.move_id not in online_invoices)
            invoiced = sum(math.copysign(line.price_total, -line.balance) for line in invoice_lines)
            paid = sum(-line.price_subtotal_incl if line.order_id.is_refund else line.price_subtotal_incl
                       for line in pos_lines if line.order_id.state in ('paid', 'done', 'invoiced'))
            order.amount_unpaid = max(order.amount_total - invoiced - paid - order.amount_paid, 0.0)


class SaleOrderLinePosDelivery(models.Model):
    _inherit = 'sale.order.line'

    def _has_net_delivery(self):
        """La línea tiene material entregado por Ventas que no se ha devuelto."""
        self.ensure_one()
        quantity = 0
        for move in self.move_ids.filtered(lambda move: move.state == 'done'):
            moved = move.product_uom._compute_quantity(move.quantity, self.product_uom_id, round=False)
            if move.location_dest_id.usage == 'customer':
                quantity += moved
            elif move.location_id.usage == 'customer':
                quantity -= moved
        return self.product_uom_id.compare(quantity, 0) > 0


class PosOrderLineSaleSync(models.Model):
    _inherit = 'pos.order.line'

    def _original_price_for_sale(self, uom):
        """Precio original del ticket, en la unidad de la línea de venta."""
        self.ensure_one()
        return self.product_id.uom_id._compute_price(self.original_price_unit, uom)

    def _charged_sale_line_values(self, sale_line):
        """Valores cobrados para `sale_line`, como tupla ordenada para poder compararlos.

        El precio del ticket va en la unidad del producto; la línea de venta, en la suya.
        """
        self.ensure_one()
        price = self.product_id.uom_id._compute_price(self.price_unit, sale_line.product_uom_id)
        values = {
            'price_unit': price,
            'technical_price_unit': price,
            'technical_discount': self.discount,
        }
        for name in _CHARGED_PRICE_FIELDS:
            value = self[name]
            values[name] = value.id if isinstance(value, models.BaseModel) else value
        return tuple(sorted(values.items()))
