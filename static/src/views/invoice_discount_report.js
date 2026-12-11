import { Component } from "@odoo/owl";
import { DropdownItem } from "@web/core/dropdown/dropdown_item";
import { download } from "@web/core/network/download";
import { registry } from "@web/core/registry";
import { STATIC_ACTIONS_GROUP_NUMBER } from "@web/search/action_menus/action_menus";
import { listView } from "@web/views/list/list_view";

const REPORT_MODEL = "invoice.discount.report";

registry.category("views").add("invoice_discount_report_list", { ...listView });

/** Descarga en Excel todas las filas del filtro actual cuando no hay selección. */
class InvoiceDiscountReportExport extends Component {
    static template = "entintados_pdv.InvoiceDiscountReportExport";
    static components = { DropdownItem };
    static props = {};

    downloadExcel() {
        return download({
            url: "/entintados_pdv/invoice-discounts/xlsx",
            data: {
                domain: JSON.stringify(this.env.searchModel.domain),
                companies: JSON.stringify(this.env.model.root.context.allowed_company_ids || []),
            },
        });
    }
}

registry.category("cogMenu").add("invoice-discount-report-export", {
    Component: InvoiceDiscountReportExport,
    groupNumber: STATIC_ACTIONS_GROUP_NUMBER,
    isDisplayed: (env) => env.config.viewType === "list" &&
        env.model.root.resModel === REPORT_MODEL && !env.model.root.selection.length,
}, { sequence: 20 });
