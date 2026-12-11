import json
from urllib.parse import urlencode

from odoo import fields, models, tools
from odoo.tools import SQL

from ..utils.pricing_selection import PRICE_ORIGINS, PRICING_RULE_TYPES


class InvoiceDiscountReport(models.Model):
    _name = 'invoice.discount.report'
    _description = 'Reporte de descuentos en facturas'
    _auto = False
    _order = 'invoice_date desc, id desc'
    _rec_name = 'move_name'
    _depends = {
        'account.move': [
            'name', 'state', 'move_type', 'invoice_date', 'commercial_partner_id', 'invoice_user_id',
            'invoice_currency_rate', 'advance_document',
        ],
        'account.move.line': [
            'move_id', 'company_id', 'company_currency_id', 'journal_id', 'product_id', 'product_uom_id',
            'quantity', 'price_unit', 'discount', 'balance', 'display_type', 'is_downpayment',
            'advance_source_id', 'historical_cost', 'historical_cost_source', 'price_origin',
            'price_origin_label', 'pricing_rule_type', 'pricing_rule_origin', 'promotion_reward_id',
        ],
        'product.product': ['product_tmpl_id'],
        'product.template': ['categ_id'],
    }

    move_id = fields.Many2one('account.move', string='Documento', readonly=True)
    move_name = fields.Char(string='Factura', readonly=True)
    move_type = fields.Selection([
        ('out_invoice', 'Factura'),
        ('out_refund', 'Nota de crédito'),
    ], string='Tipo', readonly=True)
    company_id = fields.Many2one('res.company', string='Compañía', readonly=True)
    currency_id = fields.Many2one('res.currency', string='Moneda', readonly=True)
    invoice_date = fields.Date(string='Fecha', readonly=True)
    journal_id = fields.Many2one('account.journal', string='Diario', readonly=True)
    partner_id = fields.Many2one('res.partner', string='Cliente', readonly=True)
    invoice_user_id = fields.Many2one('res.users', string='Vendedor', readonly=True)
    product_id = fields.Many2one('product.product', string='Producto', readonly=True)
    product_categ_id = fields.Many2one('product.category', string='Categoría', readonly=True)
    product_uom_id = fields.Many2one('uom.uom', string='Unidad de medida', readonly=True)
    quantity = fields.Float(string='Cantidad', readonly=True)
    price_unit = fields.Monetary(string='Precio unitario', readonly=True, aggregator=False)
    discount = fields.Float(string='Descuento (%)', readonly=True, aggregator='avg')
    discount_amount = fields.Monetary(string='Importe del descuento', readonly=True)
    price_subtotal = fields.Monetary(string='Subtotal', readonly=True)
    cost = fields.Monetary(string='Costo', readonly=True)
    cost_source = fields.Selection([
        ('cogs', 'Costo de venta contable'),
        ('standard', 'Costo estándar'),
        ('none', 'Sin costo'),
    ], string='Fuente del costo', readonly=True)
    margin = fields.Monetary(string='Margen', readonly=True)
    margin_percent = fields.Float(string='Margen (%)', readonly=True, aggregator=False)
    price_origin = fields.Selection(selection=PRICE_ORIGINS, string='Origen del precio', readonly=True)
    price_origin_label = fields.Char(string='Detalle origen del precio', readonly=True)
    pricing_rule_type = fields.Selection(selection=PRICING_RULE_TYPES, string='Tipo de acuerdo', readonly=True)
    pricing_rule_origin = fields.Char(string='Origen del acuerdo', readonly=True)
    promotion_reward_id = fields.Many2one('loyalty.reward', string='Promoción', readonly=True)
    is_promotion_reward = fields.Boolean(string='Recompensa de promoción', readonly=True)

    def action_open_move(self):
        self.ensure_one()
        self.check_access('read')
        self.move_id.check_access('read')
        return self.move_id.get_formview_action()

    def action_open_product(self):
        self.ensure_one()
        self.check_access('read')
        self.product_id.check_access('read')
        return self.product_id.get_formview_action()

    def action_export_excel(self):
        self.check_access('read')
        params = urlencode({
            'domain': json.dumps([('id', 'in', self.ids)]),
            'companies': json.dumps(self.env.context.get('allowed_company_ids', [])),
        })
        return {
            'type': 'ir.actions.act_url',
            'url': f'/entintados_pdv/invoice-discounts/xlsx?{params}',
            'target': 'download',
        }

    def _select(self):
        return SQL("""
            SELECT
                line.id AS id,
                line.move_id AS move_id,
                move.name AS move_name,
                move.move_type AS move_type,
                line.company_id AS company_id,
                line.company_currency_id AS currency_id,
                move.invoice_date AS invoice_date,
                line.journal_id AS journal_id,
                move.commercial_partner_id AS partner_id,
                move.invoice_user_id AS invoice_user_id,
                line.product_id AS product_id,
                template.categ_id AS product_categ_id,
                line.product_uom_id AS product_uom_id,
                line.quantity * sign.value AS quantity,
                company_price.value AS price_unit,
                line.discount AS discount,
                company_price.value * line.quantity * COALESCE(line.discount, 0) / 100.0 * sign.value
                    AS discount_amount,
                -line.balance AS price_subtotal,
                COALESCE(line.historical_cost, 0) * sign.value AS cost,
                line.historical_cost_source AS cost_source,
                -line.balance - COALESCE(line.historical_cost, 0) * sign.value AS margin,
                CASE WHEN line.balance = 0 THEN 0
                     ELSE (-line.balance - COALESCE(line.historical_cost, 0) * sign.value) / -line.balance
                END AS margin_percent,
                line.price_origin AS price_origin,
                line.price_origin_label AS price_origin_label,
                line.pricing_rule_type AS pricing_rule_type,
                line.pricing_rule_origin AS pricing_rule_origin,
                line.promotion_reward_id AS promotion_reward_id,
                line.promotion_reward_id IS NOT NULL AS is_promotion_reward
        """)

    def _from(self):
        return SQL("""
            FROM account_move_line line
            JOIN account_move move ON move.id = line.move_id
            JOIN product_product product ON product.id = line.product_id
            JOIN product_template template ON template.id = product.product_tmpl_id
            CROSS JOIN LATERAL (
                SELECT CASE WHEN move.move_type = 'out_refund' THEN -1 ELSE 1 END AS value
            ) sign
            CROSS JOIN LATERAL (
                SELECT line.price_unit / COALESCE(NULLIF(move.invoice_currency_rate, 0), 1) AS value
            ) company_price
        """)

    def _where(self):
        return SQL("""
            WHERE move.state = 'posted'
              AND move.move_type IN ('out_invoice', 'out_refund')
              AND line.display_type = 'product'
              AND line.product_id IS NOT NULL
              AND NOT COALESCE(line.is_downpayment, FALSE)
              AND line.advance_source_id IS NULL
              AND NOT COALESCE(move.advance_document, FALSE)
        """)

    def init(self):
        tools.drop_view_if_exists(self.env.cr, self._table)
        self.env.cr.execute(SQL(
            "CREATE OR REPLACE VIEW %s AS (%s %s %s)",
            SQL.identifier(self._table), self._select(), self._from(), self._where(),
        ))
