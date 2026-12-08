import { Component, useState } from "@odoo/owl";
import { Dialog } from "@web/core/dialog/dialog";
import { _t } from "@web/core/l10n/translation";

function normalizeSearch(text) {
    return text.toLowerCase().normalize("NFD").replace(/\p{Diacritic}/gu, "");
}

export class TintBasePopup extends Component {
    static template = "entintados_pdv.TintBasePopup";
    static components = { Dialog };
    static props = { bases: Array, search: Object, getPayload: Function, close: Function };
    title = _t("Selecciona una base de pintura");

    setup() {
        this.search = useState(this.props.search);
    }

    get matchingBases() {
        const words = normalizeSearch(this.search.query).trim().split(/\s+/);
        return this.props.bases.filter(({ label, description }) => {
            const text = normalizeSearch(`${label} ${description}`);
            return words.every((word) => text.includes(word));
        });
    }

    select(base) {
        this.props.getPayload(base.item);
        this.props.close();
    }
}
