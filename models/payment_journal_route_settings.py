from odoo import api, fields, models
from odoo.exceptions import AccessError


class ResConfigSettings(models.TransientModel):
    _inherit = 'res.config.settings'

    group_dj_enabled = fields.Boolean(
        string='Asignación automática de diarios PUE y PPD',
        group='entintados_pdv.group_dj_manager',
        implied_group='entintados_pdv.group_dj_enabled_marker',
        help='Habilita la administración de diarios por tipo de pago. '
             'El interruptor es general; cada configuración pertenece a una compañía '
             'y unidad comercial. No modifica facturas históricas.',
    )

    @api.model
    def _dj_can_configure(self):
        user = self.env.user
        return (
            user.has_group('base.group_user')
            and user.has_group('base.group_system')
            and user.has_group('account.group_account_manager')
            and bool(self.env.ref('entintados_pdv.group_dj_manager', raise_if_not_found=False))
            and user.has_group('entintados_pdv.group_dj_manager')
        )

    @api.model
    def _get_classified_fields(self, fnames=None):
        classified = super()._get_classified_fields(fnames)
        if (any(item[0] == 'group_dj_enabled' for item in classified['group'])
                and not self._dj_can_configure()):
            # Settings is shared by all apps. An unauthorized user's hidden or
            # stale wizard value must never enable/disable this group on save.
            # Leave every other native classified field exactly as returned.
            classified['group'] = [
                item for item in classified['group'] if item[0] != 'group_dj_enabled'
            ]
        return classified

    @api.model
    def _dj_check_toggle_values(self, vals):
        if 'group_dj_enabled' in vals and not self._dj_can_configure():
            current = self.env['osel.payment.journal.route']._dj_feature_enabled()
            desired = self._fields['group_dj_enabled'].convert_to_cache(
                vals['group_dj_enabled'], self)
            if desired != current:
                raise AccessError(self.env._(
                    'Se requieren permisos de Ajustes, administrador contable '
                    'y administrador de diarios por tipo de pago para cambiar esta función.'
                ))

    @api.model_create_multi
    def create(self, vals_list):
        for vals in vals_list:
            self._dj_check_toggle_values(vals)
        return super().create(vals_list)

    def write(self, vals):
        self._dj_check_toggle_values(vals)
        return super().write(vals)
