import { beforeEach, describe, expect, test } from "@odoo/hoot";
import { allowTranslations, patchWithCleanup } from "@web/../tests/web_test_helpers";
import { localization } from "@web/core/l10n/localization";
import { tintEffectiveAgreement } from "@entintados_pdv/app/utils/agreement_rules";
import { PosOrderline } from "@point_of_sale/app/models/pos_order_line";
import {
    addTintedBaseToOrder,
    applyTintPriceOrigin,
    colorLabel,
    computeTintedPriceDetails,
    refreshTintedBaseOrigin,
    repriceTintedBase,
    syncTintColorantsOrigin,
    TINT_PRICE_LABEL,
    tintBaseShare,
    tintedProductName,
    tintLabel,
    tintPriceOrigin,
} from "@entintados_pdv/app/utils/tint_order";

// Mismos datos que `TestTintPricelistPrice.test_same_price_as_pos` en Python: base 200,
// colorantes 25 puntos a 2 y 20 puntos a 1.5 (lista 280), regla -10 % de la base y el
// color, rango 150-260. Ventas y caja cobran 252.

const line = { id: 1, name: "Vinílica" };
const gallon = { id: 2, name: "Galón" };
const pos = {
    models: {
        "lines.product.presentation": {
            getAll: () => [{ line_id: line, presentation_id: gallon, price_min: 150, price_max: 260 }],
        },
    },
};
const base = { id: 5, lst_price: 200, product_tmpl_id: { id: 50, lines_product_id: line, tint_size_id: gallon } };
const doses = [
    { points: 25, colorant: { id: 8, lst_price: 2 } },
    { points: 20, colorant: { id: 9, lst_price: 1.5 } },
];

const money = (amount) => `$ ${amount.toFixed(2)}`;
const withoutSpaces = (text) => text.replace(/\s/g, "");
const LIST_CHAIN = "Base $ 200.00 + colorantes $ 80.00 = $ 280.00";

function tintedLine(extra = {}) {
    return {
        product_id: base,
        qty: 1,
        tint_color_id: { id: 60, gallery_id: { id: 30 } },
        combo_line_ids: [
            { is_tint_colorant: true, product_id: doses[0].colorant, unit_points: 25 },
            { is_tint_colorant: true, product_id: doses[1].colorant, unit_points: 20 },
        ],
        ...extra,
    };
}

function pricelist(items) {
    const record = { id: 7, name: "Sucursal" };
    record.item_ids = items.map((item) => ({
        pricelist_id: record,
        display_applied_on: "4_entintado",
        tint_base_product_id: base,
        tint_color_id: { id: 60 },
        ...item,
    }));
    return record;
}

