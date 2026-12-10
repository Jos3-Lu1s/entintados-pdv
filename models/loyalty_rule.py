# -*- coding: utf-8 -*-

from odoo import Command, _, api, fields, models
from odoo.exceptions import ValidationError
from odoo.fields import Domain

from .loyalty_line_promotion import LINE_PROMOTION_PROGRAM_TYPES

# Filtros nativos que una regla de entintado no usa.
RULE_PRODUCT_FILTERS = {
    'product_ids': [Command.clear()],
    'product_category_id': False,
    'product_tag_id': False,
    'product_domain': '[]',
}


class LoyaltyRule(models.Model):
    _name = 'loyalty.rule'
    _inherit = ['loyalty.rule', 'tint.target.mixin']

    tint_target_label = fields.Char(string='Entintado de la regla', compute='_compute_tint_target_label')

    @api.depends('tint_target', 'tint_base_product_id', 'tint_color_id')
    def _compute_tint_target_label(self):
        for rule in self:
            rule.tint_target_label = rule._tint_target_label() if rule.tint_target else False

    @api.constrains('tint_target', 'program_id')
    def _check_tint_rule(self):
        for rule in self.filtered('tint_target'):
            if rule.program_id.program_type not in LINE_PROMOTION_PROGRAM_TYPES:
                raise ValidationError(_('Solo las reglas de un programa de promoción pueden aplicarse a entintados.'))

    @api.onchange('tint_target')
    def _onchange_tint_target(self):
        super()._onchange_tint_target()
        for rule in self.filtered('tint_target'):
            rule.update(RULE_PRODUCT_FILTERS)

    @api.model_create_multi
    def create(self, vals_list):
        for vals in vals_list:
            if vals.get('tint_target'):
                vals.update(RULE_PRODUCT_FILTERS)
        return super().create(vals_list)

    def write(self, vals):
        if vals.get('tint_target'):
            vals = {**vals, **RULE_PRODUCT_FILTERS}
        return super().write(vals)

    @api.model
    def _load_pos_data_fields(self, config):
        return [*super()._load_pos_data_fields(config), 'tint_target', 'tint_base_product_id', 'tint_color_id']

    def _get_valid_product_domain(self):
        # Una regla de entintado no alcanza productos en el flujo nativo: solo cuenta en la
        # promoción por línea, que la evalúa contra la base y el color del entintado.
        if self.tint_target:
            return Domain.FALSE
        return super()._get_valid_product_domain()

    def _promotion_line_weight(self, line, rule_products, has_product_filter=None):
        """Cuánto aporta `line` al mínimo de la regla en la promoción por línea:
        (cuenta su cantidad, factor de su importe).

        - Regla de entintado: el entintado que coincide aporta sus envases y su importe completo.
        - Regla con filtro de productos que incluye la base de un entintado: sus envases y solo la
          parte de la base de su importe.
        - Regla sin filtro de productos o línea que no es un entintado: su cantidad y su importe.
        """
        self.ensure_one()
        tint = line._promotion_tint_target()
        if self.tint_target:
            return (True, 1.0) if tint and self._matches_tint(*tint) else (False, 0.0)
        if line.product_id not in rule_products:
            return False, 0.0
        if tint:
            if has_product_filter is None:
                has_product_filter = not self.any_product
            if has_product_filter:
                return True, line._tint_base_share()
        return True, 1.0

    @api.depends('tint_target')
    def _compute_valid_product_ids(self):
        super()._compute_valid_product_ids()
        for rule in self.filtered('tint_target'):
            rule.valid_product_ids = False
            rule.any_product = False
