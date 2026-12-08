# -*- coding: utf-8 -*-

import base64

from odoo import SUPERUSER_ID, api, fields, models, _
from odoo.exceptions import AccessError, UserError


FIXED_OPENING_CASH = 2000.0


class PosSession(models.Model):
    _inherit = 'pos.session'

    fixed_opening_cash = fields.Float(compute='_compute_fixed_opening_cash')

    def _compute_fixed_opening_cash(self):
        for session in self:
            session.fixed_opening_cash = FIXED_OPENING_CASH

    @api.model
    def _load_pos_data_fields(self, config):
        return [*super()._load_pos_data_fields(config), 'fixed_opening_cash']

    def _set_opening_control_data(self, cashbox_value, notes):
        return super()._set_opening_control_data(FIXED_OPENING_CASH, notes)

    def download_daily_cash_cut(self, report_kind):
        self.ensure_one()
        self.check_access('read')
        if (not self.env.user.has_group('point_of_sale.group_pos_user')
                or self.company_id not in self.env.companies
                or self.state not in ('opened', 'closing_control')
                or (self.user_id != self.env.user and not self.env.user.has_group('point_of_sale.group_pos_manager'))):
            raise AccessError(_('El corte diario requiere una sesión de PDV activa a la que tengas acceso.'))
        self.config_id.check_access('read')
        reports = {
            'general': 'entintados_pdv.action_branch_cash_cut_pdf',
            'detail': 'entintados_pdv.action_branch_cash_cut_detail_pdf',
        }
        if report_kind not in reports:
            raise UserError(_('Selecciona el reporte de caja general o detallado.'))
        company = self.company_id
        local_session = self.with_context(tz=company.partner_id.tz or self.env.user.tz or 'UTC')
        today = fields.Date.context_today(local_session)
        # The server owns all filters. Cashiers never receive accounting ACLs or
        # access to the transient cut used to render the PDF.
        cut = self.env['branch.cash.cut'].with_user(SUPERUSER_ID).with_company(company).with_context(
            allowed_company_ids=company.ids,
        ).create({
            'company_id': company.id, 'pos_config_id': self.config_id.id,
            'date_from': today, 'date_to': today, 'include_pos': True, 'include_sale': False,
        })
        report = cut.env.ref(reports[report_kind])
        content, _format = report._render_qweb_pdf(report.report_name, res_ids=cut.ids)
        return {
            'pdf': base64.b64encode(content).decode('ascii'),
            'filename': f'corte-caja-{report_kind}-{today}.pdf',
        }

    @api.model
    def _load_pos_data_models(self, config):
        models_to_load = super()._load_pos_data_models(config)

        if 'res.partner.discount.rule' not in models_to_load:
            models_to_load.append('res.partner.discount.rule')
        if 'pos.card.bank' not in models_to_load:
            models_to_load.append('pos.card.bank')
        if 'account.payment.term' not in models_to_load:
            models_to_load.append('account.payment.term')

        if config and config.module_pos_restaurant:
            return models_to_load

        tint_models = [
            'tint.schema',
            'lines.product',
            'lines.product.presentation',
            'tint.size',
            'tint.base.type',
            'tint.base.capacity',
            # La galería es el primer nivel del filtrado en caja, así que va
            # antes que las fórmulas que la referencian.
            'tint.gallery',
            'tint.color',
            'tint.color.formula',
            'tint.color.formula.line',
        ]

        for model_name in tint_models:
            if model_name not in models_to_load:
                models_to_load.append(model_name)

        return models_to_load
