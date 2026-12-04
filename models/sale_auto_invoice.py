from odoo import Command, api, fields, models, _
from odoo.exceptions import UserError

SALE_INVOICE_LINE_SELECTION = object()


class ResCompany(models.Model):
    _inherit = 'res.company'

    sale_cash_payment_journal_id = fields.Many2one('account.journal',
        string='Diario de efectivo de Ventas', check_company=True,
        domain="[('type', '=', 'cash'), ('company_id', '=', id)]")


class ResConfigSettings(models.TransientModel):
    _inherit = 'res.config.settings'

    sale_cash_payment_journal_id = fields.Many2one(
        related='company_id.sale_cash_payment_journal_id', readonly=False)


class SaleOrder(models.Model):
    _inherit = 'sale.order'

    can_prepare_reinvoice = fields.Boolean(compute='_compute_can_prepare_reinvoice')
    divide_invoices_by_lines = fields.Boolean(
        string='Dividir facturas por líneas', copy=False,
        help='Al crear una factura, permite seleccionar las líneas que se facturarán juntas.',
    )
    sale_cancellation_pending = fields.Boolean(string='Cancelación de venta pendiente', readonly=True, copy=False)

    def action_open_sale_invoice_division(self):
        self.ensure_one()
        self.check_access('write')
        return {
            'type': 'ir.actions.act_window', 'name': _('Dividir facturas'),
            'res_model': 'sale.invoice.division', 'view_mode': 'form', 'target': 'new',
            'context': {'default_order_id': self.id},
        }

    def _get_invoiceable_lines(self, final=False):
        lines = super()._get_invoiceable_lines(final=final)
        if self.env.context.get('_sale_invoice_line_selection') is SALE_INVOICE_LINE_SELECTION:
            selected = set(self.env.context['sale_invoice_line_ids'])
            return lines.filtered(lambda line: line.id in selected)
        return lines

    def _sale_cancellation_fiscal_blockers(self, invoices):
        return invoices.filtered(lambda move: move.l10n_mx_edi_cfdi_state in (
            'sent', 'cancel_requested', 'global_sent',
        ) or (move.l10n_mx_edi_cfdi_uuid and move.l10n_mx_edi_cfdi_state not in ('cancel', 'global_cancel')))

    def _action_cancel(self):
        orders = self.filtered(lambda order: order.state == 'sale')
        if not orders:
            return super()._action_cancel()
        orders.check_access('write')
        self.env['res.company']._with_locked_records(orders)
        orders.invalidate_recordset(['invoice_ids', 'picking_ids'])
        waiting = self.browse()
        blocked_invoices = self.env['account.move']
        for order in orders:
            invoices = order.invoice_ids.filtered(lambda move: move.move_type == 'out_invoice')
            active = invoices.filtered(lambda move: move.state != 'cancel')
            notes = invoices.sale_advance_note_ids
            if active.filtered(lambda move: move.sudo().pos_order_ids):
                raise UserError(_('El pedido tiene facturas del Punto de Venta. Cancela esa operación desde el PDV.'))
            if active.filtered(lambda move: move.invoice_line_ids.sale_line_ids.order_id - order):
                raise UserError(_('Hay una factura compartida con otro pedido. Revisa su cancelación desde Contabilidad.'))
            if active.filtered(lambda move: move.is_advance_invoice and move.sudo().advance_used_invoice_ids - invoices):
                raise UserError(_('Hay un anticipo aplicado a otra factura. Revisa su cancelación desde Contabilidad.'))
            fiscal = order._sale_cancellation_fiscal_blockers(invoices | notes)
            if fiscal:
                order.sale_cancellation_pending = True
                waiting |= order
                blocked_invoices |= fiscal
                continue
            if active:
                notes.filtered(lambda note: note.state != 'cancel').button_cancel()
                active.button_cancel()
                if active.filtered(lambda move: move.state != 'cancel'):
                    raise UserError(_('No se pudo cancelar toda la facturación del pedido. Revisa las facturas en Contabilidad.'))
            order._return_delivered_products_on_sale_cancel()
        ready = self - waiting
        result = super(SaleOrder, ready)._action_cancel() if ready else False
        (orders - waiting).sale_cancellation_pending = False
        if waiting:
            next_action = {'type': 'ir.actions.client', 'tag': 'soft_reload'}
            if (len(waiting) == len(blocked_invoices) == 1 and blocked_invoices.has_access('write')
                    and blocked_invoices.invoice_line_ids.sale_line_ids.order_id == waiting
                    and blocked_invoices._l10n_mx_edi_need_cancel_request()):
                next_action = blocked_invoices.button_request_cancel() or next_action
            return {'type': 'ir.actions.client', 'tag': 'display_notification', 'params': {
                'title': _('Cancelación de venta pendiente'),
                'message': _('Hay un CFDI timbrado que aún no está cancelado. Tramita la cancelación desde la factura. '
                             'Puedes abrir una nueva orden mientras se completa el trámite.'),
                'type': 'warning', 'sticky': True,
                'next': next_action,
            }}
        return result

    def _return_delivered_products_on_sale_cancel(self):
        self.ensure_one()
        pickings = self.picking_ids.sudo().with_company(self.company_id).filtered(
            lambda picking: picking.state == 'done' and picking.picking_type_id.code in ('outgoing', 'internal'))
        self.env['res.company']._with_locked_records(pickings)
        for picking in pickings.sorted('id', reverse=True):
            delivered = picking.move_ids.filtered(lambda move: move.state == 'done'
                and not move.origin_returned_move_id and move.location_id.usage in ('internal', 'transit')
                and move.location_dest_id.usage in ('customer', 'internal', 'transit'))
            quantities = {}
            for move in delivered:
                returns = move.returned_move_ids.filtered(lambda returned: returned.state == 'done')
                quantity = move.quantity - sum(returned.product_uom._compute_quantity(
                    returned.quantity, move.product_uom) for returned in returns)
                if move.product_uom.compare(quantity, 0) > 0:
                    if move.returned_move_ids.filtered(lambda returned: returned.state not in ('done', 'cancel')):
                        raise UserError(_('Completa la devolución pendiente de %s antes de cancelar el pedido.', picking.name))
                    quantities[move.id] = quantity
            if quantities:
                picking._entintados_return_quantities(quantities)._entintados_validate_cancellation_returns()

    def _normal_customer_invoices(self):
        return self.invoice_ids.filtered(lambda invoice:
            invoice.move_type == 'out_invoice' and not invoice.is_advance_invoice)

    def action_prepare_advance_invoice(self):
        self.ensure_one()
        self.check_access('write')
        self.env['res.company']._with_locked_records(self)
        self.invalidate_recordset(['state', 'sale_cancellation_pending', 'invoice_ids', 'invoice_status'])
        if self.state != 'sale' or self.sale_cancellation_pending or not self.sale_advance_enabled:
            raise UserError(_('Confirma un pedido con anticipos habilitados para preparar su factura.'))
        normal = self._normal_customer_invoices()
        invoices = normal.filtered(lambda invoice: invoice.state == 'draft')
        if not invoices and self.invoice_status == 'to invoice':
            self._check_sale_payment_policy()
            invoices = self.with_context(sale_auto_invoice_checkout=True)._create_invoices(final=True)
            if invoices.filtered(lambda invoice: invoice.move_type != 'out_invoice'):
                raise UserError(_('El anticipo se aplica a una factura de cliente.'))
        if not invoices:
            invoices = normal.filtered(lambda invoice: invoice.state == 'posted' and invoice.amount_residual > 0)
        if not invoices:
            raise UserError(_('El pedido no tiene líneas por facturar ni facturas con saldo pendiente.'))
        return self.action_view_invoice(invoices=invoices)

    def _has_only_cancelled_customer_invoices(self):
        invoices = self._normal_customer_invoices()
        return bool(invoices) and all(
            invoice.state == 'cancel'
            and invoice.l10n_mx_edi_cfdi_state not in ('sent', 'global_sent', 'cancel_requested')
            for invoice in invoices
        )

    @api.depends('state', 'invoice_status', 'invoice_ids.state', 'invoice_ids.l10n_mx_edi_cfdi_state',
                 'invoice_ids.is_advance_invoice', 'invoice_ids.move_type', 'sale_cancellation_pending')
    def _compute_can_prepare_reinvoice(self):
        for order in self:
            order.can_prepare_reinvoice = (order.state == 'sale' and not order.sale_cancellation_pending
                                           and order.invoice_status == 'to invoice'
                                           and order._has_only_cancelled_customer_invoices())

    def action_prepare_reinvoice(self):
        self.ensure_one()
        self.check_access('write')
        self.env['res.company']._with_locked_records(self)
        self.invalidate_recordset(['state', 'invoice_ids', 'invoice_status', 'can_prepare_reinvoice'])
        invoices = self._normal_customer_invoices()
        self.env['res.company']._with_locked_records(invoices)
        invoices.invalidate_recordset(['state', 'l10n_mx_edi_cfdi_state'])
        if not self.can_prepare_reinvoice:
            raise UserError(_('La orden debe estar confirmada, tener líneas facturables y tener canceladas sus facturas anteriores.'))
        self._check_sale_payment_policy()
        drafts = self.with_context(sale_auto_invoice_checkout=True)._create_invoices(final=True)
        return self.action_view_invoice(invoices=drafts)

    def _sale_cash_journal(self, invoice):
        journal = invoice.company_id.sale_cash_payment_journal_id
        domain = [('type', '=', 'cash'), ('company_id', '=', invoice.company_id.id),
                  ('active', '=', True), '|', ('currency_id', '=', False),
                  ('currency_id', '=', invoice.currency_id.id)]
        if not journal:
            journals = invoice.env['account.journal'].search(domain, limit=2)
            if len(journals) != 1:
                raise UserError(_('Configura el Diario de efectivo de Ventas en los ajustes de esta compañía.'))
            journal = journals
        if (journal.type != 'cash' or not journal.active or journal.company_id != invoice.company_id
                or (journal.currency_id and journal.currency_id != invoice.currency_id)
                or not journal.default_account_id):
            raise UserError(_('Revisa la compañía, moneda y cuenta de caja del Diario de efectivo de Ventas.'))
        if not journal.inbound_payment_method_line_ids.filtered(lambda method: method.code == 'manual'):
            raise UserError(_('Configura un método de cobro manual en el Diario de efectivo de Ventas.'))
        return journal

    def _sale_pay_invoice_cash(self, invoice):
        if invoice.state != 'posted' or invoice.currency_id.is_zero(invoice.amount_residual):
            return
        journal = self._sale_cash_journal(invoice)
        lines = invoice.line_ids.filtered(lambda line: line.account_type == 'asset_receivable' and not line.reconciled)
        if len(lines.account_id) != 1 or invoice.amount_residual < 0:
            raise UserError(_('No se puede registrar automáticamente el cobro de esta factura.'))
        method = journal.inbound_payment_method_line_ids.filtered(lambda method: method.code == 'manual')[:1]
        payment = invoice.env['account.payment'].with_company(invoice.company_id).create({
            'payment_type': 'inbound', 'partner_type': 'customer',
            'partner_id': invoice.commercial_partner_id.id,
            'company_id': invoice.company_id.id, 'currency_id': invoice.currency_id.id,
            'amount': invoice.amount_residual, 'date': fields.Date.context_today(invoice),
            'journal_id': journal.id, 'payment_method_line_id': method.id,
            'destination_account_id': lines.account_id.id,
            'force_outstanding_account_id': journal.default_account_id.id,
            'memo': _('Cobro en efectivo de Ventas: %s', invoice.name),
        })
        payment.action_post()
        counterpart = payment.move_id.line_ids.filtered(lambda line:
            line.account_id == lines.account_id and not line.reconciled)
        (lines | counterpart).reconcile()
        if not invoice.currency_id.is_zero(invoice.amount_residual):
            raise UserError(_('No se pudo liquidar la factura con el pago en efectivo.'))

    def action_generate_validated_invoice(self, deduct_down_payments=True):
        self = self.with_context(sale_auto_invoice_checkout=True)
        self.check_access('write')
        if not self or any(order.state != 'sale' for order in self):
            raise UserError(_('Confirma la orden de venta antes de generar su factura normal.'))
        if self.filtered('sale_cancellation_pending'):
            raise UserError(_('Este pedido está pendiente de cancelación. Si necesitas facturar, abre una nueva orden.'))
        if self.filtered(lambda order: order.divide_invoices_by_lines and order.invoice_status == 'to invoice'):
            if len(self) != 1:
                raise UserError(_('Abre cada pedido por separado para seleccionar sus líneas a facturar.'))
            return self.action_open_sale_invoice_division()
        self._check_sale_payment_policy()
        with self.env.cr.savepoint():
            self.env['res.company']._with_locked_records(self)
            self.invalidate_recordset(['invoice_status', 'invoice_ids'])
            invoiceable = self.filtered(lambda order: order.invoice_status == 'to invoice')
            if len(invoiceable) == 1:
                action = invoiceable._sale_advance_preview_action(final=bool(deduct_down_payments))
                if action:
                    return action
            elif any(order._sale_advance_preview_action(final=bool(deduct_down_payments)) for order in invoiceable):
                raise UserError(_('Factura por separado los pedidos con anticipos disponibles.'))
            invoices = (invoiceable.with_context(sale_auto_invoice_checkout=True)._create_invoices(final=bool(deduct_down_payments))
                        if invoiceable else self.env['account.move'])
            if not invoices:
                invoices = self.invoice_ids.filtered(lambda move:
                    move.move_type == 'out_invoice' and move.state != 'cancel' and not move.is_advance_invoice)
            if not invoices:
                raise UserError(_('No hay líneas facturables para generar una factura normal.'))
            if not invoiceable and len(invoices) == 1:
                action = invoices._sale_advance_choice_action()
                if action:
                    return action
            elif not invoiceable and any(invoice._sale_advance_sources() for invoice in invoices):
                raise UserError(_('Factura por separado los pedidos con anticipos disponibles.'))
            return self._sale_finalize_invoices(invoices)

    def _sale_advance_preview_action(self, final=False, division=None):
        self.ensure_one()
        lines = division.order_line_ids if division else self._get_invoiceable_lines(final=final)
        if not lines:
            return False
        sources = self.env['account.move']._available_sale_advances(
            self.company_id, self.currency_id, self.partner_invoice_id.commercial_partner_id,
        )
        if not sources:
            return False
        tax = self.env['account.tax']
        base_lines = [
            line._prepare_base_line_for_taxes_computation(quantity=line.qty_to_invoice)
            for line in lines if not line.display_type
        ]
        tax._add_tax_details_in_base_lines(base_lines, self.company_id)
        tax._round_base_lines_tax_details(base_lines, self.company_id)
        total = tax._get_tax_totals_summary(base_lines, self.currency_id, self.company_id)['total_amount_currency']
        if self.currency_id.compare_amounts(total, 0) <= 0:
            return False
        return {
            'type': 'ir.actions.act_window', 'name': _('Usar anticipo en la factura'),
            'res_model': 'sale.invoice.advance', 'view_mode': 'form', 'target': 'new',
            'context': {
                'default_order_id': self.id, 'default_division_id': division.id if division else False,
                'default_deduct_down_payments': final, 'default_invoice_total': total,
                'default_source_line_ids': [Command.create({'source_id': source.id, 'selected': True})
                                            for source in sources],
            },
        }

    def _sale_finalize_invoices(self, invoices):
        invoices = invoices.with_context(sale_auto_invoice_checkout=True)
        self.env['res.company']._with_locked_records(invoices)
        invoices.invalidate_recordset(['state', 'amount_residual', 'payment_state'])
        for invoice in invoices:
            if invoice.move_type != 'out_invoice' or invoice.is_advance_invoice:
                raise UserError(_('Esta operación genera únicamente facturas normales de cliente.'))
            policies = set(invoice.invoice_line_ids.sale_line_ids.order_id.mapped('l10n_mx_edi_payment_policy')) - {False}
            if len(policies) != 1:
                raise UserError(_('La factura debe tener una sola política de pago de Ventas: PUE o PPD.'))
            policy = policies.pop()
            if invoice.state == 'draft':
                invoice.l10n_mx_edi_payment_policy = policy
            if policy == 'PUE' and invoice.amount_residual:
                if invoice.state == 'draft':
                    invoice.l10n_mx_edi_payment_method_id = self.env.ref('l10n_mx_edi.payment_method_efectivo')
            if invoice.state == 'draft':
                result = invoice.action_post()
                if invoice.state != 'posted':
                    # Keep native credit/risk approval actions and their draft invoice.
                    if isinstance(result, dict):
                        return result
                    raise UserError(_('La factura requiere completar su validación antes de continuar.'))
            if policy == 'PUE':
                self._sale_pay_invoice_cash(invoice)
        return self.action_view_invoice(invoices=invoices)
