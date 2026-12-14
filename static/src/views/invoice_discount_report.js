import { Component } from "@odoo/owl";
import { DropdownItem } from "@web/core/dropdown/dropdown_item";
import { download } from "@web/core/network/download";
import { registry } from "@web/core/registry";
import { STATIC_ACTIONS_GROUP_NUMBER } from "@web/search/action_menus/action_menus";
import { listView } from "@web/views/list/list_view";
import { useService } from "@web/core/utils/hooks";
import { standardFieldProps } from "@web/views/fields/standard_field_props";

const REPORT_MODEL = "invoice.discount.report";

/** Enlace a la factura o al producto de la fila; Ctrl/Cmd + clic lo abre en otra pestaña. */
class InvoiceReportRecordLink extends Component {
    static template = "entintados_pdv.InvoiceReportRecordLink";
    static props = { ...standardFieldProps, action: { type: String } };

    setup() {
        this.orm = useService("orm");
        this.actionService = useService("action");
    }

    get value() {
        return this.props.record.data[this.props.name];
    }

    get href() {
        const relation = this.props.record.fields[this.props.name].relation;
        return `/odoo/${relation}/${this.value.id}`;
    }

    async openRecord(event) {
        event.stopPropagation();
        if (event.ctrlKey || event.metaKey || event.shiftKey || event.altKey) {
            return;
        }
        event.preventDefault();
        const action = await this.orm.call(REPORT_MODEL, this.props.action, [[this.props.record.resId]]);
        await this.actionService.doAction(action);
    }
}

registry.category("fields").add("invoice_report_record_link", {
    component: InvoiceReportRecordLink,
    supportedTypes: ["many2one"],
    extractProps: ({ options }) => ({ action: options.action }),
});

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
