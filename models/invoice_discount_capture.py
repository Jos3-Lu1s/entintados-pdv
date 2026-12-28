from odoo import _, api, fields, models
from odoo.exceptions import UserError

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
    # Precio de lista por unidad de la línea, en su UdM y la moneda de la factura. Llega de la venta o
    # del ticket; una línea capturada en la factura lo toma al publicar. Se copian al revertir: la
    # nota de crédito conserva el de la factura.
    original_price_unit = fields.Float(string='Precio original', min_display_digits='Product Price', readonly=True)
    # Distingue un original de 0 (colorante, paquete de combo) de una línea que aún no lo captura.
    original_price_captured = fields.Boolean(string='Precio original capturado', readonly=True)
    # Costo al publicar, en moneda de la compañía: el margen no cambia si después cambia el costo.
    # Lleva el signo de la cantidad: una línea negativa resta su costo igual que su importe.
    historical_cost = fields.Monetary(
        string='Costo histórico', currency_field='company_currency_id', readonly=True, copy=False)
    historical_cost_source = fields.Selection([
        ('cogs', 'Costo de venta contable'),
        ('standard', 'Costo estándar'),
        ('none', 'Sin costo'),
    ], string='Fuente del costo', readonly=True, copy=False)
    # Rebaja de la línea sin impuestos, en moneda de la compañía y con el signo de la cantidad: se puede
    # sumar al subtotal aunque el precio lleve el impuesto incluido.
    discount_untaxed = fields.Monetary(
        string='Descuento sin impuestos', currency_field='company_currency_id', readonly=True, copy=False)
    # Se copian al revertir: la nota de crédito reparte el entintado igual que la factura.
    tint_part = fields.Selection([
        ('base', 'Base'),
        ('colorant', 'Colorante'),
    ], string='Parte del entintado', readonly=True)
    tint_name = fields.Char(string='Entintado', readonly=True)
    tint_color_id = fields.Many2one(
        'tint.color', string='Color del entintado', readonly=True, ondelete='set null')
    # Código al facturar: no cambia aunque después cambie el del catálogo.
    tint_color_code = fields.Char(string='Código del color', readonly=True)
    # Colorantes de un entintado de Ventas por unidad de la línea: producto, UdM, cantidad,
    # participación en el importe y costo.
    tint_colorant_breakdown = fields.Json(string='Desglose de colorantes', readonly=True)

    def write(self, vals):
        if 'product_id' in vals and self.filtered(
                lambda line: line.tint_part and line.move_id.move_type in ('out_invoice', 'out_refund')
                and line.product_id.id != (vals['product_id'] or False)):
            raise UserError(_(
                'No se puede cambiar el producto de un entintado. Elimina la línea y agrégalo de nuevo '
                'desde la venta o el Punto de Venta.'))
        previous = {}
        if vals.keys() & {'product_id', 'product_uom_id'} and 'original_price_captured' not in vals:
            previous = {line: (line.product_id, line.product_uom_id)
                        for line in self if line.original_price_captured}
        res = super().write(vals)
        changed = self.filtered(
            lambda line: line in previous and previous[line] != (line.product_id, line.product_uom_id))
        if changed:
            changed.write({'original_price_captured': False})
        return res

    def _capture_original_price(self):
        for line in self:
            if line._has_no_list_price():
                price = 0.0
            elif line.original_price_captured:
                continue
            else:
                move = line.move_id
                price = line.product_id.with_company(line.company_id)._get_tax_included_unit_price(
                    line.company_id, move.currency_id, move.invoice_date or move.date, 'sale',
                    product_uom=line.product_uom_id, fiscal_position=move.fiscal_position_id)
            line.write({'original_price_unit': price, 'original_price_captured': True})

    def _capture_discount_untaxed(self):
        for line in self:
            origin = line._get_returned_line() or line
            sold = line.price_unit * (1 - line.discount / 100)
            amount = 0.0
            if origin.original_price_unit:
                amount = line._get_untaxed_total(origin.original_price_unit) - line._get_untaxed_total(sold)
            elif sold < 0 and origin.promotion_reward_id and (
                    origin.promotion_reward_id.program_id.program_type not in ('gift_card', 'ewallet')):
                # Recompensa en su propia línea negativa: rebaja su importe.
                amount = -line._get_untaxed_total(sold)
            line.discount_untaxed = line.company_id.currency_id.round(
                amount / (line.move_id.invoice_currency_rate or 1.0))

    def _get_untaxed_total(self, price_unit):
        """Importe sin impuestos y sin redondear de la línea con otro precio, en moneda de la factura."""
        self.ensure_one()
        tax_model = self.env['account.tax']
        base_line = tax_model._prepare_base_line_for_taxes_computation(self, price_unit=price_unit, discount=0.0)
        tax_model._add_tax_details_in_base_line(base_line, self.company_id, rounding_method='round_globally')
        return base_line['tax_details']['raw_total_excluded_currency']

    def _has_no_list_price(self):
        """Líneas sin precio de lista propio: sin producto, anticipos, el colorante del PDV (va en su
        base), el paquete de un combo de Ventas (va en sus productos) y «Reajuste», que devuelve un
        importe y copia los valores de la línea original."""
        self.ensure_one()
        return bool(
            not self.product_id
            or self.product_id == self.move_id._reajuste_product()
            or self.is_downpayment
            or self.product_id.is_accounting_advance
            or self.advance_source_id
            or self.tint_part == 'colorant'
            or (self.product_id.type == 'combo' and self.sale_line_ids)
        )

    def _capture_historical_cost(self):
        for line in self:
            # El producto de descuento de una recompensa no tiene costo; el producto de regalo sí.
            reward_product = line.promotion_reward_id.discount_line_product_id
            if not line.product_id or line.product_id == reward_product:
                line.write({'historical_cost': 0.0, 'historical_cost_source': 'none'})
                continue
            company = line.company_id
            if returned_line := line._get_returned_line():
                unit_cost = returned_line.product_uom_id._compute_price(
                    returned_line.historical_cost / returned_line.quantity, line.product_uom_id)
                line.write({
                    'historical_cost': company.currency_id.round(unit_cost * line.quantity),
                    'historical_cost_source': returned_line.historical_cost_source,
                })
                continue
            product = line.product_id.with_company(company)
            cogs = line.move_id.line_ids.filtered(
                lambda cogs_line: cogs_line.display_type == 'cogs' and cogs_line.cogs_origin_id == line)
            if cogs:
                stock_account = product.product_tmpl_id.get_product_accounts(
                    fiscal_pos=line.move_id.fiscal_position_id)['stock_valuation']
                balance = sum(cogs.filtered(lambda cogs_line: cogs_line.account_id != stock_account).mapped('balance'))
                cost = -balance if line.move_id.move_type == 'out_refund' else balance
                source = 'cogs'
            elif reversed_line := line._get_reversed_cost_line():
                unit_cost = reversed_line.product_uom_id._compute_price(
                    reversed_line.historical_cost / reversed_line.quantity - reversed_line._get_colorants_unit_cost(),
                    line.product_uom_id)
                cost = unit_cost * line.quantity
                source = reversed_line.historical_cost_source
            else:
                unit_cost = product.uom_id._compute_price(product.standard_price, line.product_uom_id)
                cost = unit_cost * line.quantity
                source = 'standard'
            line._capture_tint_breakdown()
            cost += line._get_colorants_unit_cost() * line.quantity
            line.write({'historical_cost': company.currency_id.round(cost), 'historical_cost_source': source})

    def _get_colorants_unit_cost(self):
        self.ensure_one()
        return sum(colorant['unit_cost'] for colorant in self.tint_colorant_breakdown or [])

    def _get_returned_line(self):
        """Línea facturada cuya mercancía regresó con la devolución de almacén de la nota. Sale con un
        producto genérico sin costo: el de la mercancía está en la línea original. Un ajuste financiero
        también apunta a una línea, pero no devuelve mercancía."""
        self.ensure_one()
        if not self.move_id.stock_return_picking_id:
            return self.browse()
        return self.stock_return_source_line_id.filtered(lambda line: line.historical_cost_source and line.quantity)

    def _is_reversal_line(self):
        self.ensure_one()
        return self.move_id.move_type == 'out_refund' and bool(self.move_id.reversed_entry_id)

    def _get_reversed_cost_line(self):
        """Línea de la factura revertida con el mismo producto: la nota de crédito devuelve el costo que
        tuvo la venta, no el de hoy."""
        self.ensure_one()
        if not self._is_reversal_line():
            return self.browse()
        return self.move_id.reversed_entry_id.invoice_line_ids.filtered(
            lambda line: line.product_id == self.product_id and line.historical_cost_source and line.quantity)[:1]

    def _capture_tint_breakdown(self):
        """Reparte el entintado de Ventas de la línea entre su base y sus colorantes.

        La participación de cada colorante sale del precio de lista guardado en la receta. Una nota
        de crédito por reversión conserva el desglose copiado de su factura, con sus costos.
        """
        self.ensure_one()
        if self.tint_colorant_breakdown and self._is_reversal_line():
            return
        tint_line = self.sale_line_ids.filtered(
            lambda sale_line: sale_line._tint_recipe().get('doses')
            and sale_line._tint_recipe().get('base_id') == self.product_id.id)[:1]
        if not tint_line:
            return
        company = self.company_id
        recipe = tint_line._tint_recipe()
        colorants = tint_line._tint_colorant_breakdown(company)
        point = self.env.ref('entintados_pdv.uom_tint_point')

        def current_list_weight(colorant):
            product = colorant['product'].with_company(company)
            return product.uom_id._compute_price(product.lst_price, point) * colorant['points']

        if 'base_list_price' in recipe:
            base_weight = recipe['base_list_price'] or 0.0
            doses = recipe['doses']
            relative = [(dose.get('unit_price') or 0.0) * dose['points'] for dose in doses]
            if not any(relative):
                relative = [current_list_weight(colorant) for colorant in colorants]
            if not any(relative):
                relative = [colorant['points'] for colorant in colorants]
            relative_total = sum(relative)
            colorants_total = recipe.get('colorants_list_price') or 0.0
            weights = [colorants_total * weight / relative_total if relative_total else 0.0
                       for weight in relative]
        else:
            base_weight = self.product_id.with_company(company).lst_price
            weights = [current_list_weight(colorant) for colorant in colorants]
        total = base_weight + sum(weights)
        # Unidades de la venta por unidad de la factura: la receta va por envase de la venta.
        factor = self.product_uom_id._compute_quantity(1.0, tint_line.product_uom_id, round=False)
        self.tint_colorant_breakdown = [{
            'sequence': index,
            'product_id': colorant['product'].id,
            'uom_id': colorant['uom'].id,
            'quantity_per_unit': colorant['quantity'] * factor,
            'price_share': weight / total if total > 0 else 0.0,
            'unit_cost': colorant['cost'] * factor,
        } for index, (colorant, weight) in enumerate(zip(colorants, weights), start=1)]


