# -*- coding: utf-8 -*-

import ast
from collections import Counter

from odoo import Command, _, api, fields, models
from odoo.exceptions import ValidationError
from odoo.fields import Domain
from odoo.tools import float_round

LINE_PROMOTION_PROGRAM_TYPES = ('promotion',)
LINE_PROMOTION_APPLICABILITIES = ('order', 'specific')
# Filtros nativos que una recompensa de entintado no usa.
REWARD_PRODUCT_FILTERS = {
    'discount_product_ids': [Command.clear()],
    'discount_product_category_id': False,
    'discount_product_tag_id': False,
    'discount_product_domain': '[]',
    'lines_product_id': False,
    'scheme_id': False,
}


class LoyaltyReward(models.Model):
    _name = 'loyalty.reward'
    _inherit = ['loyalty.reward', 'tint.target.mixin']

    lines_product_id = fields.Many2one(
        'lines.product',
        string='Línea de producto',
        ondelete='restrict',
        help="Aplica el descuento a los productos pertenecientes a esta línea.",
    )
    scheme_id = fields.Many2one(
        'tint.schema',
        string='Esquema',
        ondelete='restrict',
        help="Aplica el descuento a los productos pertenecientes a este esquema.",
    )
    reward_target_label = fields.Char(
        string='Objetivo de la recompensa',
        compute='_compute_reward_target_label',
    )

    @api.depends('lines_product_id', 'scheme_id', 'discount_applicability', 'discount_product_ids', 'discount_product_category_id', 'discount_product_tag_id',
                 'tint_target', 'tint_base_product_id', 'tint_color_id')
    def _compute_reward_target_label(self):
        for record in self:
            record.reward_target_label = record._get_reward_target_label()

    @api.depends('lines_product_id', 'scheme_id', 'tint_target', 'tint_base_product_id', 'tint_color_id')
    def _compute_description(self):
        super()._compute_description()
        for reward in self:
            if reward.reward_type == 'discount' and reward.discount_applicability == 'specific':
                target = reward._get_reward_target_label()
                if target:
                    reward.description = f"{reward.discount:g}% en {target}"

    @api.depends('tint_target')
    def _compute_all_discount_product_ids(self):
        super()._compute_all_discount_product_ids()

    def _get_discount_product_domain(self):
        # Una recompensa de entintado no alcanza productos en el flujo nativo: solo vive en la
        # promoción por línea, que la evalúa contra la base y el color del entintado.
        if self.tint_target:
            return Domain.FALSE
        return super()._get_discount_product_domain()

    @api.constrains('tint_target', 'reward_type', 'discount_mode', 'discount_applicability', 'discount_max_amount', 'program_id')
    def _check_tint_reward(self):
        for reward in self.filtered('tint_target'):
            if not reward._is_line_promotion() or reward.discount_applicability != 'specific':
                raise ValidationError(_(
                    'Solo un descuento porcentual sobre productos específicos, sin tope, de un programa de '
                    'promoción puede aplicarse a entintados.'
                ))

    @api.onchange('tint_target')
    def _onchange_tint_target(self):
        super()._onchange_tint_target()
        for reward in self.filtered('tint_target'):
            reward.update(REWARD_PRODUCT_FILTERS)

    @api.onchange('lines_product_id')
    def _onchange_lines_product_id(self):
        if self.lines_product_id:
            self.scheme_id = self.lines_product_id.scheme
        self._sync_domain_from_line_or_scheme()

    @api.onchange('scheme_id')
    def _onchange_scheme_id(self):
        if self.lines_product_id and self.lines_product_id.scheme != self.scheme_id:
            self.lines_product_id = False
        self._sync_domain_from_line_or_scheme()

    def _sync_domain_from_line_or_scheme(self):
        """Sincroniza discount_product_domain a partir de la línea o esquema configurado."""
        if self.lines_product_id:
            line_id = self.lines_product_id._origin.id or self.lines_product_id.id
            self.discount_product_domain = f"[('lines_product_id', 'in', [{line_id}])]"
        elif self.scheme_id:
            scheme_id = self.scheme_id._origin.id or self.scheme_id.id
            self.discount_product_domain = f"[('scheme_id', 'in', [{scheme_id}])]"
        elif self.discount_product_domain and (
            'lines_product_id' in self.discount_product_domain or 'scheme_id' in self.discount_product_domain
        ):
            self.discount_product_domain = False

    @api.model_create_multi
    def create(self, vals_list):
        for vals in vals_list:
            if vals.get('tint_target'):
                vals.update(REWARD_PRODUCT_FILTERS)
                continue
            if vals.get('lines_product_id') and not vals.get('scheme_id'):
                line = self.env['lines.product'].browse(vals['lines_product_id'])
                if line.exists() and line.scheme:
                    vals['scheme_id'] = line.scheme.id
            if 'discount_product_domain' not in vals:
                if vals.get('lines_product_id'):
                    vals['discount_product_domain'] = f"[('lines_product_id', 'in', [{vals['lines_product_id']}])]"
                elif vals.get('scheme_id'):
                    vals['discount_product_domain'] = f"[('scheme_id', 'in', [{vals['scheme_id']}])]"
        return super().create(vals_list)

    def write(self, vals):
        if vals.get('tint_target'):
            vals = {**vals, **REWARD_PRODUCT_FILTERS}
        elif vals.get('lines_product_id') and 'scheme_id' not in vals:
            line = self.env['lines.product'].browse(vals['lines_product_id'])
            if line.exists() and line.scheme:
                vals['scheme_id'] = line.scheme.id
        elif vals.get('scheme_id') and 'lines_product_id' not in vals:
            for record in self:
                if record.lines_product_id and record.lines_product_id.scheme.id != vals['scheme_id']:
                    vals['lines_product_id'] = False
        res = super().write(vals)
        if 'discount_product_domain' not in vals and ('lines_product_id' in vals or 'scheme_id' in vals):
            for record in self:
                record._sync_domain_from_line_or_scheme()
        return res

    def _get_reward_target_label(self):
        """Devuelve la etiqueta descriptiva del objetivo de la recompensa."""
        self.ensure_one()
        if self.discount_applicability == 'order':
            return ""
        if self.tint_target:
            return self._tint_target_label()
        if self.lines_product_id:
            return f"Línea: {self.lines_product_id.name}"
        if self.scheme_id:
            return f"Esquema: {self.scheme_id.name}"
        if self.discount_product_domain:
            try:
                domain = ast.literal_eval(self.discount_product_domain)
                for leaf in domain:
                    if isinstance(leaf, (list, tuple)) and len(leaf) == 3:
                        field, op, val = leaf
                        if field == 'lines_product_id' and op in ('in', '=') and val:
                            lid = val[0] if isinstance(val, (list, tuple)) else val
                            line = self.env['lines.product'].browse(lid)
                            if line.exists():
                                return f"Línea: {line.name}"
                        elif field == 'scheme_id' and op in ('in', '=') and val:
                            sid = val[0] if isinstance(val, (list, tuple)) else val
                            scheme = self.env['tint.schema'].browse(sid)
                            if scheme.exists():
                                return f"Esquema: {scheme.name}"
            except Exception:
                pass
        if self.discount_product_ids:
            if len(self.discount_product_ids) == 1:
                return f"Producto: {self.discount_product_ids[0].name}"
            return f"{len(self.discount_product_ids)} productos"
        if self.discount_product_category_id:
            return f"Categoría: {self.discount_product_category_id.name}"
        if self.discount_product_tag_id:
            return f"Etiqueta: {self.discount_product_tag_id.name}"
        return ""

    def unlink(self):
        # Si la recompensa está referenciada por líneas de pedido activas, se archiva en lugar
        # de eliminarse físicamente para mantener la integridad de los descuentos aplicados.
        used_ids = {
            reward.id
            for model, field in (
                ('sale.order.line', 'promo_reward_id'),
                ('sale.order', 'order_promo_reward_id'),
                ('pos.order.line', 'promo_reward_id'),
                ('pos.order', 'order_promo_reward_id'),
            )
            for (reward,) in self.env[model].sudo()._read_group([(field, 'in', self.ids)], [field])
        }
        rewards_in_use = self.filtered(lambda r: r.id in used_ids)
        rewards_in_use.action_archive()
        remaining = self - rewards_in_use
        return super(LoyaltyReward, remaining).unlink() if remaining else True

    def _promotion_line_kind(self, line, covered_products=None):
        """Cómo alcanza la recompensa a `line`: 'order' (pedido), 'tint' (entintado que coincide),
        'base' (el producto de la línea, que en un entintado es su base) o False.

        `covered_products` evita volver a evaluar el dominio cuando el llamador ya lo hizo.
        """
        self.ensure_one()
        if self.discount_applicability == 'order':
            return 'order'
        tint = line._promotion_tint_target()
        if self.tint_target:
            return 'tint' if tint and self._matches_tint(*tint) else False
        if covered_products is None:
            covered_products = line.product_id.filtered_domain(self._get_discount_product_domain())
        if line.product_id not in covered_products:
            return False
        # Un entintado sin precio de lista de la base no tiene parte que descontar.
        if tint and not line._tint_base_share():
            return False
        return 'base'

    def _promotion_line_discount(self, line):
        """% que la recompensa deja en el descuento de `line`. La promoción de la base sobre un
        entintado descuenta solo la parte de la base del precio del entintado."""
        self.ensure_one()
        if line._promotion_tint_target() and self._promotion_line_kind(line) == 'base':
            digits = self.env['decimal.precision'].precision_get('Discount')
            return float_round(self.discount * line._tint_base_share(), precision_digits=digits)
        return self.discount

    def _sorted_by_line_promotion_discount(self, line=None):
        """Mayor % primero: el orden con el que se elige y se ofrece una promoción por línea. Con
        `line`, el % efectivo sobre esa línea."""
        def discount(reward):
            return reward._promotion_line_discount(line) if line else reward.discount
        return self.sorted(key=lambda reward: (-discount(reward), reward.id))

    def _is_line_promotion(self):
        """Recompensa que se elige por línea y vive en su `discount`, sin línea de recompensa.

        `cheapest` queda fuera porque el core descuenta una sola unidad, y un tope porque no se
        puede expresar como un % fijo.
        """
        self.ensure_one()
        return (
            self.reward_type == 'discount'
            and self.discount_mode == 'percent'
            and self.discount_applicability in LINE_PROMOTION_APPLICABILITIES
            and not self.discount_max_amount
            and self.program_id.program_type in LINE_PROMOTION_PROGRAM_TYPES
        )

    @api.model
    def _load_pos_data_fields(self, config):
        fields = super()._load_pos_data_fields(config)
        extra = ['lines_product_id', 'scheme_id', 'reward_target_label', 'tint_target', 'tint_base_product_id', 'tint_color_id']
        for field in extra:
            if field not in fields:
                fields.append(field)
        return fields


