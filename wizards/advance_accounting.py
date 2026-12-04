import json
import math
from urllib.parse import urlencode

from odoo import api, Command, fields, models, _
from odoo.exceptions import UserError
from odoo.fields import Domain


class CustomerAdvancePrint(models.TransientModel):
    _name = 'customer.advance.print'
    _description = 'Imprimir facturas de anticipo'

    report_kind = fields.Selection(
        [('general', 'General'), ('detail', 'Detallado')],
        string='Tipo de reporte', required=True, default='general',
    )
    invoice_domain = fields.Json(readonly=True)

    def action_print(self):
        self.ensure_one()
        self.check_access('read')
        report = self.env.ref('entintados_pdv.action_customer_advance_pdf')
        query = urlencode({'context': json.dumps({'allowed_company_ids': self.env.companies.ids})})
        return {
            'type': 'ir.actions.act_url',
            'target': 'new',
            'url': f'/report/pdf/{report.report_name}/{self.id}?{query}',
        }

    def _report_sections(self):
        self.ensure_one()
        domain = Domain(self.invoice_domain or []) & Domain([
            ('move_type', '=', 'out_invoice'), ('is_advance_invoice', '=', True),
        ])
        invoices = self.env['account.move'].search(domain, order='partner_id, invoice_date desc, id desc')
        fields_to_sum = ('amount_total', 'advance_applied', 'advance_available')
        balances = {invoice.id: invoice._advance_report_balances() for invoice in invoices}
        sections = []
        for currency, records in invoices.grouped('currency_id').items():
            sections.append({
                'currency': currency,
                'customers': [
                    {
                        'name': partner.display_name,
                        'invoices': moves,
                        'count': len(moves),
                        'amounts': [sum(balances[move.id][name] for move in moves) for name in fields_to_sum],
                    }
                    for partner, moves in records.grouped('partner_id').items()
                ],
                'totals': [sum(balances[move.id][name] for move in records) for name in fields_to_sum],
            })
        return sections

class PurchaseAdvanceInvoice(models.TransientModel):
    _name = 'purchase.advance.invoice'
    _description = 'Factura de anticipo de proveedor'

    purchase_id = fields.Many2one('purchase.order', required=True, readonly=True)
    currency_id = fields.Many2one(related='purchase_id.currency_id')
    amount_type = fields.Selection([('fixed', 'Importe fijo'), ('percentage', 'Porcentaje')], default='fixed', required=True)
    amount = fields.Monetary(string='Importe antes de impuestos')
    percentage = fields.Float(string='Porcentaje del subtotal')
    tax_ids = fields.Many2many('account.tax', string='Impuestos del comprobante', domain="[('type_tax_use', '=', 'purchase')]" )
    reference = fields.Char(string='Referencia del comprobante del proveedor', required=True)
    fiscal_kind = fields.Selection([
        ('on_account', 'Pago a cuenta de una operación definida'),
        ('fiscal', 'Anticipo fiscal (operación aún no definida)'),
    ], default='on_account', required=True)

    def action_create(self):
        self.ensure_one()
        order = self.purchase_id
        if order.state != 'purchase':
            raise UserError(_('Confirma la orden de compra antes de registrar su factura de anticipo.'))
        company = order.company_id
        if not company.supplier_advance_account_id or not company.advance_product_id:
            raise UserError(_('Configura primero la cuenta y el producto de anticipos en Ajustes de Contabilidad.'))
        company._check_advance_configuration()
        amount = self.amount
        if self.amount_type == 'percentage':
            if not 0 < self.percentage <= 100:
                raise UserError(_('El porcentaje debe ser mayor que cero y no superar 100.'))
            amount = order.currency_id.round(order.amount_untaxed * self.percentage / 100)
        if order.currency_id.compare_amounts(amount, 0) <= 0:
            raise UserError(_('El importe del anticipo debe ser positivo.'))
        if any(tax.company_id != company for tax in self.tax_ids):
            raise UserError(_('Los impuestos deben pertenecer a la compañía de la compra.'))
        previous = sum(order.advance_invoice_ids.filtered(lambda move: move.state != 'cancel').mapped('amount_untaxed'))
        if order.currency_id.compare_amounts(previous + amount, order.amount_untaxed) > 0:
            raise UserError(_('Los anticipos no pueden superar el subtotal de la orden de compra.'))
        invoice = self.env['account.move'].with_company(company).create({
            'move_type': 'in_invoice', 'partner_id': order.partner_id.id,
            'company_id': company.id, 'currency_id': order.currency_id.id,
            'invoice_date': fields.Date.context_today(self), 'ref': self.reference,
            'invoice_origin': order.name, 'advance_document': True,
            'advance_purchase_id': order.id, 'advance_fiscal_kind': self.fiscal_kind,
            'invoice_line_ids': [Command.create({
                'product_id': company.advance_product_id.id,
                'name': _('Anticipo de %s') % order.name,
                'account_id': company.supplier_advance_account_id.id,
                'quantity': 1, 'price_unit': amount, 'tax_ids': [Command.set(self.tax_ids.ids)],
            })],
        })
        return self.env['account.move']._action_open_moves(invoice, _('Factura de anticipo del proveedor'))


