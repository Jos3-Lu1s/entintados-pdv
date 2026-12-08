from odoo import _, api, fields, models
from odoo.exceptions import ValidationError

SCHEME_APPLIED_ON = '3_esquema'
TINT_APPLIED_ON = '4_entintado'
# Tipos que se guardan como regla global, sin producto, variante ni categoría.
GLOBAL_APPLIED_ON = (SCHEME_APPLIED_ON, TINT_APPLIED_ON)


class ProductPricelistItem(models.Model):
    _inherit = 'product.pricelist.item'

    display_applied_on = fields.Selection(
        selection_add=[(SCHEME_APPLIED_ON, 'Esquema'), (TINT_APPLIED_ON, 'Entintado')],
        ondelete={SCHEME_APPLIED_ON: 'set default', TINT_APPLIED_ON: 'set default'},
    )

    esquema_id = fields.Many2one(
        'tint.schema',
        string='Esquema',
        ondelete='restrict',
    )

    linea_id = fields.Many2one(
        'lines.product',
        string='Línea',
        ondelete='restrict',
    )

    tint_base_product_id = fields.Many2one(
        'product.product',
        string='Producto base',
        ondelete='restrict',
        domain="[('tint_role', '=', 'base')]",
    )

    tint_color_id = fields.Many2one(
        'tint.color',
        string='Color',
        ondelete='restrict',
    )

    # Solo para el dominio del color en la vista.
    tint_base_product_type_id = fields.Many2one(related='tint_base_product_id.tint_base_type_id')

    @api.onchange('display_applied_on')
    def _onchange_applied_on_esquema(self):
        for item in self:
            if item.display_applied_on != TINT_APPLIED_ON:
                item.update({'tint_base_product_id': False, 'tint_color_id': False})
            if item.display_applied_on != SCHEME_APPLIED_ON:
                item.update({'esquema_id': False, 'linea_id': False})
            if item.display_applied_on not in GLOBAL_APPLIED_ON:
                continue
            # El producto o la categoría de antes quedarían ocultos y la búsqueda
            # de reglas del core descartaría la regla para el resto del esquema.
            item.update({
                'applied_on': '3_global',
                'product_tmpl_id': False,
                'product_id': False,
                'categ_id': False,
            })

    @api.onchange('esquema_id')
    def _onchange_esquema_id(self):
        for record in self:
            if record.linea_id and record.linea_id.scheme != record.esquema_id:
                record.linea_id = False

    @api.onchange('tint_base_product_id')
    def _onchange_tint_base_product_id(self):
        for item in self.filtered(lambda rule: rule.tint_base_product_id and rule.tint_color_id):
            if not item._tint_color_fits_base():
                item.tint_color_id = False

    def _tint_color_fits_base(self):
        """El color de la regla tiene fórmula vigente para el tipo de base del producto base."""
        self.ensure_one()
        base, color = self.tint_base_product_id, self.tint_color_id
        return bool(
            base.tint_role == 'base' and color.active and color.has_formula
            and base.tint_base_type_id in color.base_type_ids
        )

    @api.onchange('display_applied_on', 'esquema_id', 'linea_id', 'tint_base_product_id', 'tint_color_id')
    def _compute_name(self):
        super()._compute_name()
        for record in self:
            if record.display_applied_on == TINT_APPLIED_ON:
                targets = [target.display_name for target in (record.tint_base_product_id, record.tint_color_id)
                           if target]
                record.name = _('Entintado: %s', ' + '.join(targets) if targets else _('Todos'))
            elif record.display_applied_on != SCHEME_APPLIED_ON:
                continue
            elif not record.esquema_id:
                record.name = "Sin Esquema"
            elif not record.linea_id:
                record.name = f"Esquema: {record.esquema_id.name}"
            else:
                record.name = f"Esquema: {record.esquema_id.name} - Linea: {record.linea_id.name}"

    @api.constrains('display_applied_on', 'tint_base_product_id', 'tint_color_id')
    def _check_tint_rule_target(self):
        for item in self.filtered(lambda rule: rule.display_applied_on == TINT_APPLIED_ON):
            base, color = item.tint_base_product_id, item.tint_color_id
            if base and base.tint_role != 'base':
                raise ValidationError(_(
                    'El producto «%(product)s» no es una base de entintado.', product=base.display_name,
                ))
            if color and (not color.active or not color.has_formula):
                raise ValidationError(_(
                    'El color «%(color)s» no tiene una fórmula vigente.', color=color.display_name,
                ))
            if base and color and not item._tint_color_fits_base():
                raise ValidationError(_(
                    'El color «%(color)s» no tiene una fórmula vigente para el tipo de base de «%(base)s».',
                    color=color.display_name, base=base.display_name,
                ))

    @api.constrains('display_applied_on', 'base', 'compute_price')
    def _check_tint_rule_base(self):
        for item in self:
            if (item.display_applied_on == TINT_APPLIED_ON and item.base == 'standard_price'
                    and item.compute_price in ('percentage', 'formula')):
                raise ValidationError(_('Las reglas de entintado no admiten la base Costo.'))

    # Con '3_global', el create/write del core vacía producto, variante y categoría.
    @api.model_create_multi
    def create(self, vals_list):
        for vals in vals_list:
            if vals.get('display_applied_on') in GLOBAL_APPLIED_ON:
                vals['applied_on'] = '3_global'
        return super().create(vals_list)

    def write(self, vals):
        if 'display_applied_on' in vals:
            global_items = self if vals['display_applied_on'] in GLOBAL_APPLIED_ON else self.browse()
        elif {'applied_on', 'product_tmpl_id', 'product_id', 'categ_id'} & vals.keys():
            global_items = self.filtered(lambda item: item.display_applied_on in GLOBAL_APPLIED_ON)
        else:
            global_items = self.browse()

        if not global_items:
            return super().write(vals)
        others = self - global_items
        result = super(ProductPricelistItem, global_items).write(dict(vals, applied_on='3_global'))
        if others:
            super(ProductPricelistItem, others).write(vals)
        return result

    def _is_applicable_for(self, product, qty_in_product_uom):
        self.ensure_one()
        product.ensure_one()

        # Una regla de entintado nunca fija el precio de un producto vendido solo.
        if self.display_applied_on == TINT_APPLIED_ON:
            return False
        if self.display_applied_on != SCHEME_APPLIED_ON:
            return super()._is_applicable_for(product, qty_in_product_uom)

        if self.min_quantity and qty_in_product_uom < self.min_quantity:
            return False
        if not product.scheme_id or product.scheme_id != self.esquema_id:
            return False
        if self.linea_id and product.lines_product_id != self.linea_id:
            return False
        return True

    def _tint_specificity(self):
        """Prioridad entre reglas de entintado aplicables: base y color, solo base, solo color
        y, al final, la regla para todo entintado."""
        self.ensure_one()
        if self.tint_base_product_id and self.tint_color_id:
            return 3
        if self.tint_base_product_id:
            return 2
        return 1 if self.tint_color_id else 0

    def _is_applicable_for_tint(self, base, containers, color):
        """La regla aplica al entintado de `containers` envases de la variante `base` con el
        color `color` de su fórmula (registro vacío si no se conoce). Un campo vacío de la
        regla acepta cualquier base o cualquier color."""
        self.ensure_one()
        if self.display_applied_on != TINT_APPLIED_ON:
            return False
        if self.min_quantity and containers < self.min_quantity:
            return False
        if self.tint_base_product_id and self.tint_base_product_id != base:
            return False
        return not self.tint_color_id or self.tint_color_id == color

    def _compute_base_price(self, product, quantity, uom, date, currency, **kwargs):
        # En una regla de entintado la base es el precio de lista del entintado, no el del producto.
        tint = kwargs.get('tint')
        if self.display_applied_on != TINT_APPLIED_ON or not tint:
            return super()._compute_base_price(product, quantity, uom, date, currency, **kwargs)
        company = self.env.company
        if self.base == 'pricelist' and self.base_pricelist_id:
            price, _rule = self.base_pricelist_id._get_tint_price(
                tint['base'], tint['containers'], tint['list_price'], date, tint['color'])
            src_currency = self.base_pricelist_id.currency_id
        else:
            price, src_currency = tint['list_price'], company.currency_id
        if src_currency != currency:
            price = src_currency._convert(price, currency, company, date, round=False)
        return price

    @api.model
    def _load_pos_data_fields(self, config):
        params = super()._load_pos_data_fields(config)
        for field_name in ('name', 'price', 'display_name', 'display_applied_on', 'esquema_id', 'linea_id',
                           'tint_base_product_id', 'tint_color_id', 'compute_price',
                           'fixed_price', 'percent_price', 'price_discount', 'price_round',
                           'price_surcharge', 'price_min_margin', 'price_max_margin', 'base',
                           'base_pricelist_id', 'date_start', 'date_end', 'min_quantity'):
            if field_name not in params:
                params.append(field_name)
        return params
