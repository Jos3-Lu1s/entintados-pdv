# -*- coding: utf-8 -*-

from odoo import api, fields, models
from odoo.tools import float_round

from ..utils.pricing_selection import PRICE_ORIGINS, PRICING_RULE_TYPES
from ..utils.tint_label import color_label, tint_label


class PosOrderLine(models.Model):
    _inherit = 'pos.order.line'

    tint_color_code = fields.Char(string='Código del color entintado', readonly=True, copy=False)
    tint_color_name = fields.Char(string='Nombre del color entintado', readonly=True, copy=False)
    tint_color_id = fields.Many2one('tint.color', string='Color del entintado', readonly=True, copy=False)
    tint_group_key = fields.Char(compute='_compute_tint_order_group')
    tint_group_name = fields.Char(string='Entintado', compute='_compute_tint_order_group')
    tint_line_role = fields.Selection([
        ('base', 'Base del entintado'), ('colorant', 'Colorante del entintado'),
        ('regular', 'Producto independiente'),
    ], string='Tipo', compute='_compute_tint_order_group')

    @api.depends('product_id', 'product_id.tint_role', 'product_id.display_name',
                 'tint_color_code', 'tint_color_name', 'tint_color_id', 'combo_line_ids', 'combo_parent_id',
                 'combo_parent_id.tint_color_code', 'combo_parent_id.tint_color_name',
                 'combo_parent_id.tint_color_id')
    def _compute_tint_order_group(self):
        for line in self:
            base = line.combo_parent_id or line
            description = base._tint_description()
            is_tint = base.product_id.tint_role == 'base' and (
                description or base.combo_line_ids.filtered(
                    lambda item: item.product_id.tint_role == 'colorant'))
            component = line != base and line.product_id.tint_role == 'colorant'
            if is_tint and (line == base or component):
                line.tint_group_key = base.uuid or str(base.id)
                line.tint_group_name = description or base.product_id.display_name
                line.tint_line_role = 'colorant' if component else 'base'
            else:
                line.tint_group_key = False
                line.tint_group_name = False
                line.tint_line_role = 'regular'

    def _tint_description(self):
        """«Base + [código] color» del entintado; vacío si la línea no es una base con color."""
        self.ensure_one()
        color = color_label(self.tint_color_code, self.tint_color_name or self.tint_color_id.name)
        if self.product_id.tint_role != 'base' or not color:
            return ''
        return tint_label(self.product_id.display_name, color)

    pricing_rule_type = fields.Selection(
        selection=PRICING_RULE_TYPES,
        string='Tipo de Acuerdo',
        default='none',
        readonly=True,
        copy=False,
    )
    pricing_rule_origin = fields.Char(
        string='Origen Acuerdo',
        readonly=True,
        copy=False,
    )
    pricing_rule_id = fields.Many2one(
        comodel_name='res.partner.discount.rule',
        string='Regla de Acuerdo',
        readonly=True,
        copy=False,
        ondelete='set null',
    )
    price_origin = fields.Selection(
        selection=PRICE_ORIGINS,
        string='Origen del precio',
        default='list',
        readonly=True,
        copy=False,
        help="Indica el mecanismo comercial que determinó el precio unitario de la partida.",
    )
    price_origin_label = fields.Char(
        string='Detalle origen del precio',
        readonly=True,
        copy=False,
    )
    original_price_unit = fields.Float(
        string='Precio original',
        min_display_digits='Product Price',
        readonly=True,
        copy=False,
        help="Precio de lista por unidad con el que la caja calculó el precio de la partida.",
    )
    promo_reward_id = fields.Many2one(
        'loyalty.reward',
        string='Promoción aplicada',
        readonly=True,
        ondelete='set null',
        copy=False,
    )

    @api.model_create_multi
    def create(self, vals_list):
        lines = super().create(vals_list)
        for line, vals in zip(lines, vals_list):
            if self._lacks_original_price(vals):
                line.original_price_unit = line._get_original_price()
        return lines

    @api.model
    def _lacks_original_price(self, vals):
        """Línea que la caja no valuó. Un 0 sí es un valor: paquete de combo, colorante o anticipo."""
        value = vals.get('original_price_unit')
        return value is None or value is False

    def _get_original_price(self):
        """Precio de lista de la línea en la moneda de la caja, con las reglas de la
        caja. Respaldo para líneas que llegan sin él; una devolución lleva el de la línea devuelta."""
        self.ensure_one()
        if self.refunded_orderline_id:
            return self.refunded_orderline_id.original_price_unit
        order = self.order_id
        company = order.company_id or self.env.company
        product = self.product_id.with_company(company)
        if (
            not product
            or product.type == 'combo'
            or product.tint_role == 'colorant'
            or self.is_reward_line
            or self._is_accounting_advance_line()
        ):
            return 0.0
        price = product.lst_price + self.price_extra
        colorants = self.combo_line_ids.filtered(lambda line: line.product_id.tint_role == 'colorant')
        if product.tint_role == 'base' and colorants and self.qty:
            # La caja guarda la cantidad del colorante en puntos, aunque se inventaríe en otra unidad.
            point = self.env.ref('entintados_pdv.uom_tint_point')
            price += sum(
                line.product_id.uom_id._compute_price(line.product_id.with_company(company).lst_price, point)
                * line.qty / self.qty
                for line in colorants
            )
        currency = order.currency_id or company.currency_id
        price = product.currency_id._convert(
            price, currency, company, order.date_order or fields.Date.today(), round=False)
        # Como la caja, que redondea el precio que cobra.
        return float_round(price, precision_digits=self.env['decimal.precision'].precision_get('Product Price'))

    def _admits_pos_line_promotion(self):
        """Línea que puede llevar una promoción por línea, como `_admits_line_promotion` de Ventas.

        El colorante se cobra en su base entintada y el producto de un combo en su paquete.
        """
        self.ensure_one()
        return not (
            self.product_id.tint_role == 'colorant'
            or self.combo_parent_id
            or self.reward_id
            or self.pricing_rule_type == 'fixed_price'
            or self._is_accounting_advance_line()
        )

    @api.model
    def _load_pos_data_fields(self, config):
        params = super()._load_pos_data_fields(config)
        params += [
            'pricing_rule_type',
            'pricing_rule_origin',
            'pricing_rule_id',
            'tint_color_code',
            'tint_color_name',
            'tint_color_id',
            'price_origin',
            'price_origin_label',
            'original_price_unit',
            'promo_reward_id',
        ]
        return params
