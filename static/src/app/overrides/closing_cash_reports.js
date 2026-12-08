import { patch } from "@web/core/utils/patch";
import { _t } from "@web/core/l10n/translation";
import { downloadFile } from "@web/core/network/download";
import { ClosePosPopup } from "@point_of_sale/app/components/popups/closing_popup/closing_popup";
import { SelectionPopup } from "@point_of_sale/app/components/popups/selection_popup/selection_popup";
import { makeAwaitable } from "@point_of_sale/app/utils/make_awaitable_dialog";

patch(ClosePosPopup.prototype, {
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
