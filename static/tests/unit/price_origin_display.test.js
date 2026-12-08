import { describe, expect, test } from "@odoo/hoot";
import {
    comboOriginKey,
    isComboOrigin,
    isTintOrigin,
    PRICE_ORIGIN_ICONS,
    pricingRuleDisplay,
    tintOriginKey,
} from "@entintados_pdv/common/price_origin_display";

const PRICE_ORIGINS = [
    "list",
    "pricelist",
    "fixed_price",
    "manual",
    "combo",
    "combo_pricelist",
    "combo_fixed_price",
    "tint",
    "tint_pricelist",
    "tint_fixed_price",
];

describe("entintados_pdv: price_origin_display", () => {
    test("un icono por cada valor de la selección de Ventas", () => {
        expect(Object.keys(PRICE_ORIGIN_ICONS).sort()).toEqual([...PRICE_ORIGINS].sort());
        expect(PRICE_ORIGIN_ICONS.combo).toEqual({ icon: "fa-cubes", color: "text-primary" });
    });

    test("ícono doble solo en entintados y combos con tarifa o acuerdo", () => {
        const withOverlay = Object.keys(PRICE_ORIGIN_ICONS).filter((key) => PRICE_ORIGIN_ICONS[key].overlay);
        expect(withOverlay.sort()).toEqual(
            ["combo_fixed_price", "combo_pricelist", "tint_fixed_price", "tint_pricelist"]
        );
        expect(PRICE_ORIGIN_ICONS.tint_pricelist).toEqual({
            icon: "fa-tint",
            color: "text-info",
            overlay: { icon: "fa-list-alt", color: "text-info" },
        });
        expect(PRICE_ORIGIN_ICONS.combo_fixed_price).toEqual({
            icon: "fa-cubes",
            color: "text-primary",
            overlay: { icon: "fa-lock", color: "text-success" },
        });
    });

    test("claves de entintado", () => {
        expect(tintOriginKey({})).toBe("tint");
        expect(tintOriginKey({ hasPricelistRule: true })).toBe("tint_pricelist");
        expect(tintOriginKey({ hasAgreement: true })).toBe("tint_fixed_price");
        expect(tintOriginKey({ hasPricelistRule: true, hasAgreement: true })).toBe("tint_fixed_price");
        expect(tintOriginKey()).toBe("tint");
    });

    test("claves de combo", () => {
        expect(comboOriginKey({})).toBe("combo");
        expect(comboOriginKey({ hasPricelistRule: true })).toBe("combo_pricelist");
        expect(comboOriginKey({ hasAgreement: true })).toBe("combo_fixed_price");
        expect(comboOriginKey({ hasPricelistRule: true, hasAgreement: true })).toBe("combo_fixed_price");
    });

    test("familias de claves", () => {
        expect(PRICE_ORIGINS.filter(isTintOrigin)).toEqual(["tint", "tint_pricelist", "tint_fixed_price"]);
        expect(PRICE_ORIGINS.filter(isComboOrigin)).toEqual(["combo", "combo_pricelist", "combo_fixed_price"]);
    });

    test("precio fijo en verde", () => {
        expect(pricingRuleDisplay("fixed_price")).toEqual({ icon: "fa-lock", color: "text-success" });
    });

    test("promoción en morado", () => {
        expect(pricingRuleDisplay("promo")).toEqual({ icon: "fa-star", color: "text-primary" });
    });

    test("manual en naranja", () => {
        expect(pricingRuleDisplay("manual")).toEqual({ icon: "fa-pencil", color: "text-warning" });
    });

    test("acuerdos en azul", () => {
        for (const type of ["product", "line", "scheme", "global"]) {
            expect(pricingRuleDisplay(type)).toEqual({ icon: "fa-tag", color: "text-info" });
        }
    });

    test("sin acuerdo, sin color", () => {
        expect(pricingRuleDisplay("none")).toEqual({ icon: "fa-tag", color: "" });
        expect(pricingRuleDisplay(false)).toEqual({ icon: "fa-tag", color: "" });
        expect(pricingRuleDisplay(undefined)).toEqual({ icon: "fa-tag", color: "" });
    });
});