class LoyaltyProgram(models.Model):
    _inherit = 'loyalty.program'

    def unlink(self):
        # Si el programa se elimina (directamente o tras archivarse), se retira la promoción
        # de cualquier línea de cotización activa para que vuelva a su acuerdo vigente
        # antes de que la cascada de base de datos elimine las recompensas.
        rewards = self.with_context(active_test=False).reward_ids
        self.env['sale.order.line'].sudo().search([
            ('promo_reward_id', 'in', rewards.ids),
            ('order_id.state', 'in', ('draft', 'sent')),
        ])._drop_line_promotion()
        self.env['sale.order'].sudo().search([
            ('order_promo_reward_id', 'in', rewards.ids),
            ('state', 'in', ('draft', 'sent')),
        ])._clear_order_promotion()
        # La cascada borraría las recompensas sin pasar por `LoyaltyReward.unlink`: un programa
        # que ya se usó en un pedido o una venta se archiva con sus recompensas.
        used_reward_ids = {
            reward.id
            for model, field in (
                ('pos.order.line', 'promo_reward_id'),
                ('pos.order.line', 'reward_id'),
                ('pos.order', 'order_promo_reward_id'),
                ('sale.order.line', 'promo_reward_id'),
                ('sale.order.line', 'reward_id'),
                ('sale.order', 'order_promo_reward_id'),
            )
            for (reward,) in self.env[model].sudo()._read_group([(field, 'in', rewards.ids)], [field])
        }
        in_use = self.filtered(
            lambda program: any(reward.id in used_reward_ids for reward in program.with_context(active_test=False).reward_ids)
        )
        if in_use:
            in_use.with_context(active_test=False).reward_ids.write({'active': False})
            in_use.write({'active': False})
        remaining = self - in_use
        return super(LoyaltyProgram, remaining).unlink() if remaining else True

    def _compute_order_count(self):
        # Reemplaza al core para contar una sola vez el pedido que tiene líneas de recompensa
        # nativas y líneas con promoción del mismo programa. Se cuenta con sudo: el límite de usos
        # es global y las reglas de "solo sus documentos" ocultarían los pedidos de otros vendedores.
        reward_ids = self.reward_ids.ids
        groups = self.env['sale.order.line'].sudo()._read_group(
            ['|', ('reward_id', 'in', reward_ids), ('promo_reward_id', 'in', reward_ids)],
            ['order_id'],
            ['reward_id:array_agg', 'promo_reward_id:array_agg'],
        )
        program_by_reward = {reward.id: reward.program_id.id for reward in self.reward_ids}
        counts = Counter()
        for __, native, promo in groups:
            counts.update({program_by_reward[rid] for rid in native + promo if rid in program_by_reward})

        if 'pos.order.line' in self.env:
            pos_domain = [
                '|', ('reward_id', 'in', reward_ids), ('promo_reward_id', 'in', reward_ids),
                ('order_id.state', 'in', ('paid', 'done', 'invoiced')),
            ]
            pos_groups = self.env['pos.order.line'].sudo()._read_group(
                pos_domain,
                ['order_id'],
                ['reward_id:array_agg', 'promo_reward_id:array_agg'],
            )
            for __, native, promo in pos_groups:
                counts.update({program_by_reward[rid] for rid in native + promo if rid in program_by_reward})

        for program in self:
            program.order_count = counts[program.id]
