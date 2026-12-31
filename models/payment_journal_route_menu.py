from odoo import api, models


class IrUiMenu(models.Model):
    _inherit = 'ir.ui.menu'

    @api.model
    def _visible_menu_ids(self, debug=False):
        visible = super()._visible_menu_ids(debug=debug)
        # Native menu groups are OR conditions. Combine them with the same
        # authorization used by the profile model, only for our three leaves.
        # Do not mutate the native cached frozenset or add access to a parent.
        route_ids = frozenset(
            menu.id for xmlid in (
                'entintados_pdv.menu_dj_routes_account',
                'entintados_pdv.menu_dj_routes_sale',
                'entintados_pdv.menu_dj_routes_pos',
            )
            if (menu := self.env.ref(xmlid, raise_if_not_found=False))
        )
        if visible & route_ids and not self.env['osel.payment.journal.route']._dj_can_manage():
            return visible - route_ids
        return visible