class AccountAdvanceApply(models.TransientModel):
    _name = 'account.advance.apply'
    _description = 'Aplicación de anticipo a factura'

    invoice_id = fields.Many2one('account.move', required=True, readonly=True)
    company_id = fields.Many2one(related='invoice_id.company_id')
    partner_id = fields.Many2one(related='invoice_id.commercial_partner_id')
    currency_id = fields.Many2one(related='invoice_id.currency_id')
    source_move_type = fields.Char(compute='_compute_source_move_type')
    source_id = fields.Many2one('account.move', string='Factura de anticipo', required=True)
    available = fields.Monetary(related='source_id.advance_available', string='Disponible')
    amount = fields.Monetary(string='Importe a aplicar con impuestos', required=True)
    mode = fields.Selection([
        ('deduction', 'Deducir en factura de remanente (borrador)'),
        ('credit_note', 'Preparar nota de aplicación (factura completa)'),
    ], default='deduction', required=True)

    @api.depends('invoice_id.move_type')
    def _compute_source_move_type(self):
        for wizard in self:
            wizard.source_move_type = 'in_invoice' if wizard.invoice_id.move_type == 'in_invoice' else 'out_invoice'

    @api.onchange('source_id')
    def _onchange_source(self):
        self.amount = min(self.available, self.invoice_id.amount_residual or self.invoice_id.amount_total)

    def action_apply(self):
        document = self._prepare_application()
        return document._action_open_moves(document, _('Documento de aplicación de anticipo'))

    def _prepare_application(self, automatic_sale_note=False):
        self.ensure_one()
        target, source = self.invoice_id, self.source_id
        target.check_access('write')
        source.check_access('read')
        if (target.move_type not in ('in_invoice', 'out_invoice') or target.is_advance_invoice
                or source.move_type != target.move_type or not source.is_advance_invoice
                or source.state != 'posted' or source.company_id != target.company_id
                or source.currency_id != target.currency_id or source.commercial_partner_id != target.commercial_partner_id):
            raise UserError(_('Selecciona una factura de anticipo contabilizada del mismo contacto, compañía y moneda.'))
        source._lock_advance_balances()
        if (source.currency_id.compare_amounts(self.amount, 0) <= 0
                or source.currency_id.compare_amounts(self.amount, source.advance_available) > 0):
            raise UserError(_('El importe debe ser positivo y no superar el anticipo disponible.'))
        limit = target.amount_total if self.mode == 'deduction' else target.amount_residual
        if automatic_sale_note:
            limit = target.amount_total - sum(target.sale_advance_note_ids.filtered(
                lambda note: note.state == 'draft').mapped('amount_total'))
        if target.currency_id.compare_amounts(self.amount, limit) > 0:
            raise UserError(_('El anticipo aplicado no puede superar el importe pendiente de la factura.'))
        if self.mode == 'deduction' and target.state != 'draft':
            raise UserError(_('Solo puedes deducir anticipos en una factura en borrador.'))
        if self.mode == 'credit_note' and target.state != 'posted' and not automatic_sale_note:
            raise UserError(_('Contabiliza la factura completa antes de preparar su nota de aplicación.'))
        account = source._advance_account()
        originals = source.invoice_line_ids.filtered(lambda line: line.display_type == 'product')
        if not account or not originals or any(line.account_id != account for line in originals):
            raise UserError(_('La factura original debe utilizar la cuenta de anticipos configurada.'))
        if source.amount_total <= 0:
            raise UserError(_('La factura de anticipo debe tener un total positivo.'))
        ratio = self.amount / source.amount_total
        commands = []
        for original in originals:
            values = {
                'name': _('Aplicación de anticipo %s') % source.name,
                'product_id': original.product_id.id,
                'product_uom_id': original.product_uom_id.id,
                'quantity': original.quantity, 'discount': original.discount,
                'price_unit': original.price_unit * ratio * (-1 if self.mode == 'deduction' else 1),
                'account_id': account.id, 'advance_source_id': source.id,
                'tax_ids': [Command.set(original.tax_ids.ids)],
                'analytic_distribution': original.analytic_distribution,
            }
            commands.append(Command.create(values))
        original_total = target.amount_total
        if self.mode == 'deduction':
            document = target
            document.write({'invoice_line_ids': commands})
            applied = original_total - document.amount_total
        else:
            document = self.env['account.move'].with_company(target.company_id).create({
                'move_type': 'in_refund' if target.move_type == 'in_invoice' else 'out_refund',
                'partner_id': target.partner_id.id, 'company_id': target.company_id.id,
                'currency_id': target.currency_id.id, 'journal_id': target.journal_id.id,
                'invoice_date': fields.Date.context_today(self),
                'ref': _('Aplicación de anticipo %s a %s') % (source.name, target.name),
                'advance_target_id': target.id, 'invoice_line_ids': commands,
                'sale_advance_auto_apply': automatic_sale_note,
            })
            applied = document.amount_total
        if target.currency_id.compare_amounts(applied, self.amount):
            raise UserError(_('Los impuestos o redondeos dan una aplicación de %(actual)s en lugar de %(expected)s. Ajusta el importe.', actual=applied, expected=self.amount))
        if source.advance_fiscal_kind == 'fiscal' and not automatic_sale_note:
            # Remnant relates to the advance; the application credit relates to the full invoice.
            origin = source if self.mode == 'deduction' else target
            uuid = getattr(origin, 'l10n_mx_edi_cfdi_uuid', False)
            if not uuid or 'l10n_mx_edi_cfdi_origin' not in document._fields:
                raise UserError(_('El flujo de anticipo fiscal requiere la localización mexicana y el UUID del CFDI de origen.'))
            relation = '07|%s' % uuid
            existing = document.l10n_mx_edi_cfdi_origin
            if existing and not existing.startswith('07|'):
                raise UserError(_('La factura ya tiene una relación fiscal distinta. Revisa los CFDI relacionados antes de aplicar otro anticipo.'))
            if existing:
                relation = '07|' + ','.join(sorted(set([uuid] + [value.strip() for value in existing[3:].split(',')])))
            document.l10n_mx_edi_cfdi_origin = relation
        document._check_advance_applications()
        return document


