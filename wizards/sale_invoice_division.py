from odoo import _, api, fields, models
from odoo.exceptions import UserError

from ..models.sale_auto_invoice import SALE_INVOICE_LINE_SELECTION


class SaleInvoiceDivision(models.TransientModel):
    _name = 'sale.invoice.division'
    _description = 'Dividir facturas de un pedido de Ventas'

    order_id = fields.Many2one('sale.order', required=True, readonly=True)
    available_line_ids = fields.Many2many('sale.order.line', compute='_compute_available_lines')
    order_line_ids = fields.Many2many(
        'sale.order.line', 'sale_invoice_division_line_rel', string='Líneas de esta factura', required=True,
    )

    @api.depends('order_id.order_line.qty_to_invoice', 'order_id.order_line.display_type')
    def _compute_available_lines(self):
        for wizard in self:
            wizard.available_line_ids = wizard._available_lines()

    def _available_lines(self):
        return self.order_id._get_invoiceable_lines().filtered(
            lambda line: not line.display_type and not line.is_downpayment and line.qty_to_invoice > 0
        )

    def action_prepare_invoice(self):
        self._check_requested_lines()
        return self.order_id._sale_advance_preview_action(division=self) or self.order_id.action_view_invoice(
            invoices=self._create_selected_invoice(),
        )

    def _check_requested_lines(self):
        self.ensure_one()
        order = self.order_id
        order.check_access('write')
        self.env['res.company']._with_locked_records(order)
        # A partial invoice may leave the order status unchanged, so serialize competing divisions explicitly.
        self.env.cr.execute('UPDATE sale_order SET write_date = write_date WHERE id = %s', [order.id])
        order.invalidate_recordset(['state', 'sale_cancellation_pending', 'order_line'])
        order.order_line.invalidate_recordset(['qty_to_invoice'])
        if order.state != 'sale' or order.sale_cancellation_pending:
            raise UserError(_('Usa un pedido confirmado que no esté pendiente de cancelación.'))
        lines = self.order_line_ids
        if not lines or lines - self._available_lines():
            raise UserError(_('Selecciona líneas del pedido que todavía estén pendientes de facturar.'))
        if order.order_line.filtered(lambda line: line.is_downpayment or line.is_reward_line
                                      or line.product_id.type == 'combo' or line.combo_item_id):
            raise UserError(_('Factura el pedido completo si incluye anticipos, promociones o combos comerciales.'))
        order._check_sale_payment_policy()

    def _create_selected_invoice(self):
        order = self.order_id
        invoices = order.with_context(
            sale_auto_invoice_checkout=True,
            _sale_invoice_line_selection=SALE_INVOICE_LINE_SELECTION,
            sale_invoice_line_ids=self.order_line_ids.ids,
        )._create_invoices()
        if len(invoices) != 1 or invoices.move_type != 'out_invoice':
            raise UserError(_('Selecciona líneas que correspondan a una factura de cliente.'))
        return invoices