describe("entintados_pdv: precio del entintado en la caja", () => {
    // Sin entorno las traducciones no se cargan y los textos de `_t` no se pueden leer.
    beforeEach(allowTranslations);

    test("mismo precio que Ventas con la regla de la tarifa", () => {
        const list = pricelist([
            { id: 1, name: "Entintado: base + Azul", compute_price: "percentage", percent_price: 10 },
        ]);
        const details = computeTintedPriceDetails(pos, base, null, null, doses, { pricelist: list, colorId: 60 });
        expect(details.listPrice).toBe(280);
        expect(details.finalPrice).toBe(252);
        expect(details.status).toBe("normal");
    });

    test("paridad con Ventas: el colorante en onzas se cobra por punto", () => {
        // Mismos datos que `test_ounce_colorant_same_price_as_pos` en Python: base 200,
        // 24 puntos de un colorante a 96 la onza (2 por punto).
        const colorant = { id: 8, lst_price: 96, product_tmpl_id: { uom_id: { factor: 48 } } };
        const ounceDoses = [{ points: 24, colorant }];
        const details = computeTintedPriceDetails(pos, base, null, null, ounceDoses, { colorId: 60 });
        expect(details.colorantsPrice).toBe(48);
        expect(details.listPrice).toBe(248);
        expect(details.finalPrice).toBe(248);

        const children = [{ is_tint_colorant: true, product_id: colorant, unit_points: 24 }];
        expect(tintBaseShare(tintedLine({ combo_line_ids: children }))).toBe(200 / 248);
    });

    test("la regla de base y color toma el color de la fórmula", () => {
        const list = pricelist([
            { id: 1, name: "Entintado: base + Rojo", compute_price: "percentage", percent_price: 10,
              tint_color_id: { id: 61 } },
            { id: 2, name: "Entintado: base + Azul", compute_price: "percentage", percent_price: 20 },
        ]);
        const formula = { id: 70, gallery_id: { id: 30 }, color_id: { id: 60 } };
        const blue = computeTintedPriceDetails(pos, base, formula, null, doses, { pricelist: list });
        expect(blue.pricelistRule.id).toBe(2);
        expect(blue.finalPrice).toBe(224);

        const red = computeTintedPriceDetails(pos, base, { ...formula, color_id: { id: 61 } }, null, doses, {
            pricelist: list,
        });
        expect(red.pricelistRule.id).toBe(1);

        const green = computeTintedPriceDetails(pos, base, { ...formula, color_id: { id: 62 } }, null, doses, {
            pricelist: list,
        });
        expect(green.pricelistRule).toBe(null);
        expect(green.finalPrice).toBe(260);

        // Una regla para todo entintado cubre el color sin regla propia.
        const withGeneral = pricelist([
            ...list.item_ids,
            { id: 3, name: "Entintado: Todos", compute_price: "percentage", percent_price: 5,
              tint_base_product_id: false, tint_color_id: false },
        ]);
        const greenGeneral = computeTintedPriceDetails(pos, base, { ...formula, color_id: { id: 62 } }, null, doses, {
            pricelist: withGeneral,
        });
        expect(greenGeneral.pricelistRule.id).toBe(3);
        expect(greenGeneral.finalPrice).toBe(260);
        expect(computeTintedPriceDetails(pos, base, formula, null, doses, { pricelist: withGeneral }).pricelistRule.id)
            .toBe(2);

        // La regla es de la variante base: otra base con el mismo color no la toma.
        const otherBase = { ...base, id: 6 };
        expect(computeTintedPriceDetails(pos, otherBase, formula, null, doses, { pricelist: list }).pricelistRule)
            .toBe(null);

        // «Liquidar» en caja no tiene la fórmula: el color llega del snapshot.
        const settled = computeTintedPriceDetails(pos, base, null, null, doses, { pricelist: list, colorId: 60 });
        expect(settled.pricelistRule.id).toBe(2);
    });

    test("la base entintada del ticket sigue a la tarifa del pedido", () => {
        const blue = { id: 60, gallery_id: { id: 30 } };
        const tinted = {
            product_id: base,
            qty: 1,
            tint_color_id: blue,
            combo_line_ids: [
                { is_tint_colorant: true, product_id: doses[0].colorant, unit_points: 25 },
                { is_tint_colorant: true, product_id: doses[1].colorant, unit_points: 20 },
            ],
        };
        const half = pricelist([
            { id: 1, name: "Entintado: base + Azul", compute_price: "percentage", percent_price: 50 },
        ]);
        const tenOff = pricelist([
            { id: 2, name: "Entintado: base + Azul", compute_price: "percentage", percent_price: 10 },
        ]);

        expect(repriceTintedBase(pos, { pricelist_id: half }, tinted).finalPrice).toBe(150);
        expect(repriceTintedBase(pos, { pricelist_id: tenOff }, tinted).finalPrice).toBe(252);
        expect(repriceTintedBase(pos, { pricelist_id: false }, tinted).finalPrice).toBe(260);
    });

    test("la base con precio tecleado o sin color conserva su precio", () => {
        const list = pricelist([{ id: 1, compute_price: "percentage", percent_price: 50 }]);
        const tinted = {
            product_id: base,
            qty: 1,
            tint_color_id: { id: 60, gallery_id: { id: 30 } },
            combo_line_ids: [{ is_tint_colorant: true, product_id: doses[0].colorant, unit_points: 25 }],
        };
        expect(repriceTintedBase(pos, { pricelist_id: list }, tinted).finalPrice).toBe(150);
        expect(repriceTintedBase(pos, { pricelist_id: list }, { ...tinted, price_type: "manual", price_origin: "manual" }))
            .toBe(false);
        expect(repriceTintedBase(pos, { pricelist_id: list }, { ...tinted, tint_color_id: false })).toBe(false);
    });

    test("un refresco del ticket no borra el precio tecleado del entintado", () => {
        const typed = {
            product_id: base,
            qty: 1,
            price_type: "manual",
            price_origin: "manual",
            price_origin_label: "Precio manual",
            tint_color_id: { id: 60, gallery_id: { id: 30 } },
            combo_line_ids: [{ is_tint_colorant: true, product_id: doses[0].colorant, unit_points: 25 }],
        };
        refreshTintedBaseOrigin(typed);
        expect(typed.price_origin).toBe("manual");
        expect(typed.price_origin_label).toBe("Precio manual");
        const list = pricelist([{ id: 1, compute_price: "percentage", percent_price: 50 }]);
        expect(repriceTintedBase(pos, { pricelist_id: list }, typed)).toBe(false);

        const unlabeled = { price_type: "manual", price_origin: "fixed_price" };
        refreshTintedBaseOrigin(unlabeled);
        expect(unlabeled.price_origin).toBe("tint");
        expect(unlabeled.price_origin_label).toBe(TINT_PRICE_LABEL);
    });

    test("sin tarifa vale el precio de lista ajustado al rango", () => {
        const details = computeTintedPriceDetails(pos, base, null, null, doses, { pricelist: false });
        expect(details.finalPrice).toBe(260);
        expect(details.status).toBe("adjusted_max");
    });

    test("origen sin regla: base más colorantes ajustado al rango", () => {
        const details = computeTintedPriceDetails(pos, base, null, null, doses, { pricelist: false });
        expect(tintPriceOrigin(details, { formatMoney: money })).toEqual({
            key: "tint",
            label: `${LIST_CHAIN} → Ajustado al máximo de la presentación: $ 260.00`,
        });
    });

    test("origen con regla de la tarifa: el doble cálculo", () => {
        const list = pricelist([
            { id: 1, name: "Entintado: base + Azul", compute_price: "percentage", percent_price: 10 },
        ]);
        const details = computeTintedPriceDetails(pos, base, null, null, doses, { pricelist: list, colorId: 60 });
        expect(tintPriceOrigin(details, { formatMoney: money, pricelist: list })).toEqual({
            key: "tint_pricelist",
            label: `${LIST_CHAIN} → Tarifa «Sucursal», regla «Entintado: base + Azul»: $ 252.00`,
        });

        const half = pricelist([{ id: 2, name: "Mitad", compute_price: "percentage", percent_price: 50 }]);
        const adjusted = computeTintedPriceDetails(pos, base, null, null, doses, { pricelist: half, colorId: 60 });
        expect(tintPriceOrigin(adjusted, { formatMoney: money, pricelist: half }).label).toBe(
            `${LIST_CHAIN} → Tarifa «Sucursal», regla «Mitad»: $ 140.00 → Ajustado al mínimo de la presentación: $ 150.00`
        );
    });

    test("origen con regla de precio fijo: sin ajuste al rango", () => {
        const list = pricelist([{ id: 1, name: "Fijo", compute_price: "fixed", fixed_price: 300 }]);
        const details = computeTintedPriceDetails(pos, base, null, null, doses, { pricelist: list, colorId: 60 });
        expect(tintPriceOrigin(details, { formatMoney: money, pricelist: list })).toEqual({
            key: "tint_pricelist",
            label: `${LIST_CHAIN} → Tarifa «Sucursal», regla «Fijo» (precio fijo): $ 300.00`,
        });
    });

    test("origen con acuerdo de entintado de precio fijo", () => {
        const details = {
            isFixedPrice: true, basePrice: 200, colorantsPrice: 80, listPrice: 280,
            theoreticalPrice: 500, finalPrice: 500, status: "normal", pricelistRule: null,
        };
        expect(tintPriceOrigin(details, { formatMoney: money })).toEqual({
            key: "tint_fixed_price",
            label: "Precio fijo de acuerdo del entintado: $ 500.00",
        });
    });

    test("los colorantes copian el origen de su base", () => {
        const list = pricelist([
            { id: 1, name: "Entintado: base + Azul", compute_price: "percentage", percent_price: 10 },
        ]);
        const tinted = tintedLine();
        const order = { pricelist_id: list };
        applyTintPriceOrigin(tinted, repriceTintedBase(pos, order, tinted), { formatMoney: money, pricelist: list });
        expect(tinted.price_origin).toBe("tint_pricelist");
        for (const child of tinted.combo_line_ids) {
            expect(child.price_origin).toBe("tint_pricelist");
            expect(child.price_origin_label).toBe(tinted.price_origin_label);
        }

        // Al cambiar a una tarifa sin regla, base y colorantes vuelven a la gota sola.
        applyTintPriceOrigin(tinted, repriceTintedBase(pos, { pricelist_id: false }, tinted), { formatMoney: money });
        expect(tinted.combo_line_ids.map((child) => child.price_origin)).toEqual(["tint", "tint"]);
    });

    test("el precio tecleado de la base sigue manual y sus colorantes también", () => {
        const typed = tintedLine({ price_type: "manual", price_origin: "manual", price_origin_label: "Precio manual" });
        refreshTintedBaseOrigin(typed);
        expect(typed.price_origin).toBe("manual");
        expect(typed.combo_line_ids.map((child) => child.price_origin)).toEqual(["manual", "manual"]);

        const kept = tintedLine({ price_origin: "tint_pricelist", price_origin_label: "Cadena" });
        refreshTintedBaseOrigin(kept);
        expect(kept.price_origin).toBe("tint_pricelist");
        expect(kept.price_origin_label).toBe("Cadena");

        const lone = tintedLine();
        lone.price_origin = "tint_fixed_price";
        lone.price_origin_label = "Acuerdo";
        syncTintColorantsOrigin(lone);
        expect(lone.combo_line_ids.map((child) => child.price_origin_label)).toEqual(["Acuerdo", "Acuerdo"]);
    });

    test("paridad con Ventas: misma clave y misma leyenda", () => {
        // `TestTintPricelistPrice.test_same_price_origin_as_pos` en Python, con los mismos
        // nombres de tarifa y regla. Cada lado formatea la moneda con su utilería: se compara
        // sin espacios.
        const list = { id: 7, name: "Sucursal tarifa entintado" };
        list.item_ids = [{
            id: 1, pricelist_id: list, display_applied_on: "4_entintado",
            name: "Entintado: [TINT-PL-BASE] Base Deep Galón tarifa + [AZ-PL] Azul tarifa",
            tint_base_product_id: base, tint_color_id: { id: 60 },
            compute_price: "percentage", percent_price: 10,
        }];
        const details = computeTintedPriceDetails(pos, base, null, null, doses, { pricelist: list, colorId: 60 });
        const origin = tintPriceOrigin(details, { formatMoney: (amount) => `$\u00a0${amount.toFixed(2)}`, pricelist: list });
        expect(details.finalPrice).toBe(252);
        expect(origin.key).toBe("tint_pricelist");
        expect(withoutSpaces(origin.label)).toBe(withoutSpaces(
            "Base $ 200.00 + colorantes $ 80.00 = $ 280.00 → Tarifa «Sucursal tarifa entintado», " +
            "regla «Entintado: [TINT-PL-BASE] Base Deep Galón tarifa + [AZ-PL] Azul tarifa»: $ 252.00"
        ));
    });

    describe("acuerdo de entintado del cliente", () => {
        const partner = { id: 1, discount: 0.05 };
        const color = { id: 60, gallery_id: { id: 30 } };
        const otherColor = { id: 61, gallery_id: { id: 30 } };
        const tenPercent = () => pricelist([
            { id: 1, name: "Entintado: base + Azul", compute_price: "percentage", percent_price: 10 },
        ]);

        function posWith(rules, range = { price_min: 150, price_max: 260 }) {
            return {
                models: {
                    "lines.product.presentation": {
                        getAll: () => [{ line_id: line, presentation_id: gallon, ...range }],
                    },
                    "res.partner.discount.rule": { getAll: () => rules },
                },
            };
        }

        function agreement(values) {
            return { id: 90, partner_id: partner, applied_on: "0_product", product_id: base,
                     tint_color_id: color, discount: 0, fixed_price: 0, ...values };
        }

        test("el precio fijo gana sobre la tarifa y el rango", () => {
            const fixedPos = posWith([agreement({ rule_type: "fixed_price", fixed_price: 500 })]);
            const details = computeTintedPriceDetails(fixedPos, base, null, partner, doses, {
                pricelist: tenPercent(), colorId: color.id,
            });
            expect(details.finalPrice).toBe(500);
            expect(details.isFixedPrice).toBe(true);
            expect(details.pricelistRule).toBe(null);
            expect(tintPriceOrigin(details, { formatMoney: money }).key).toBe("tint_fixed_price");
        });

        test("el descuento va aparte: la tarifa y el rango fijan el precio", () => {
            const discountPos = posWith([agreement({ rule_type: "discount", discount: 10 })], {
                price_min: 260, price_max: 400,
            });
            const details = computeTintedPriceDetails(discountPos, base, null, partner, doses, {
                pricelist: tenPercent(), colorId: color.id,
            });
            // Lista 280, tarifa -10 % = 252, ajustado al mínimo 260; el 10 % no se recorta.
            expect(details.finalPrice).toBe(260);
            expect(details.status).toBe("adjusted_min");
            expect(details.agreement.type).toBe("discount");
            expect(details.agreement.discount).toBe(10);
            expect(details.agreement.originLabel).toBe("Entintado · 10%");
        });

        test("sin acuerdo con color: el descuento de la base va aparte, sin ajustar", () => {
            const baseRules = [
                { id: 92, partner_id: partner, applied_on: "1_line", rule_type: "discount",
                  line_id: line, fixed_price: 0, discount: 7 },
            ];
            const details = computeTintedPriceDetails(posWith(baseRules), base, null, partner, doses, {
                colorId: color.id,
            });
            expect(details.finalPrice).toBe(260);
            expect([details.agreement.originType, details.agreement.discount, details.agreement.scope])
                .toEqual(["line", 7, "base"]);
        });

        test("el precio fijo de la base entra a la lista y sigue la tarifa y el rango", () => {
            const fixedBase = [
                { id: 91, partner_id: partner, applied_on: "0_product", rule_type: "fixed_price",
                  product_id: base, fixed_price: 150, discount: 0 },
            ];
            // Lista 150 + 80 = 230; la tarifa -10 % deja 207; el rango 150-260 no la mueve.
            const details = computeTintedPriceDetails(posWith(fixedBase), base, null, partner, doses, {
                pricelist: tenPercent(), colorId: color.id,
            });
            expect([details.basePrice, details.listBasePrice, details.baseFixedPrice]).toEqual([150, 200, 150]);
            expect([details.listPrice, details.finalPrice, details.isFixedPrice]).toEqual([230, 207, false]);
            expect(details.agreement.type).toBe("base_fixed_price");
            const origin = tintPriceOrigin(details, { formatMoney: money, pricelist: tenPercent() });
            expect(origin.key).toBe("tint_pricelist");
            expect(origin.label.startsWith(
                "Base $ 150.00 (precio fijo de acuerdo) + colorantes $ 80.00 = $ 230.00 → "
            )).toBe(true);

            const minimum = computeTintedPriceDetails(
                posWith(fixedBase, { price_min: 280, price_max: 400 }), base, null, partner, doses,
                { colorId: color.id }
            );
            expect([minimum.finalPrice, minimum.status]).toEqual([280, "adjusted_min"]);

            const fixedRule = pricelist([{ id: 1, name: "Fijo", compute_price: "fixed", fixed_price: 250 }]);
            const pricelistFixed = computeTintedPriceDetails(posWith(fixedBase), base, null, partner, doses, {
                pricelist: fixedRule, colorId: color.id,
            });
            expect([pricelistFixed.finalPrice, pricelistFixed.status]).toEqual([250, "pricelist_fixed"]);
        });

        test("otro color toma el acuerdo de la base, no el del color", () => {
            const otherPos = posWith([agreement({ rule_type: "fixed_price", fixed_price: 500 })]);
            const details = computeTintedPriceDetails(otherPos, base, null, partner, doses, {
                colorId: otherColor.id,
            });
            expect(details.finalPrice).toBe(260);
            expect([details.agreement.originType, details.agreement.scope]).toEqual(["global", "order"]);
        });

        test("paridad con Ventas: acuerdo de entintado", () => {
            // `TestTintPricelistPrice.test_same_agreement_as_pos` en Python: base 200, colorantes
            // 50 puntos a 2 (lista 300), regla -10 % (270), rango 150-260 y acuerdo del 5 %.
            // Ventas y caja cobran 260 con 5 % de descuento.
            const parityPos = posWith([agreement({ rule_type: "discount", discount: 5 })]);
            const list = pricelist([{ id: 1, name: "Entintado", compute_price: "percentage", percent_price: 10 }]);
            const details = computeTintedPriceDetails(
                parityPos, base, null, partner, [{ points: 50, colorant: { id: 8, lst_price: 2 } }],
                { pricelist: list, colorId: color.id }
            );
            expect(details.listPrice).toBe(300);
            expect(details.finalPrice).toBe(260);
            expect(details.status).toBe("adjusted_max");
            expect(details.agreement.discount).toBe(5);
            expect(details.agreement.originType).toBe("tint");
            expect(details.agreement.originLabel).toBe("Entintado · 5%");
        });

        describe("paridad con Ventas: acuerdos de la base", () => {
            // `TestSaleTintBaseAgreements.test_same_base_*_as_pos` en Python: base 240,
            // colorantes 60 (lista 300) y regla -10 %.
            const parityBase = { ...base, lst_price: 240 };
            const parityDoses = [{ points: 12, colorant: { id: 8, lst_price: 5 } }];
            const parityList = () => pricelist([
                { id: 1, name: "Entintado", compute_price: "percentage", percent_price: 10, tint_base_product_id: parityBase, tint_color_id: false },
            ]);
            const baseRule = (values) => ({
                id: 95, partner_id: { id: 3, discount: 0 }, applied_on: "0_product", product_id: parityBase,
                discount: 0, fixed_price: 0, ...values,
            });
            const parityPartner = { id: 3, discount: 0 };
            const noRange = { price_min: 0, price_max: 0 };

            test("acuerdo de producto de la base del 10 %: 270 con 8 %", () => {
                const details = computeTintedPriceDetails(
                    posWith([baseRule({ rule_type: "discount", discount: 10 })], noRange),
                    parityBase, null, parityPartner, parityDoses, { pricelist: parityList(), colorId: color.id }
                );
                const share = details.listBasePrice / (details.listBasePrice + details.colorantsPrice);
                expect(details.finalPrice).toBe(270);
                expect(tintEffectiveAgreement(details.agreement, share).discount).toBe(8);
            });

            test("precio fijo de la base 200: 234 sin descuento", () => {
                const details = computeTintedPriceDetails(
                    posWith([baseRule({ rule_type: "fixed_price", fixed_price: 200 })], noRange),
                    parityBase, null, parityPartner, parityDoses, { pricelist: parityList(), colorId: color.id }
                );
                expect(details.finalPrice).toBe(234);
                expect([details.agreement.type, details.agreement.discount]).toEqual(["base_fixed_price", 0]);
            });
        });

        test("«Liquidar» toma el acuerdo del cliente del pedido de caja", () => {
            const fixedPos = posWith([agreement({ rule_type: "fixed_price", fixed_price: 500 })]);
            const order = { pricelist_id: tenPercent(), getPartner: () => partner };
            expect(repriceTintedBase(fixedPos, order, tintedLine()).finalPrice).toBe(500);
            expect(repriceTintedBase(fixedPos, { ...order, getPartner: () => null }, tintedLine()).finalPrice)
                .toBe(252);
        });
    });
});

