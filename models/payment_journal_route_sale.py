from contextlib import contextmanager
from contextvars import ContextVar
from typing import NamedTuple

from odoo import _, models
from odoo.exceptions import AccessError, ValidationError

from .sale_auto_invoice import SALE_INVOICE_LINE_SELECTION


# A private, invocation-local marker: no RPC context or persisted account.move field.
_DJ_BUCKET = "_osel_dj_sale_group_bucket"
_DJ_SALE_SCOPE = ContextVar("osel_dj_sale_scope", default=None)
_DJ_SUSPENDED = ContextVar("osel_dj_sale_suspended", default=False)


class _SaleScope(NamedTuple):
    cr: object
    uid: int
    order_ids: frozenset
    selected_company_ids: frozenset
    member_company_ids: frozenset
    final: bool


@contextmanager
def suspend_dj_sale_routing():
    token = _DJ_SUSPENDED.set(True)
    try:
        yield
    finally:
        _DJ_SUSPENDED.reset(token)


class SaleOrderPaymentJournalRoute(models.Model):
    _inherit = "sale.order"

    def _dj_sale_scope(self):
        scope = _DJ_SALE_SCOPE.get()
        if (scope is not None and not _DJ_SUSPENDED.get()
                and scope.cr is self.env.cr and scope.uid == self.env.uid
                and self.ids and set(self.ids).issubset(scope.order_ids)):
            return scope
        return None

    def _create_invoices(self, grouped=False, final=False, date=None):
        Route = self.env["osel.payment.journal.route"]
        if (_DJ_SUSPENDED.get() or not Route._dj_feature_enabled()
                or self.env.context.get("_sale_invoice_line_selection") is SALE_INVOICE_LINE_SELECTION):
            return super()._create_invoices(grouped=grouped, final=final, date=date)

        # Capture the original selected companies, before native with_company()
        # widens its context. Authorize the actual business records first.
        self.sudo(False).check_access("read")
        scope = _SaleScope(
            self.env.cr, self.env.uid, frozenset(self.ids),
            frozenset(self.env.companies.ids),
            frozenset(self.env.user._get_company_ids()), bool(final),
        )
        token = _DJ_SALE_SCOPE.set(scope)
        try:
            return super()._create_invoices(grouped=grouped, final=final, date=date)
        finally:
            _DJ_SALE_SCOPE.reset(token)

    def _dj_sale_is_special(self, scope):
        self.ensure_one()
        # Preserve cancellation/refactoring history, native down payments, returns,
        # and invoices applying a custom advance. Do not inspect others' orders.
        if self.state != "sale" or self.sale_cancellation_pending:
            return True
        if self.sudo().invoice_ids.filtered(
            lambda move: move.state == "cancel" or move.move_type != "out_invoice" or move.is_advance_invoice
        ):
            return True
        lines = self._get_invoiceable_lines(final=scope.final).filtered(
            lambda line: not line.display_type
        )
        if not lines or any(line.is_downpayment or line.qty_to_invoice < 0 for line in lines):
            return True
        if self.sale_advance_enabled and self.env["account.move"].sudo()._available_sale_advances(
            self.company_id, self.currency_id, self.partner_invoice_id.commercial_partner_id,
        ):
            return True
        return False

    def _prepare_invoice(self):
        vals = super()._prepare_invoice()
        scope = self._dj_sale_scope()
        if scope is None:
            return vals
        self.ensure_one()
        # A numeric bucket on every in-scope dictionary keeps native sorting total.
        # 0 means native fallback; a positive ID means a resolved journal.
        vals[_DJ_BUCKET] = 0
        company = self.company_id
        if (company.id not in scope.selected_company_ids
                or company.id not in scope.member_company_ids):
            raise AccessError(_("La compañía de la operación no está autorizada y activa."))
        if vals.get("move_type") != "out_invoice" or self._dj_sale_is_special(scope):
            return vals
        commercial_scope = "direct" if self._is_direct_seller_order() else "standard"
        journal_id = self.env["osel.payment.journal.route"]._dj_resolve_journal_id(
            company_id=company.id, commercial_scope=commercial_scope,
            payment_policy=vals.get("l10n_mx_edi_payment_policy"),
            currency_id=vals.get("currency_id"),
        )
        if not journal_id:
            return vals
        if vals.get("company_id") != company.id or vals.get("currency_id") != self.currency_id.id:
            raise ValidationError(_("La factura no corresponde a la compañía o moneda del pedido."))
        if commercial_scope == "direct" and self.warehouse_id != company.direct_seller_warehouse_id:
            raise ValidationError(_("El almacén del pedido no corresponde a ventas directas."))
        # Native final invoicing can switch negative totals to a refund. Preserve
        # those cases, including price/discount combinations, without rerouting.
        lines = self._get_invoiceable_lines(final=scope.final).filtered(lambda line: not line.display_type)
        tax = self.env["account.tax"]
        base_lines = [
            line._prepare_base_line_for_taxes_computation(quantity=line.qty_to_invoice)
            for line in lines
        ]
        tax._add_tax_details_in_base_lines(base_lines, company)
        tax._round_base_lines_tax_details(base_lines, company)
        total = tax._get_tax_totals_summary(base_lines, self.currency_id, company)["total_amount_currency"]
        if self.currency_id.compare_amounts(total, 0) <= 0:
            return vals

        # Never overwrite an explicit conflicting journal. This conservative
        # policy is provisional until Osel accepts the configured behavior.
        for explicit in (vals.get("journal_id"), self.env.context.get("default_journal_id")):
            if explicit and (type(explicit) is not int or explicit != journal_id):
                raise ValidationError(_("El diario indicado no coincide con la distribución de diarios configurada."))
        vals["journal_id"] = journal_id
        vals[_DJ_BUCKET] = journal_id
        return vals

    def _get_invoice_grouping_keys(self):
        keys = super()._get_invoice_grouping_keys()
        if self._dj_sale_scope() is None:
            return keys
        return [*keys, _DJ_BUCKET]

    def _create_account_invoices(self, invoice_vals_list, final):
        if self._dj_sale_scope() is None:
            return super()._create_account_invoices(invoice_vals_list, final)
        cleaned = []
        for values in invoice_vals_list:
            bucket = values.get(_DJ_BUCKET)
            if (type(bucket) is not int or bucket < 0
                    or (bucket and values.get("journal_id") != bucket)):
                raise ValidationError(_("No se pudo verificar la agrupación de diarios de la factura."))
            cleaned.append({key: value for key, value in values.items() if key != _DJ_BUCKET})
        return super()._create_account_invoices(cleaned, final)

    def action_prepare_advance_invoice(self):
        with suspend_dj_sale_routing():
            return super().action_prepare_advance_invoice()

    def action_prepare_reinvoice(self):
        with suspend_dj_sale_routing():
            return super().action_prepare_reinvoice()
