# -*- coding: utf-8 -*-

from odoo import Command, api, fields, models
from odoo.fields import Domain

from .product_pricelist_item import TINT_APPLIED_ON


class ProductPricelist(models.Model):
    _inherit = 'product.pricelist'

    partner_ids = fields.Many2many(
        'res.partner',
        string="Contactos",
        compute='_compute_partner_ids',
        inverse='_inverse_partner_ids',
    )

    show_in_pos = fields.Boolean(
        string="Disponible en Punto de Venta",
        default=False,
        help="Si está marcado, esta lista de precios se agregará automáticamente "
             "como disponible en los Puntos de Venta compatibles (misma compañía y moneda).",
    )

    def _compute_partner_ids(self):
        all_partners = self.env['res.partner'].search([])
        for pricelist in self:
            partners = all_partners.filtered(
                lambda p: p.property_product_pricelist == pricelist
            )
            pricelist.partner_ids = partners

    def _inverse_partner_ids(self):
        pass

    def action_open_product_wizard(self):
        self.ensure_one()

        return {
            'type': 'ir.actions.act_window',
            'name': 'Agregar productos',
            'res_model': 'product.pricelist.wizard',
            'view_mode': 'form',
            'target': 'new',
            'context': {
                'default_pricelist_id': self.id,
            },
        }

    def _get_tint_rule(self, base, containers, date, gallery, color):
        """Regla «Entintado» vigente que aplica; con varias, la de mayor `_tint_specificity`."""
        self.ensure_one()
        rules = self.item_ids.filtered(lambda rule: (
            rule.display_applied_on == TINT_APPLIED_ON
            and (not rule.date_start or rule.date_start <= date)
            and (not rule.date_end or rule.date_end >= date)
            and rule._is_applicable_for_tint(base, containers, gallery, color)
        ))
        return rules.sorted(lambda rule: (rule._tint_specificity(), rule.min_quantity, rule.id), reverse=True)[:1]

    def _get_tint_price(self, base, containers, list_price, date, gallery, color):
        """Precio de un entintado según esta tarifa, en su moneda, y la regla usada.

        `list_price` es el precio de lista del entintado (base más colorantes) en la moneda
        de la compañía; `gallery` y `color` son los de su fórmula. Sin regla que aplique, el
        entintado vale su precio de lista.
        """
        self.ensure_one()
        rule = self._get_tint_rule(base, containers, date, gallery, color)
        if not rule:
            company = self.env.company
            return company.currency_id._convert(list_price, self.currency_id, company, date, round=False), rule
        price = rule._compute_price(
            base, containers, base.uom_id, date, currency=self.currency_id,
            tint={'base': base, 'containers': containers, 'list_price': list_price,
                  'gallery': gallery, 'color': color},
        )
        return price, rule

    def _add_to_pos_configs(self):
        for pricelist in self:
            if not pricelist.show_in_pos:
                continue

            domain = Domain('company_id', '=', pricelist.company_id.id) if pricelist.company_id else Domain.TRUE
            for config in self.env['pos.config'].search(domain):
                if config.use_pricelist and pricelist.currency_id != config.currency_id:
                    continue
                if pricelist not in config.available_pricelist_ids:
                    config.available_pricelist_ids = [Command.link(pricelist.id)]

    def _remove_from_pos_configs(self):
        pos_configs = self.env['pos.config'].search([('available_pricelist_ids', 'in', self.ids)])
        pos_configs.write({
            'available_pricelist_ids': [Command.unlink(pricelist_id) for pricelist_id in self.ids],
        })

    @api.model_create_multi
    def create(self, vals_list):
        pricelists = super().create(vals_list)
        pricelists._add_to_pos_configs()
        return pricelists

    def write(self, vals):
        res = super().write(vals)
        if 'show_in_pos' in vals:
            if vals['show_in_pos']:
                self._add_to_pos_configs()
            else:
                self._remove_from_pos_configs()
        return res