describe("entintados_pdv: color del entintado en la caja", () => {
    beforeEach(allowTranslations);

    // Los mismos casos se prueban para Ventas y facturas en `test_tint_label.py`.
    test("texto del color y del entintado", () => {
        const name = "[1261G] GALON DE VINILICA MATE";
        for (const [code, color, expectedColor, expectedLabel] of [
            ["B0827", "AGUAMARINA", "[B0827] AGUAMARINA", `${name} + [B0827] AGUAMARINA`],
            ["B0827", false, "[B0827]", `${name} + [B0827]`],
            [false, "AGUAMARINA", "AGUAMARINA", `${name} + AGUAMARINA`],
            [false, false, "", name],
        ]) {
            expect(colorLabel(code, color)).toBe(expectedColor);
            expect(tintLabel(name, expectedColor)).toBe(expectedLabel);
        }
    });

    test("el nombre de la línea usa el color guardado, no la nota ni el catálogo", () => {
        const tinted = tintedLine({
            product_id: { ...base, default_code: "1261G", name: "Vinílica mate" },
            tint_color_code: "B0827",
            tint_color_name: "AGUAMARINA",
            tint_color_id: { id: 60, name: "Aguamarina renombrado" },
            customer_note: "+ [XYZ] brocha de regalo",
        });
        expect(tintedProductName(tinted)).toBe("[1261G] Vinílica mate + [B0827] AGUAMARINA");
    });

    test("agregar un entintado guarda el color y deja la nota libre", async () => {
        // El origen del precio se escribe con importes, que necesitan el formato regional.
        patchWithCleanup(localization, { decimalPoint: ".", thousandsSep: ",", grouping: [3, 0] });
        let values;
        const order = { getPartner: () => null, refreshOrderPricing() {} };
        const store = {
            getOrder: () => order,
            models: {
                ...pos.models,
                "tint.color": { get: (id) => ({ id }) },
                "tint.color.formula.line": { getAll: () => [] },
            },
            addLineToCurrentOrder: async (vals) => {
                values = vals;
                return { ...vals, combo_line_ids: [], setUnitPrice() {}, setCustomerNote: () => expect.step("note") };
            },
        };
        await addTintedBaseToOrder(store, {
            baseProduct: base,
            formula: { id: 3, color_id: { id: 60 }, line_ids: [] },
            color: { id: 60, code: "B0827", name: "AGUAMARINA" },
        });
        expect([values.tint_color_id.id, values.tint_color_code, values.tint_color_name]).toEqual([
            60, "B0827", "AGUAMARINA",
        ]);
        expect(values.customer_note || "").toBe("");
        expect.verifySteps([]);
    });

    test("dos colores de la misma base no se juntan en una línea", () => {
        // Recargada la caja, la línea solo conserva lo guardado en el servidor.
        const aqua = { product_id: base, tint_color_code: "B0827", tint_color_name: "AGUAMARINA" };
        const red = { product_id: base, tint_color_code: "B0001", tint_color_name: "ROJO" };
        expect(PosOrderline.prototype.canBeMergedWith.call(aqua, red)).toBe(false);
        expect(PosOrderline.prototype.canBeMergedWith.call(tintedLine(), tintedLine())).toBe(false);
    });
});
