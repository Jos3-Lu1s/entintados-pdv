import { patch } from "@web/core/utils/patch";
import { OpeningControlPopup } from "@point_of_sale/app/components/popups/opening_control_popup/opening_control_popup";

patch(OpeningControlPopup.prototype, {
    setup() {
        super.setup();
        if (this.cashMethodCount) {
            this.state.openingCash = this.env.utils.formatCurrency(this.fixedOpeningCash, false);
        }
    },

    async confirm() {
        await super.confirm(...arguments);
        if (this.cashMethodCount && this.pos.session.state === "opened") {
            this.pos.session.cash_register_balance_start = this.fixedOpeningCash;
        }
    },

    get fixedOpeningCash() {
        const amount = this.pos.session.fixed_opening_cash;
        return Number.isFinite(amount) && amount > 0 ? amount : 2000;
    },
});
