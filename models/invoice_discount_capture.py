from odoo import api, fields, models

from ..utils.pricing_selection import PRICE_ORIGINS, PRICING_RULE_TYPES


class AccountMoveLine(models.Model):
    _inherit = 'account.move.line'

    # Se copian al revertir: la nota de crédito conserva el origen de la factura.
    price_origin = fields.Selection(selection=PRICE_ORIGINS, string='Origen del precio', readonly=True)
    price_origin_label = fields.Char(string='Detalle origen del precio', readonly=True)
    pricing_rule_type = fields.Selection(selection=PRICING_RULE_TYPES, string='Tipo de acuerdo', readonly=True)
    pricing_rule_origin = fields.Char(string='Origen del acuerdo', readonly=True)
    promotion_reward_id = fields.Many2one(
        'loyalty.reward', string='Promoción', readonly=True, ondelete='set null')
    # Costo al publicar, en moneda de la compañía: el margen no cambia si después cambia el costo.
    historical_cost = fields.Monetary(
        string='Costo histórico', currency_field='company_currency_id', readonly=True, copy=False)
    historical_cost_source = fields.Selection([
        ('cogs', 'Costo de venta contable'),
        ('standard', 'Costo estándar'),
        ('none', 'Sin costo'),
    ], string='Fuente del costo', readonly=True, copy=False)

    def _capture_historical_cost(self):
        for line in self:
            if line.promotion_reward_id or not line.product_id:
                line.write({'historical_cost': 0.0, 'historical_cost_source': 'none'})
                continue
            company = line.company_id
            product = line.product_id.with_company(company)
            cogs = line.move_id.line_ids.filtered(
                lambda cogs_line: cogs_line.display_type == 'cogs' and cogs_line.cogs_origin_id == line)
            if cogs:
                stock_account = product.product_tmpl_id.get_product_accounts(
                    fiscal_pos=line.move_id.fiscal_position_id)['stock_valuation']
                cost = abs(sum(cogs.filtered(lambda cogs_line: cogs_line.account_id != stock_account).mapped('balance')))
                source = 'cogs'
            else:
                unit_cost = product.uom_id._compute_price(product.standard_price, line.product_uom_id)
                cost = unit_cost * abs(line.quantity)
                source = 'standard'
            tint_line = line.sale_line_ids.filtered(
                lambda sale_line: sale_line._tint_recipe().get('doses')
                and sale_line._tint_recipe().get('base_id') == line.product_id.id)[:1]
            if tint_line:
                date = line.move_id.invoice_date or fields.Date.context_today(line)
                cost += tint_line._tint_colorant_cost(company, company.currency_id, date) * abs(line.quantity)
            line.write({'historical_cost': company.currency_id.round(cost), 'historical_cost_source': source})


class AccountMove(models.Model):
    _inherit = 'account.move'

    def _post(self, soft=True):
        posted = super()._post(soft=soft)
        invoices = posted.filtered(lambda move: move.move_type in ('out_invoice', 'out_refund'))
        invoices.sudo().invoice_line_ids.filtered(
            lambda line: line.display_type == 'product')._capture_historical_cost()
        return posted


def _price_origin_values(line):
    """Origen del precio y del acuerdo de una línea de venta o de caja para su línea de factura."""
    if line.reward_id:
        return {
            'price_origin': line.price_origin or False,
            'price_origin_label': line.price_origin_label or False,
            'pricing_rule_type': 'promo',
            'pricing_rule_origin': line.reward_id.description or False,
            'promotion_reward_id': line.reward_id.id,
        }
    return {
        'price_origin': line.price_origin or False,
        'price_origin_label': line.price_origin_label or False,
        'pricing_rule_type': line.pricing_rule_type or False,
        'pricing_rule_origin': line.pricing_rule_origin or False,
        'promotion_reward_id': False,
    }


class SaleOrderLine(models.Model):
    _inherit = 'sale.order.line'

    def _prepare_invoice_line(self, **optional_values):
        values = super()._prepare_invoice_line(**optional_values)
        if not self.display_type:
            values.update(_price_origin_values(self))
        return values


class PosOrder(models.Model):
    _inherit = 'pos.order'

    @api.model
    def _get_invoice_lines_values(self, line_values, pos_line, move_type):
        values = super()._get_invoice_lines_values(line_values, pos_line, move_type)
        if values.get('display_type') in (None, False, 'product'):
            values.update(_price_origin_values(pos_line))
        return values
