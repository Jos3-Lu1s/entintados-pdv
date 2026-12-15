import { useState } from "@odoo/owl";
import { Dropdown } from "@web/core/dropdown/dropdown";
import { DropdownItem } from "@web/core/dropdown/dropdown_item";
import { registry } from "@web/core/registry";
import { useService } from "@web/core/utils/hooks";
import { formatDate } from "@web/core/l10n/dates";
import { _t } from "@web/core/l10n/translation";
import { ListController } from "@web/views/list/list_controller";
import { listView } from "@web/views/list/list_view";

const dateFilterName = "commission_payment_date_range";

class CommissionReportController extends ListController {
    static template = "entintados_pdv.CommissionReport";
    static components = { ...ListController.components, Dropdown, DropdownItem };

    setup() {
        super.setup();
        this.commissionOrm = useService("orm");
        this.commissionAction = useService("action");
        this.commissionDates = useState({ from: "", to: "" });
    }

    get commissionDateFacet() {
        const search = this.env.searchModel;
        const groups = new Set(search.getSearchItems((item) => item.name === dateFilterName)
            .map((item) => item.groupId));
        return search.facets.find((facet) => groups.has(facet.groupId));
    }

    clearCommissionDates() {
        const facet = this.commissionDateFacet;
        if (facet) {
            this.env.searchModel.deactivateGroup(facet.groupId);
        }
    }

    applyCommissionDates(from, to) {
        this.clearCommissionDates();
        const domain = [];
        if (from) {
            domain.push(["osel_payment_date", ">=", from]);
        }
        if (to) {
            domain.push(["osel_payment_date", "<=", to]);
        }
        const start = from ? formatDate(luxon.DateTime.fromISO(from)) : "";
        const end = to ? formatDate(luxon.DateTime.fromISO(to)) : "";
        const description = start && end ? (start === end ? start : _t("%s a %s", start, end))
            : start ? _t("Desde %s", start) : _t("Hasta %s", end);
        this.env.searchModel.createNewFilters([{
            name: dateFilterName, description, domain: JSON.stringify(domain),
        }]);
    }

    selectCommissionPeriod(period) {
        const today = luxon.DateTime.local();
        this.applyCommissionDates(today.startOf(period).toISODate(), today.endOf(period).toISODate());
    }

    get canApplyCommissionDates() {
        const { from, to } = this.commissionDates;
        return Boolean((from || to) && (!from || !to || from <= to));
    }

    async exportCommissionReport() {
        const action = await this.commissionOrm.call("account.move", "action_export_osel_commissions", [[]], {
            context: { ...this.model.root.context, active_domain: this.env.searchModel.domain },
        });
        await this.commissionAction.doAction(action);
    }
}

registry.category("views").add("entintados_commission_report", {
    ...listView,
    Controller: CommissionReportController,
});
