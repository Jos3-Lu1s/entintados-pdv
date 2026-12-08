import { patch } from "@web/core/utils/patch";
import { _t } from "@web/core/l10n/translation";
import { downloadFile } from "@web/core/network/download";
import { ClosePosPopup } from "@point_of_sale/app/components/popups/closing_popup/closing_popup";
import { SelectionPopup } from "@point_of_sale/app/components/popups/selection_popup/selection_popup";
import { makeAwaitable } from "@point_of_sale/app/utils/make_awaitable_dialog";

patch(ClosePosPopup.prototype, {
    get openingCashBreakdown() {
        const cash = this.props.default_cash_details;
        if (!cash || !Number.isFinite(cash.opening)) {
            return null;
        }
        const utils = this.env.utils;
        const counted = this.state.payments[cash.id]?.counted;
        const total = counted != null && utils.isValidFloat(counted) ? utils.parseValidFloat(counted) : NaN;
        const valid = Number.isFinite(total);
        return {
            total: valid ? utils.formatCurrency(total) : "—",
            opening: utils.formatCurrency(cash.opening),
            net: valid ? utils.formatCurrency(total - cash.opening) : "—",
        };
    },

    async downloadDailyCashCut() {
        const kind = await makeAwaitable(this.dialog, SelectionPopup, {
            title: _t("Venta diaria"),
            list: [
                { id: "general", label: _t("Corte de caja general"), item: "general" },
                { id: "detail", label: _t("Corte de caja detallado"), item: "detail" },
            ],
        });
        if (!kind) {
            return;
        }
        const report = await this.pos.data.call("pos.session", "download_daily_cash_cut", [
            [this.pos.session.id], kind,
        ]);
        await downloadFile(`data:application/pdf;base64,${report.pdf}`, report.filename, "application/pdf");
    },
});
