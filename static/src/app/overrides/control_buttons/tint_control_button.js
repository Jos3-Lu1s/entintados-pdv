import { patch } from "@web/core/utils/patch";
import { _t } from "@web/core/l10n/translation";
import { ControlButtons } from "@point_of_sale/app/screens/product_screen/control_buttons/control_buttons";
import { TintBasePopup } from "@entintados_pdv/app/components/tint_base_popup/tint_base_popup";
import { makeAwaitable } from "@point_of_sale/app/utils/make_awaitable_dialog";
import { runTintFlow } from "@entintados_pdv/app/utils/tint_flow";
import { isTintedBase } from "@entintados_pdv/app/utils/tint_order";

patch(ControlButtons.prototype, {
    clickRefund() {
        this.notification.add(_t("La opción de reembolso está bloqueada en el punto de venta."), { type: "warning" });
        return false;
    },
    get isTintEnabled() {
        return !this.pos.config.module_pos_restaurant;
    },

    async onClickTint() {
        if (!this.isTintEnabled || !this.pos.requireCustomer()) {
            return;
        }

        const order = this.pos.getOrder();
        const bases = this.pos.models["product.product"].getAll().filter((product) => {
            const template = product.product_tmpl_id;
            return template?.tint_role === "base" &&
                template.tint_base_type_id && template.tint_size_id;
        });
        if (!bases.length) {
            this.notification.add(
                _t("No hay bases con tipo y presentación configurados para entintar."),
                { type: "warning" }
            );
            return;
        }

        const options = {
            search: { query: "" },
            bases: bases.sort((a, b) => a.display_name.localeCompare(b.display_name)).map((product) => ({
                id: product.id,
                label: product.display_name,
                description: [
                    product.product_tmpl_id.tint_base_type_id.name,
                    product.product_tmpl_id.tint_size_id.name,
                ].filter(Boolean).join(" · "),
                item: product,
            })),
        };

        let goBack;
        do {
            goBack = false;
            const baseProduct = await makeAwaitable(this.dialog, TintBasePopup, options);
            if (!baseProduct || this.pos.getOrder() !== order) {
                return;
            }
            const line = order.getSelectedOrderline();
            const replaceLine = line?.product_id === baseProduct &&
                line.qty > 0 && !isTintedBase(line) &&
                !line.isPartOfCombo() && !line.refunded_orderline_id ? line : null;
            await runTintFlow(this, {
                baseProduct,
                replaceLine,
                qty: replaceLine?.qty || 1,
                onBack: () => { goBack = true; },
            });
        } while (goBack && this.pos.getOrder() === order);
    },
});
