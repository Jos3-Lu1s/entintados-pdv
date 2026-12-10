# -*- coding: utf-8 -*-

from odoo import _, api, fields, models
from odoo.exceptions import ValidationError


class TintTargetMixin(models.AbstractModel):
    """Objetivo de entintado: un producto base y un color, los dos opcionales.

    Un campo vacío significa «todos». Un objetivo de entintado nunca alcanza un producto
    vendido solo, tampoco la base sin entintar.
    """
    _name = 'tint.target.mixin'
    _description = 'Objetivo de entintado'

    tint_target = fields.Boolean(string='Entintado')
    tint_base_product_id = fields.Many2one(
        'product.product',
        string='Producto base',
        domain="[('tint_role', '=', 'base')]",
        ondelete='restrict',
    )
    tint_color_id = fields.Many2one('tint.color', string='Color', ondelete='restrict')
    tint_base_product_type_id = fields.Many2one(
        related='tint_base_product_id.tint_base_type_id',
        string='Tipo de base del producto base',
    )

    @api.model_create_multi
    def create(self, vals_list):
        for vals in vals_list:
            if not vals.get('tint_target'):
                vals.update(tint_base_product_id=False, tint_color_id=False)
        return super().create(vals_list)

    def write(self, vals):
        if 'tint_target' in vals and not vals['tint_target']:
            vals = {**vals, 'tint_base_product_id': False, 'tint_color_id': False}
        return super().write(vals)

    @api.constrains('tint_target', 'tint_base_product_id', 'tint_color_id')
    def _check_tint_target(self):
        for record in self:
            base, color = record.tint_base_product_id, record.tint_color_id
            if not record.tint_target:
                if base or color:
                    raise ValidationError(_(
                        'El producto base y el color solo se capturan con la casilla «Entintado».'
                    ))
                continue
            if base and base.tint_role != 'base':
                raise ValidationError(_(
                    'El producto «%(product)s» no es una base de entintado.', product=base.display_name,
                ))
            if color and (not color.active or not color.has_formula):
                raise ValidationError(_(
                    'El color «%(color)s» no tiene una fórmula vigente.', color=color.display_name,
                ))
            if base and color and not record._tint_color_fits_base():
                raise ValidationError(_(
                    'El color «%(color)s» no tiene una fórmula vigente para el tipo de base de «%(base)s».',
                    color=color.display_name, base=base.display_name,
                ))

    @api.onchange('tint_target')
    def _onchange_tint_target(self):
        for record in self.filtered(lambda rec: not rec.tint_target):
            record.tint_base_product_id = False
            record.tint_color_id = False

    @api.onchange('tint_base_product_id')
    def _onchange_tint_base_product_id(self):
        for record in self.filtered(lambda rec: rec.tint_base_product_id and rec.tint_color_id):
            if not record._tint_color_fits_base():
                record.tint_color_id = False

    def _tint_color_fits_base(self):
        """El color tiene fórmula vigente para el tipo de base del producto base."""
        self.ensure_one()
        base, color = self.tint_base_product_id, self.tint_color_id
        return bool(
            base.tint_role == 'base' and color.active and color.has_formula
            and base.tint_base_type_id in color.base_type_ids
        )

    def _tint_target_label(self):
        self.ensure_one()
        targets = [target.display_name for target in (self.tint_base_product_id, self.tint_color_id) if target]
        return _('Entintado: %s', ' + '.join(targets) if targets else _('Todos'))

    def _matches_tint(self, base, color):
        """El objetivo alcanza el entintado de `base` con `color`. Con color en el objetivo, un
        entintado sin color conocido no coincide."""
        self.ensure_one()
        if not self.tint_target or not base:
            return False
        if self.tint_base_product_id and self.tint_base_product_id != base:
            return False
        return not self.tint_color_id or self.tint_color_id == color
