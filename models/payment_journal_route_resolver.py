from odoo import _, api, models
from odoo.exceptions import AccessError, ValidationError


class PaymentJournalRouteResolver(models.Model):
    _inherit = 'osel.payment.journal.route'

    @api.model
    def _dj_resolve_journal_id(
        self, *, company_id, commercial_scope, payment_policy, currency_id,
    ):
        """Return the exact sale journal ID, or False to preserve the native flow.

        Internal contract: the future caller must first authorize the real
        business document, exclude special flows, and resolve its actual company,
        scope, fiscal policy and currency. This method does not grant access to
        any business document. Never expose the result through a public helper.
        """
        # Off means no profile lookup, even for incomplete native values.
        if not self._dj_feature_enabled():
            return False

        if type(company_id) is not int or company_id <= 0:
            raise ValidationError(_('La compañía de la operación no es válida.'))
        if not isinstance(commercial_scope, str) or commercial_scope not in ('standard', 'direct'):
            raise ValidationError(_('La unidad comercial de la operación no es válida.'))

        # Environment.companies does not validate membership under sudo.
        # Check both the selected set and actual membership of the same user.
        if (
            company_id not in self.env.companies.ids
            or company_id not in self.env.user._get_company_ids()
        ):
            raise AccessError(_('La compañía de la operación no está autorizada y activa.'))

        company = self.env['res.company'].browse(company_id).exists()
        if not company:
            raise AccessError(_('La compañía de la operación no está autorizada y activa.'))
        if company.account_fiscal_country_id.code != 'MX':
            return False

        # Narrow elevation: only the configuration of the already authorized
        # company and explicit scope. No fallback to a parent or another scope.
        routes = self.sudo().with_context(active_test=False).search([
            ('company_id', '=', company_id),
            ('commercial_scope', '=', commercial_scope),
            ('active', '=', True),
            ('enabled', '=', True),
        ], order='id', limit=2)
        if not routes:
            return False
        if len(routes) != 1:
            raise ValidationError(_('Existe más de una configuración habilitada para la operación.'))

        route = routes[0]
        if (
            route.company_id.id != company_id
            or route.commercial_scope != commercial_scope
            or not route.active or not route.enabled
        ):
            raise ValidationError(_('La configuración de diarios de la operación no es válida.'))

        pue = route.journal_pue_id.exists()
        ppd = route.journal_ppd_id.exists()
        if not pue or not ppd or pue == ppd:
            raise ValidationError(_('Configure dos diarios de ventas distintos y válidos.'))
        route._dj_validate_journal(pue)
        route._dj_validate_journal(ppd)

        if commercial_scope == 'direct':
            # Revalidate the approved direct-seller configuration on every call.
            # This does not classify the originating order or POS configuration.
            owner = route.company_id
            ordinary = owner.branch_warehouse_id.exists()
            direct = owner.direct_seller_warehouse_id.exists()
            if (
                not ordinary or not direct or ordinary == direct
                or not ordinary.active or not direct.active
                or ordinary.company_id != owner or direct.company_id != owner
            ):
                raise ValidationError(_(
                    'Revise los almacenes de sucursal y ventas directas de la compañía.'
                ))

        if not isinstance(payment_policy, str) or payment_policy not in ('PUE', 'PPD'):
            raise ValidationError(_('No se ha determinado una política de pago PUE o PPD válida.'))
        if (
            type(currency_id) is not int or currency_id <= 0
            or not self.env['res.currency'].browse(currency_id).exists()
        ):
            raise ValidationError(_('No se ha determinado una moneda válida para la operación.'))

        journal = pue if payment_policy == 'PUE' else ppd
        if journal.currency_id and journal.currency_id.id != currency_id:
            raise ValidationError(_('La moneda del diario de ventas no coincide con la operación.'))

        # Return a scalar, never a privileged recordset. No cache or write.
        return journal.id