class SaleInvoiceAdvance(models.TransientModel):
    _name = 'sale.invoice.advance'
    _description = 'Elegir anticipo al facturar una venta'

    invoice_id = fields.Many2one('account.move', readonly=True)
    order_id = fields.Many2one('sale.order', readonly=True)
    division_id = fields.Many2one('sale.invoice.division', readonly=True)
    deduct_down_payments = fields.Boolean(readonly=True)
    currency_id = fields.Many2one('res.currency', compute='_compute_currency_id')
    invoice_total = fields.Monetary(readonly=True)
    source_line_ids = fields.One2many('sale.invoice.advance.line', 'wizard_id', string='Anticipos disponibles')
    choice = fields.Selection([
        ('skip', 'Continuar sin usar anticipo'),
        ('maximum', 'Usar el máximo disponible hasta cubrir la factura'),
        ('partial', 'Usar solo una parte del anticipo'),
    ], required=True, string='¿Qué deseas hacer?')
    amount = fields.Monetary(string='Importe a descontar con IVA')
    available_total = fields.Monetary(string='Anticipo disponible', compute='_compute_amounts')
    maximum = fields.Monetary(string='Máximo que puedes aplicar', compute='_compute_amounts')
    remaining = fields.Monetary(string='Total restante', compute='_compute_amounts')
    confirmed = fields.Boolean(readonly=True, copy=False)

    @api.depends('invoice_id.currency_id', 'order_id.currency_id')
    def _compute_currency_id(self):
        for wizard in self:
            wizard.currency_id = wizard.invoice_id.currency_id or wizard.order_id.currency_id

    @api.depends('source_line_ids.available', 'source_line_ids.selected', 'invoice_total', 'choice', 'amount')
    def _compute_amounts(self):
        for wizard in self:
            wizard.available_total = sum(wizard.source_line_ids.mapped('available'))
            selected_total = sum(wizard.source_line_ids.filtered('selected').mapped('available'))
            wizard.maximum = max(0, min(wizard.invoice_total, selected_total))
            applied = {'maximum': wizard.maximum, 'partial': wizard.amount}.get(wizard.choice, 0)
            wizard.remaining = wizard.invoice_total - applied

    def action_confirm(self):
        self.ensure_one()
        self.check_access('write')
        if not self.choice:
            raise UserError(_('Selecciona cómo deseas continuar con el anticipo.'))
        with self.env.cr.savepoint():
            return self._confirm_sale_invoice()

    def _confirm_sale_invoice(self):
        self.env['res.company']._with_locked_records(self)
        self.invalidate_recordset(['invoice_id', 'confirmed'])
        invoice = self.invoice_id
        if not invoice:
            invoice = self._create_requested_invoice()
            if invoice.currency_id.compare_amounts(invoice.amount_total, self.invoice_total):
                raise UserError(_('El total de la factura cambió. Vuelve a abrir el asistente para revisar el importe actualizado.'))
            self.invoice_id = invoice
        invoice.check_access('write')
        orders = invoice.invoice_line_ids.sale_line_ids.order_id
        orders.check_access('write')
        self.env['res.company']._with_locked_records(invoice)
        invoice.invalidate_recordset(['state', 'invoice_line_ids', 'amount_total'])
        self.invalidate_recordset(['confirmed'])
        if self.confirmed or invoice.state == 'posted':
            return orders.action_view_invoice(invoices=invoice)
        if (not orders or orders.filtered(lambda order: order.state != 'sale' or order.sale_cancellation_pending)
                or invoice.state != 'draft' or invoice.move_type != 'out_invoice'
                or invoice.is_advance_invoice or invoice.pos_order_ids
                or invoice.invoice_line_ids.advance_source_id
                or invoice.sale_advance_note_ids.filtered(lambda note: note.state != 'cancel')):
            raise UserError(_('La factura cambió. Revisa sus datos antes de aplicar el anticipo.'))
        if self.choice != 'skip':
            self._apply_selected_advances(invoice)
        self.confirmed = True
        if self.division_id or (not self.order_id and any(orders.mapped('divide_invoices_by_lines'))):
            return orders.action_view_invoice(invoices=invoice)
        return orders._sale_finalize_invoices(invoice)

    def _create_requested_invoice(self):
        order = self.order_id
        if not order:
            raise UserError(_('Vuelve a abrir el asistente desde el pedido de Ventas.'))
        order.check_access('write')
        if self.division_id:
            if self.division_id.order_id != order:
                raise UserError(_('La selección de líneas debe pertenecer al pedido.'))
            self.division_id._check_requested_lines()
            return self.division_id._create_selected_invoice()
        self.env['res.company']._with_locked_records(order)
        order.invalidate_recordset(['invoice_status', 'state', 'sale_cancellation_pending'])
        if order.state != 'sale' or order.sale_cancellation_pending or order.invoice_status != 'to invoice':
            raise UserError(_('El pedido cambió o sus líneas ya se facturaron. Revisa el pedido antes de continuar.'))
        order._check_sale_payment_policy()
        invoice = order.with_context(sale_auto_invoice_checkout=True)._create_invoices(final=self.deduct_down_payments)
        if len(invoice) != 1 or invoice.move_type != 'out_invoice':
            raise UserError(_('La selección debe generar una factura de cliente.'))
        return invoice

    def _apply_selected_advances(self, invoice):
        currency = invoice.currency_id
        selected = self.source_line_ids.filtered('selected').source_id
        if not selected:
            raise UserError(_('Selecciona al menos un anticipo disponible.'))
        selected.check_access('read')
        with self.env.cr.savepoint():
            selected._lock_advance_balances()
            eligible = invoice._sale_advance_sources()
            if selected - eligible:
                raise UserError(_('Al menos un anticipo seleccionado ya no tiene saldo disponible para esta factura.'))
            sources = eligible.filtered(lambda source: source in selected)
            maximum = min(invoice.amount_total, sum(sources.mapped('advance_available')))
            amount = maximum if self.choice == 'maximum' else self.amount
            if (not math.isfinite(amount) or currency.compare_amounts(amount, 0) <= 0
                    or currency.compare_amounts(amount, maximum) > 0):
                raise UserError(_('Ingresa un importe positivo que no supere el máximo aplicable.'))
            remaining = currency.round(amount)
            for source in sources:
                if currency.is_zero(remaining):
                    break
                applied = min(remaining, source.advance_available)
                self.env['account.advance.apply'].create({
                    'invoice_id': invoice.id, 'source_id': source.id,
                    'amount': applied, 'mode': 'credit_note',
                })._prepare_application(automatic_sale_note=True)
                remaining = currency.round(remaining - applied)


