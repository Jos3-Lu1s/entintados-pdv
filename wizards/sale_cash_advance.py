import math

from odoo import Command, api, fields, models, _
from odoo.exceptions import UserError


ADVANCE_PAYMENT_CODES = ('01', '02', '03', '04', '28')


class SaleAdvancePaymentInv(models.TransientModel):
    _inherit = 'sale.advance.payment.inv'

    def create_invoices(self):
        self.ensure_one()
        if self.advance_payment_method == 'delivered':
            return self.sale_order_ids.action_generate_validated_invoice(
                deduct_down_payments=self.deduct_down_payments)
        return super().create_invoices()

    def _prepare_down_payment_invoice_values(self, order, so_lines):
        values = super()._prepare_down_payment_invoice_values(order, so_lines)
        if order.l10n_mx_edi_payment_policy == 'PPD' or order.company_id.advance_risk_enabled:
            values.update(l10n_mx_edi_payment_policy='PUE', invoice_payment_term_id=False)
        return values


class SaleCashAdvance(models.TransientModel):
    _name = 'sale.cash.advance'
    _description = 'Anticipo de cliente desde Ventas'

    order_id = fields.Many2one('sale.order', readonly=True)
    partner_id = fields.Many2one('res.partner', string='Cliente')
    company_id = fields.Many2one('res.company', string='Compañía', required=True,
                                 default=lambda self: self.env.company)
    currency_id = fields.Many2one('res.currency', string='Moneda', required=True,
                                  default=lambda self: self.env.company.currency_id)
    amount = fields.Monetary(string='Importe total con IVA incluido', required=True)
    payment_method_id = fields.Many2one(
        'l10n_mx_edi.payment.method', string='Forma de pago',
        domain=[('code', 'in', ADVANCE_PAYMENT_CODES)],
    )
    invoice_id = fields.Many2one('account.move', readonly=True, copy=False)

    @api.onchange('company_id')
    def _onchange_company_id(self):
        self.currency_id = self.company_id.currency_id

    def action_create_invoice(self):
        self.ensure_one()
        self.check_access('write')
        created = False
        with self.env.cr.savepoint():
            self.env['res.company']._with_locked_records(self)
            self.invalidate_recordset()
            invoice = self.invoice_id
            if not invoice:
                payment_method = self.payment_method_id
                if payment_method.code not in ADVANCE_PAYMENT_CODES:
                    raise UserError(_('Selecciona una forma de pago para el anticipo.'))
                invoice = self._create_advance_invoice()
                journal, method, account = self._advance_payment_configuration(invoice, payment_method.code)
                invoice.action_post()
                if invoice.state != 'posted':
                    raise UserError(_('No fue posible contabilizar la factura de anticipo.'))
                self._register_advance_payment(invoice, journal, method, account)
                self.invoice_id = invoice
                created = True
            invoice.check_access('read')
        # Native CFDI stamping can commit the transaction before contacting the PAC.
        if created and invoice.country_code == 'MX' and invoice.l10n_mx_edi_cfdi_state != 'sent':
            invoice._l10n_mx_edi_cfdi_invoice_try_send()
        return invoice._action_open_moves(invoice, _('Factura de anticipo'))

    def _advance_payment_configuration(self, invoice, code):
        company = invoice.company_id
        journal_type = 'cash' if code == '01' else 'bank'
        # Read the existing checkout configuration without widening accounting access.
        pos_methods = self.env['pos.payment.method'].sudo().with_company(company).search([
            ('company_id', '=', company.id), ('journal_id.type', '=', journal_type),
            ('journal_id.company_id', '=', company.id),
            ('journal_id.active', '=', True), '|', ('journal_id.currency_id', '=', False),
            ('journal_id.currency_id', '=', invoice.currency_id.id),
        ]).filtered(lambda method: method.l10n_mx_edi_payment_method_id.code == code
                   or (code == '01' and not method.l10n_mx_edi_payment_method_id))
        configurations = {
            (method.journal_id.id, method.outstanding_account_id.id if code != '01' else False)
            for method in pos_methods
        }
        if len(configurations) > 1 or (not configurations and code != '01'):
            raise UserError(_('Configura un solo diario de cobro para esta forma de pago en la sucursal.'))
        if configurations:
            journal_id, account_id = configurations.pop()
            journal = invoice.env['account.journal'].browse(journal_id)
            account = invoice.env['account.account'].browse(account_id)
        else:
            journal = self.env['sale.order']._sale_cash_journal(invoice)
            account = invoice.env['account.account']
        journal.check_access('read')
        method = journal.inbound_payment_method_line_ids.filtered(lambda line: line.code == 'manual')[:1]
        account = account or method.payment_account_id
        if not account and code == '01':
            account = journal.default_account_id
        if (not method or not account or not account.active or company not in account.company_ids
                or account.account_type not in ('asset_current', 'asset_cash')
                or (code != '01' and not account.reconcile)):
            raise UserError(_('Revisa el método de cobro manual y la cuenta de cobros del diario %s.', journal.display_name))
        return journal, method, account

    def _register_advance_payment(self, invoice, journal, method, account):
        receivable = invoice.line_ids.filtered(lambda line: line.account_type == 'asset_receivable' and not line.reconciled)
        if len(receivable.account_id) != 1 or invoice.amount_residual <= 0:
            raise UserError(_('No se pudo identificar el saldo por cobrar del anticipo.'))
        payment = invoice.env['account.payment'].with_company(invoice.company_id).create({
            'payment_type': 'inbound', 'partner_type': 'customer',
            'partner_id': invoice.commercial_partner_id.id, 'company_id': invoice.company_id.id,
            'currency_id': invoice.currency_id.id, 'amount': invoice.amount_residual,
            'date': invoice.invoice_date, 'journal_id': journal.id, 'payment_method_line_id': method.id,
            'destination_account_id': receivable.account_id.id, 'force_outstanding_account_id': account.id,
            'l10n_mx_edi_payment_method_id': invoice.l10n_mx_edi_payment_method_id.id,
            'memo': _('Cobro de anticipo: %s', invoice.name),
        })
        payment.action_post()
        counterpart = payment.move_id.line_ids.filtered(lambda line: line.account_id == receivable.account_id and not line.reconciled)
        (receivable | counterpart).reconcile()
        if not invoice.currency_id.is_zero(invoice.amount_residual):
            raise UserError(_('No se pudo conciliar completamente el cobro del anticipo.'))

    def _create_advance_invoice(self):
        order = self.order_id
        if order:
            order.check_access('read')
        partner = self.partner_id or order.partner_invoice_id or order.partner_id
        company = order.company_id or self.company_id
        currency = order.currency_id or self.currency_id
        if (not partner or company not in self.env.companies or not math.isfinite(self.amount)
                or currency.compare_amounts(self.amount, 0) <= 0):
            raise UserError(_('Selecciona un cliente, una compañía habilitada y un importe mayor a cero.'))
        partner.check_access('read')
        product = company.advance_product_id.with_company(company)
        if not company.advance_risk_enabled or not product or not company.downpayment_account_id:
            raise UserError(_('Configura el producto y la cuenta de anticipos de clientes en esta sucursal.'))
        fiscal_position = self.env['account.fiscal.position'].with_company(company)._get_fiscal_position(partner)
        taxes = product.taxes_id.filtered(lambda tax: tax.company_id == company)
        taxes = fiscal_position.map_tax(taxes)
        total = currency.round(self.amount)
        tax_details = taxes._get_tax_details(
            total, 1, product=product, product_uom=product.uom_id,
            rounding_method='round_globally', special_mode='total_included',
        )
        price_unit = tax_details['total_excluded'] + sum(
            detail['tax_amount'] for detail in tax_details['taxes_data']
            if detail['tax'].price_include
        )
        invoice = self.env['account.move'].with_company(company).create({
            'move_type': 'out_invoice', 'company_id': company.id,
            'partner_id': partner.id, 'currency_id': currency.id,
            'invoice_date': fields.Date.context_today(self),
            'fiscal_position_id': fiscal_position.id,
            'advance_document': True, 'invoice_payment_term_id': False,
            'l10n_mx_edi_payment_policy': 'PUE',
            'l10n_mx_edi_payment_method_id': self.payment_method_id.id,
            'invoice_line_ids': [Command.create({
                'product_id': product.id, 'quantity': 1, 'price_unit': price_unit,
                'account_id': fiscal_position.map_account(company.downpayment_account_id).id,
                'tax_ids': [Command.set(taxes.ids)],
            })],
        })
        if currency.compare_amounts(invoice.amount_total, total):
            raise UserError(_('El total con IVA no coincide con el importe capturado. Revisa los impuestos del producto de anticipo.'))
        return invoice
