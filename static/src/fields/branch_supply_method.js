import { registry } from "@web/core/registry";
import { SelectionField, selectionField } from "@web/views/fields/selection/selection_field";

class BranchSupplyMethod extends SelectionField {
    get options() {
        const options = super.options;
        return this.props.record.data.can_select_transfer
            ? options
            : options.filter(([value]) => value !== "transfer");
    }

    get string() {
        return super.options.find(([value]) => value === this.value)?.[1] || "";
    }
}

registry.category("fields").add("branch_supply_method", {
    ...selectionField,
    component: BranchSupplyMethod,
});