class SaleInvoiceAdvanceLine(models.TransientModel):
    _name = 'sale.invoice.advance.line'
    _description = 'Anticipo disponible para una factura de Ventas'

    wizard_id = fields.Many2one('sale.invoice.advance', required=True, ondelete='cascade')
    source_id = fields.Many2one('account.move', string='Factura de anticipo', required=True)
    selected = fields.Boolean(string='Usar', default=True)
    invoice_date = fields.Date(related='source_id.invoice_date', compute_sudo=False)
    currency_id = fields.Many2one(related='wizard_id.currency_id')
    available = fields.Monetary(related='source_id.advance_available', string='Saldo disponible', compute_sudo=False)


class AccountMoveSaleAdvance(models.Model):
    _inherit = 'account.move'

    def _sale_advance_sources(self):
        self.ensure_one()
        if (self.state != 'draft' or self.move_type != 'out_invoice' or self.is_advance_invoice
                or self.pos_order_ids or not self.invoice_line_ids.sale_line_ids
                or self.invoice_line_ids.advance_source_id
                or self.sale_advance_note_ids.filtered(lambda note: note.state != 'cancel')
                or self.currency_id.compare_amounts(self.amount_total, 0) <= 0):
            return self.browse()
        return self._available_sale_advances(self.company_id, self.currency_id, self.commercial_partner_id)

    def _available_sale_advances(self, company, currency, partner):
        candidates = self.search([
            ('move_type', '=', 'out_invoice'), ('state', '=', 'posted'), ('is_advance_invoice', '=', True),
            ('company_id', '=', company.id), ('currency_id', '=', currency.id),
            ('commercial_partner_id', '=', partner.id),
        ], order='invoice_date, id')
        return candidates.filtered(lambda source: currency.compare_amounts(source.advance_available, 0) > 0
                                   and (source.advance_fiscal_kind != 'fiscal' or source.l10n_mx_edi_cfdi_uuid))

    def _sale_advance_choice_action(self):
        sources = self._sale_advance_sources()
        if not sources:
            return False
        return {
            'type': 'ir.actions.act_window', 'name': _('Usar anticipo en la factura'),
            'res_model': 'sale.invoice.advance', 'view_mode': 'form', 'target': 'new',
            'context': {
                'default_invoice_id': self.id,
                'default_invoice_total': self.amount_total,
                'default_source_line_ids': [Command.create({'source_id': source.id, 'selected': True})
                                            for source in sources],
            },
        }
