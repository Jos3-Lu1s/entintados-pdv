/**
 * Icono y color del origen del precio y del badge del acuerdo o la promoción, iguales en Ventas
 * y en la caja. Sin dependencias de Odoo: lo cargan los dos bundles.
 */

const PRICELIST_OVERLAY = Object.freeze({ icon: "fa-list-alt", color: "text-info" });
const FIXED_PRICE_OVERLAY = Object.freeze({ icon: "fa-lock", color: "text-success" });

/**
 * Uno por valor de `PRICE_ORIGINS` (`utils/pricing_selection.py`). En los entintados y los
 * combos, `overlay` es el icono chico de lo que se aplicó encima de su cálculo: la regla de la
 * tarifa o el acuerdo de precio fijo.
 */
export const PRICE_ORIGIN_ICONS = {
    list: { icon: "fa-tag", color: "text-muted" },
    pricelist: { icon: "fa-list-alt", color: "text-info" },
    fixed_price: { icon: "fa-lock", color: "text-success" },
    manual: { icon: "fa-pencil", color: "text-warning" },
    combo: { icon: "fa-cubes", color: "text-primary" },
    combo_pricelist: { icon: "fa-cubes", color: "text-primary", overlay: PRICELIST_OVERLAY },
    combo_fixed_price: { icon: "fa-cubes", color: "text-primary", overlay: FIXED_PRICE_OVERLAY },
    tint: { icon: "fa-tint", color: "text-info" },
    tint_pricelist: { icon: "fa-tint", color: "text-info", overlay: PRICELIST_OVERLAY },
    tint_fixed_price: { icon: "fa-tint", color: "text-info", overlay: FIXED_PRICE_OVERLAY },
};

const TINT_ORIGINS = new Set(["tint", "tint_pricelist", "tint_fixed_price"]);
const COMBO_ORIGINS = new Set(["combo", "combo_pricelist", "combo_fixed_price"]);

export function isTintOrigin(key) {
    return TINT_ORIGINS.has(key);
}

export function isComboOrigin(key) {
    return COMBO_ORIGINS.has(key);
}

/** El acuerdo de precio fijo gana sobre la regla de la tarifa, como en el cálculo del precio. */
function originKey(prefix, { hasPricelistRule = false, hasAgreement = false } = {}) {
    if (hasAgreement) {
        return `${prefix}_fixed_price`;
    }
    return hasPricelistRule ? `${prefix}_pricelist` : prefix;
}

/** Clave del origen de un entintado: base más colorantes, con regla «Entintado» o con acuerdo. */
export function tintOriginKey(options) {
    return originKey("tint", options);
}

/** Clave del origen de un combo, la misma en el paquete y en sus productos. */
export function comboOriginKey(options) {
    return originKey("combo", options);
}

const PRICING_RULE_DISPLAY = {
    fixed_price: { icon: "fa-lock", color: "text-success" },
    promo: { icon: "fa-star", color: "text-primary" },
    manual: { icon: "fa-pencil", color: "text-warning" },
};

const AGREEMENT_DISPLAY = { icon: "fa-tag", color: "text-info" };
const NO_RULE_DISPLAY = { icon: "fa-tag", color: "" };

/** Icono y color del badge por `pricing_rule_type`: los mismos colores que el badge de Ventas. */
export function pricingRuleDisplay(pricingRuleType) {
    if (!pricingRuleType || pricingRuleType === "none") {
        return { ...NO_RULE_DISPLAY };
    }
    return { ...(PRICING_RULE_DISPLAY[pricingRuleType] || AGREEMENT_DISPLAY) };
}
