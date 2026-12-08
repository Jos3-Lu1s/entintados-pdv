import { registry } from "@web/core/registry";
import { Many2OneField, buildM2OFieldDescription } from "@web/views/fields/many2one/many2one_field";

class BranchWarehouseRoute extends Many2OneField {
    get m2oProps() {
        const props = super.m2oProps;
        const routeName = this.props.record.data.route_name;
        if (routeName && (props.value?.id || this.props.readonly)) {
            return {
                ...props,
                value: { id: props.value?.id || false, display_name: routeName },
            };
        }
        return props;
    }
}

registry.category("fields").add("branch_warehouse_route", buildM2OFieldDescription(BranchWarehouseRoute));
