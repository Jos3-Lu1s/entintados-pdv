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
            'invoice_currency_rate', 'advance_document', 'stock_return_picking_id',
        ],
        'account.move.line': [
            'move_id', 'company_id', 'company_currency_id', 'journal_id', 'product_id', 'product_uom_id',
            'quantity', 'price_unit', 'discount', 'balance', 'display_type', 'is_downpayment',
            'advance_source_id', 'historical_cost', 'historical_cost_source', 'price_origin',
            'price_origin_label', 'pricing_rule_type', 'pricing_rule_origin', 'promotion_reward_id',
            'tint_part', 'tint_name', 'tint_colorant_breakdown', 'original_price_unit',
            'stock_return_source_line_id', 'discount_untaxed',
        ],
        'loyalty.reward': ['program_id'],
        'loyalty.program': ['program_type'],
        'product.product': ['product_tmpl_id'],
        'product.template': ['categ_id'],
    }

    move_id = fields.Many2one('account.move', string='Documento', readonly=True)
    move_line_id = fields.Many2one('account.move.line', string='Línea de factura', readonly=True)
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
    # Sin total: las filas mezclan unidades de medida (envases, piezas, puntos de colorante).
    quantity = fields.Float(string='Cantidad', readonly=True, aggregator=False)
    # Precios por unidad con todos sus decimales, como en la venta y la factura: un importe en moneda
    # los mostraría redondeados.
    price_original = fields.Float(
        string='Precio original', min_display_digits='Product Price', readonly=True, aggregator=False,
        help="Precio de lista por unidad al momento de la venta.")
    price_sold = fields.Float(
        string='Precio vendido', min_display_digits='Product Price', readonly=True, aggregator=False,
        help="Precio por unidad ya rebajado: incluye tarifa, precio fijo, acuerdo, promoción y descuento manual.")
    discount = fields.Float(
        string='Descuento (%)', readonly=True, aggregator='avg',
        help="Lo que bajó el precio vendido respecto al original. Negativo si se vendió más caro. "
             "Al agrupar: descuento entre importe original, sin impuestos.")
    discount_amount = fields.Monetary(
        string='Importe del descuento', readonly=True,
        help="Diferencia entre el precio original y el vendido por la cantidad. Lleva impuestos si el precio los incluye.")
    original_subtotal = fields.Monetary(
        string='Importe original sin impuestos', readonly=True,
        help="Lo que se habría vendido a precio original: subtotal más descuento sin impuestos.")
    discount_untaxed = fields.Monetary(
        string='Descuento sin impuestos', readonly=True,
        help="Lo que se rebajó respecto al precio original, comparable con el subtotal.")
    price_subtotal = fields.Monetary(string='Subtotal', readonly=True)
    cost = fields.Monetary(string='Costo', readonly=True)
    cost_source = fields.Selection([
        ('cogs', 'Costo de venta contable'),
        ('standard', 'Costo estándar'),
        ('none', 'Sin costo'),
    ], string='Fuente del costo', readonly=True)
    margin = fields.Monetary(string='Margen', readonly=True)
    margin_percent = fields.Float(
        string='Margen (%)', readonly=True, aggregator='avg',
        help="Margen entre subtotal, también al agrupar.")
    price_origin = fields.Selection(selection=PRICE_ORIGINS, string='Origen del precio', readonly=True)
    price_origin_label = fields.Char(string='Detalle origen del precio', readonly=True)
    pricing_rule_type = fields.Selection(selection=PRICING_RULE_TYPES, string='Tipo de acuerdo', readonly=True)
    pricing_rule_origin = fields.Char(string='Origen del acuerdo', readonly=True)
    promotion_reward_id = fields.Many2one('loyalty.reward', string='Promoción', readonly=True)
    is_promotion_reward = fields.Boolean(string='Recompensa de promoción', readonly=True)
    tint_part = fields.Selection([
        ('base', 'Base'),
        ('colorant', 'Colorante'),
        ('product', 'Producto'),
    ], string='Parte', readonly=True)
    tint_name = fields.Char(string='Entintado', readonly=True)
    is_tint = fields.Boolean(string='Es entintado', readonly=True)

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

    def _read_group_select(self, aggregate_spec, query):
        # Un promedio simple daría el mismo peso a una venta de un peso que a una de diez mil: los
        # porcentajes de un grupo salen de sus importes.
        if aggregate_spec == 'discount:avg':
            return SQL(
                "COALESCE(ROUND((SUM(%s) / NULLIF(SUM(%s), 0) * 100)::numeric, 2), 0)",
                self._field_to_sql(self._table, 'discount_untaxed', query),
                self._field_to_sql(self._table, 'original_subtotal', query),
            )
        if aggregate_spec == 'margin_percent:avg':
            return SQL(
                "COALESCE(SUM(%s) / NULLIF(SUM(%s), 0), 0)",
                self._field_to_sql(self._table, 'margin', query),
                self._field_to_sql(self._table, 'price_subtotal', query),
            )
        return super()._read_group_select(aggregate_spec, query)

    def _select(self):
        # Cada línea de factura da una fila con su parte (toda la línea si no es un entintado
        # desglosado) y una fila por colorante de su desglose; la suma de las filas es la línea.
        # `origin` es la línea que describe lo vendido: ella misma o, si devuelve mercancía, la devuelta.
        return SQL("""
            SELECT
                line.id::bigint * 1000 + part.position AS id,
                line.id AS move_line_id,
                line.move_id AS move_id,
                move.name AS move_name,
                move.move_type AS move_type,
                line.company_id AS company_id,
                line.company_currency_id AS currency_id,
                move.invoice_date AS invoice_date,
                line.journal_id AS journal_id,
                move.commercial_partner_id AS partner_id,
                move.invoice_user_id AS invoice_user_id,
                part.product_id AS product_id,
                template.categ_id AS product_categ_id,
                part.uom_id AS product_uom_id,
                part.quantity * sign.value AS quantity,
                price.original / rate.value * part.price_factor AS price_original,
                price.sold / rate.value * part.price_factor AS price_sold,
                CASE WHEN price.original = 0 THEN 0
                     ELSE ROUND((price.original - price.sold) / price.original * 100, 2)
                END AS discount,
                unit_discount.value / rate.value * line.quantity * sign.value * part.share AS discount_amount,
                CASE WHEN price.original = 0 THEN 0
                     ELSE (COALESCE(line.discount_untaxed, 0) * sign.value - line.balance) * part.share
                END AS original_subtotal,
                COALESCE(line.discount_untaxed, 0) * sign.value * part.share AS discount_untaxed,
                -line.balance * part.share AS price_subtotal,
                part.cost * sign.value AS cost,
                part.cost_source AS cost_source,
                -line.balance * part.share - part.cost * sign.value AS margin,
                CASE WHEN line.balance * part.share = 0 THEN 0
                     ELSE (-line.balance * part.share - part.cost * sign.value) / (-line.balance * part.share)
                END AS margin_percent,
                origin.price_origin AS price_origin,
                origin.price_origin_label AS price_origin_label,
                origin.pricing_rule_type AS pricing_rule_type,
                origin.pricing_rule_origin AS pricing_rule_origin,
                origin.promotion_reward_id AS promotion_reward_id,
                origin.promotion_reward_id IS NOT NULL AS is_promotion_reward,
                COALESCE(part.tint_part, 'product') AS tint_part,
                origin.tint_name AS tint_name,
                origin.tint_part IS NOT NULL AS is_tint
        """)

    def _from(self):
        return SQL("""
            FROM account_move_line line
            JOIN account_move move ON move.id = line.move_id
            -- La nota de una devolución de mercancía lleva un producto genérico: el producto, el
            -- acuerdo y el precio original están en la línea devuelta.
            JOIN account_move_line origin ON origin.id = CASE
                WHEN move.stock_return_picking_id IS NOT NULL
                THEN COALESCE(line.stock_return_source_line_id, line.id) ELSE line.id END
            CROSS JOIN LATERAL (
                SELECT CASE WHEN move.move_type = 'out_refund' THEN -1 ELSE 1 END AS value
            ) sign
            CROSS JOIN LATERAL (
                SELECT COALESCE(NULLIF(move.invoice_currency_rate, 0), 1) AS value
            ) rate
            CROSS JOIN LATERAL (
                SELECT COALESCE(origin.original_price_unit, 0)::numeric AS original,
                       (line.price_unit * (1 - COALESCE(line.discount, 0) / 100.0))::numeric AS sold
            ) price
            LEFT JOIN loyalty_reward reward ON reward.id = origin.promotion_reward_id
            LEFT JOIN loyalty_program program ON program.id = reward.program_id
            CROSS JOIN LATERAL (
                -- Sin precio original no hay con qué comparar, salvo la recompensa que se factura en su
                -- propia línea negativa: rebaja su importe. Tarjeta de regalo y eWallet son pagos.
                SELECT CASE WHEN price.original <> 0 THEN price.original - price.sold
                            WHEN reward.id IS NOT NULL AND price.sold < 0
                                 AND program.program_type NOT IN ('gift_card', 'ewallet') THEN -price.sold
                            ELSE 0
                       END AS value
            ) unit_discount
            CROSS JOIN LATERAL (
                SELECT CASE WHEN jsonb_typeof(origin.tint_colorant_breakdown) = 'array'
                            THEN origin.tint_colorant_breakdown ELSE '[]'::jsonb END AS items
            ) breakdown
            CROSS JOIN LATERAL (
                SELECT COALESCE(SUM((item->>'price_share')::numeric), 0) AS share,
                       COALESCE(SUM((item->>'unit_cost')::numeric), 0) AS unit_cost
                FROM jsonb_array_elements(breakdown.items) item
            ) colorants
            CROSS JOIN LATERAL (
                SELECT 0 AS position,
                       origin.product_id AS product_id,
                       line.product_uom_id AS uom_id,
                       line.quantity AS quantity,
                       1 - colorants.share AS share,
                       1 - colorants.share AS price_factor,
                       COALESCE(line.historical_cost, 0) - colorants.unit_cost * line.quantity AS cost,
                       line.historical_cost_source AS cost_source,
                       origin.tint_part AS tint_part
                UNION ALL
                SELECT (item->>'sequence')::int,
                       (item->>'product_id')::int,
                       (item->>'uom_id')::int,
                       (item->>'quantity_per_unit')::numeric * line.quantity,
                       (item->>'price_share')::numeric,
                       CASE WHEN (item->>'quantity_per_unit')::numeric = 0 THEN 0
                            ELSE (item->>'price_share')::numeric / (item->>'quantity_per_unit')::numeric
                       END,
                       (item->>'unit_cost')::numeric * line.quantity,
                       'standard',
                       'colorant'
                FROM jsonb_array_elements(breakdown.items) item
            ) part
            JOIN product_product product ON product.id = part.product_id
            JOIN product_template template ON template.id = product.product_tmpl_id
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
