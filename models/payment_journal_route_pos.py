from odoo import _, models
from odoo.exceptions import AccessError, ValidationError


class PosOrderPaymentJournalRoute(models.Model):
    _inherit = "pos.order"

    def _dj_pos_is_ordinary_invoice(self, vals):
        self.ensure_one()
        # Only the regular, identified, individual checkout invoice. Never
        # reroute global invoices, collections, returns, advance or reinvoice.
        return bool(
            self.to_invoice and self.partner_id and self.state in ("paid", "done")
            and vals.get("move_type") == "out_invoice"
            and self.currency_id.compare_amounts(self.amount_total, 0) > 0
            and not self.is_refund and not self.refunded_order_id
            and not self.account_move and not self.split_invoice_ids
            and not self.reinvoice_pos_source_id and not self.reinvoice_sale_source_id
            and not self.reinvoice_revision
            and not vals.get("advance_document") and not vals.get("pos_refunded_invoice_ids")
            and not self.lines.filtered(
                lambda line: line.refunded_orderline_id or line._is_accounting_advance_line()
                or line.sale_order_line_id
            )
        )

    def _dj_pos_native_payment_policy(self, vals):
        self.ensure_one()
        # Financing explicitly fills PPD. Otherwise compute the policy with the
        # real native fiscal compute on an isolated in-memory invoice projection,
        # not a guess from cash/bank amounts. Exclude all relational line/order
        # commands so no pseudo-record can contaminate actual POS inverses.
        supplied = vals.get("l10n_mx_edi_payment_policy")
        if supplied in ("PUE", "PPD"):
            return supplied
        if supplied:
            raise ValidationError(_("No se ha determinado una política de pago PUE o PPD válida."))
        if vals.get("invoice_payment_term_id"):
            # The financing path supplies explicit PPD. An unforeseen term
            # without policy may depend on invoice totals; do not guess.
            raise ValidationError(_("No se ha determinado la política fiscal del pago con plazo."))
        metadata = {
            key: vals[key] for key in (
                "move_type", "journal_id", "partner_id", "currency_id",
                "invoice_date", "invoice_payment_term_id", "l10n_mx_edi_cfdi_to_public",
            ) if key in vals
        }
        metadata["company_id"] = self.company_id.id
        simulated = self.env["account.move"].sudo().with_company(self.company_id).with_context(
            default_move_type="out_invoice", linked_to_pos=True,
        ).new(metadata)
        simulated._compute_l10n_mx_edi_payment_policy()
        policy = simulated.l10n_mx_edi_payment_policy
        if policy not in ("PUE", "PPD"):
            raise ValidationError(_("No se ha determinado una política de pago PUE o PPD válida."))
        return policy

    def _prepare_invoice_vals(self):
        # Existing checks (collection, financing, advance, fiscal) run first.
        vals = super()._prepare_invoice_vals()
        Route = self.env["osel.payment.journal.route"]
        if not Route._dj_feature_enabled() or len(self) != 1:
            return vals
        if not self._dj_pos_is_ordinary_invoice(vals):
            return vals
        # Authorize the original cashier/context. Do not use sudo as identity;
        # the native account.move creation elevates separately.
        self.sudo(False).check_access("read")
        company = self.company_id
        if (company.id not in self.env.companies.ids
                or company.id not in self.env.user._get_company_ids()):
            raise AccessError(_("La compañía de la operación no está autorizada y activa."))
        if company.account_fiscal_country_id.code != "MX":
            return vals
        if self.config_id.company_id != company:
            raise ValidationError(_("La configuración del punto de venta no corresponde a la compañía del ticket."))
        # A central cash register uses the standard commercial scope. A POS
        # linked to a Ventas document stays native until its own contract is verified.
        # Narrow configuration read only after authorization, so no-profile
        # fallback never computes an additional invoice or changes native behavior.
        if not Route.sudo().with_context(active_test=False).search_count([
            ("company_id", "=", company.id), ("commercial_scope", "=", "standard"),
            ("active", "=", True), ("enabled", "=", True),
        ], limit=1):
            return vals
        if vals.get("currency_id") != self.currency_id.id:
            raise ValidationError(_("La moneda de la factura no corresponde al ticket."))
        native_journal = self.config_id.invoice_journal_id
        if not native_journal:
            raise ValidationError(_("No se ha definido el diario de factura del punto de venta."))
        policy = self._dj_pos_native_payment_policy(vals)
        journal_id = Route._dj_resolve_journal_id(
            company_id=company.id, commercial_scope="standard",
            payment_policy=policy, currency_id=vals.get("currency_id"),
        )
        if not journal_id:
            return vals
        # The POS-config journal is the native default, not an explicit
        # per-document override. Never overwrite an unexpected other journal.
        if vals.get("journal_id") not in (native_journal.id, journal_id):
            raise ValidationError(_("El diario indicado no coincide con la distribución de diarios del punto de venta."))
        explicit = self.env.context.get("default_journal_id")
        if explicit and (type(explicit) is not int or explicit != journal_id):
            raise ValidationError(_("El diario indicado no coincide con la distribución de diarios del punto de venta."))
        vals["journal_id"] = journal_id
        # Do not write a fiscal policy, payment method, settlement, taxes or
        # ledger values. The actual native invoice computes those as before.
        return vals
