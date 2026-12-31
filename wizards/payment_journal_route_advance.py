from odoo import models

from ..models.payment_journal_route_sale import suspend_dj_sale_routing


class SaleInvoiceAdvancePaymentJournalRoute(models.TransientModel):
    _inherit = "sale.invoice.advance"

    def _create_requested_invoice(self):
        with suspend_dj_sale_routing():
            return super()._create_requested_invoice()