class AccountMove(models.Model):
    _inherit = 'account.move'

    def write(self, vals):
        previous = {move: move.currency_id for move in self} if 'currency_id' in vals else {}
        res = super().write(vals)
        changed = self.filtered(lambda move: move in previous and previous[move] != move.currency_id)
        lines = changed.invoice_line_ids.filtered('original_price_captured')
        if lines:
            lines.write({'original_price_captured': False})
        return res

    def _post(self, soft=True):
        posted = super()._post(soft=soft)
        invoices = posted.filtered(lambda move: move.move_type in ('out_invoice', 'out_refund'))
        lines = invoices.sudo().invoice_line_ids.filtered(lambda line: line.display_type == 'product')
        lines._capture_historical_cost()
        lines._capture_original_price()
        lines._capture_discount_untaxed()
        return posted


def _price_origin_values(line):
    """Precio original, origen del precio y del acuerdo de una línea de venta o de caja para su línea
    de factura."""
    original = {'original_price_unit': line.original_price_unit, 'original_price_captured': True}
    if line.reward_id:
        return {
            **original,
            'price_origin': line.price_origin or False,
            'price_origin_label': line.price_origin_label or False,
            'pricing_rule_type': 'promo',
            'pricing_rule_origin': line.reward_id.description or False,
            'promotion_reward_id': line.reward_id.id,
        }
    return {
        **original,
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
            recipe = self._tint_recipe()
            if recipe.get('doses') and recipe.get('base_id') == self.product_id.id:
                values.update(
                    tint_part='base',
                    tint_name=self.order_id._tint_base_description(recipe, separator=' '),
                    tint_color_id=self.env['tint.color'].browse(recipe.get('color_id') or []).exists().id,
                    tint_color_code=recipe.get('color_code') or False,
                )
        return values


class PosOrder(models.Model):
    _inherit = 'pos.order'

    @api.model
    def _get_invoice_lines_values(self, line_values, pos_line, move_type):
        values = super()._get_invoice_lines_values(line_values, pos_line, move_type)
        if values.get('display_type') in (None, False, 'product'):
            values.update(_price_origin_values(pos_line))
            tint_part = pos_line.tint_line_role if pos_line.tint_line_role in ('base', 'colorant') else False
            is_base = tint_part == 'base'
            values.update(
                tint_part=tint_part,
                tint_name=pos_line.tint_group_name if tint_part else False,
                tint_color_id=pos_line.tint_color_id.id if is_base else False,
                tint_color_code=pos_line.tint_color_code if is_base else False,
            )
        return values
