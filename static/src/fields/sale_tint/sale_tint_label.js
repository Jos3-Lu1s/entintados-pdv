import { patch } from "@web/core/utils/patch";
import { SaleOrderLineProductField } from "@sale/js/sale_product_field";
import { formatMonetary } from "@web/views/fields/formatters";

// Keep the native base label. The secondary label contains only the frozen color.
patch(SaleOrderLineProductField.prototype, {
    get label() {
        return this.props.record.data.tint_display_name
            ? this.props.record.data.tint_color_description || ""
            : super.label;
    },

    get m2oProps() {
        const props = super.m2oProps;
        return this.props.record.data.tint_display_name && props.value
            ? { ...props, readonly: true }
            : props;
    },

    get tintPriceRange() {
        const { tint_display_name, presentation_price_min, presentation_price_max, currency_id } =
            this.props.record.data;
        if (!tint_display_name || (!presentation_price_min && !presentation_price_max)) {
            return null;
        }
        const currencyId = currency_id?.id || this.props.record.model?.root?.data.currency_id?.id;
        return {
            minimum: presentation_price_min ? formatMonetary(presentation_price_min, { currencyId }) : "",
            maximum: presentation_price_max ? formatMonetary(presentation_price_max, { currencyId }) : "",
        };
    },
});
