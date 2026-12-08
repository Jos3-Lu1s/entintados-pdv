import { describe, expect, test } from "@odoo/hoot";
import {
    applyTintPriceOrigin,
    computeTintedPriceDetails,
    refreshTintedBaseOrigin,
    repriceTintedBase,
    syncTintColorantsOrigin,
    TINT_PRICE_LABEL,
    tintPriceOrigin,
} from "@entintados_pdv/app/utils/tint_order";

// Mismos datos que `TestTintPricelistPrice.test_same_price_as_pos` en Python: base 200,
// colorantes 25 puntos a 2 y 20 puntos a 1.5 (lista 280), regla -10 % por línea y
// presentación, rango 150-260. Ventas y caja cobran 252.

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
    record.item_ids = items.map((item) => ({ pricelist_id: record, display_applied_on: "4_entintado", ...item }));
    return record;
}

describe("entintados_pdv: precio del entintado en la caja", () => {
    test("mismo precio que Ventas con la regla de la tarifa", () => {
        const list = pricelist([
            { id: 1, name: "Entintado: Vinílica · Galón", compute_price: "percentage", percent_price: 10,
              linea_id: line, tint_size_id: gallon },
        ]);
        const details = computeTintedPriceDetails(pos, base, null, null, doses, { pricelist: list });
        expect(details.listPrice).toBe(280);
        expect(details.finalPrice).toBe(252);
        expect(details.status).toBe("normal");
    });

    test("la regla de base y color toma el color de la fórmula", () => {
        const list = pricelist([
            { id: 1, name: "Entintado: Vinílica · Galón", compute_price: "percentage", percent_price: 10,
              linea_id: line, tint_size_id: gallon },
            { id: 2, name: "Entintado: base + Azul", compute_price: "percentage", percent_price: 20,
              tint_base_product_id: base, tint_color_id: { id: 60 } },
        ]);
        const formula = { id: 70, gallery_id: { id: 30 }, color_id: { id: 60 } };
        const blue = computeTintedPriceDetails(pos, base, formula, null, doses, { pricelist: list });
        expect(blue.pricelistRule.id).toBe(2);
        expect(blue.finalPrice).toBe(224);

        const red = computeTintedPriceDetails(pos, base, { ...formula, color_id: { id: 61 } }, null, doses, {
            pricelist: list,
        });
        expect(red.pricelistRule.id).toBe(1);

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
            { id: 1, name: "Entintado: base + Azul", compute_price: "percentage", percent_price: 50,
              tint_base_product_id: base, tint_color_id: blue },
        ]);
        const tenOff = pricelist([
            { id: 2, name: "Entintado: Vinílica · Galón", compute_price: "percentage", percent_price: 10,
              linea_id: line, tint_size_id: gallon },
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
            { id: 1, name: "Entintado: Vinílica · Galón", compute_price: "percentage", percent_price: 10,
              linea_id: line, tint_size_id: gallon },
        ]);
        const details = computeTintedPriceDetails(pos, base, null, null, doses, { pricelist: list });
        expect(tintPriceOrigin(details, { formatMoney: money, pricelist: list })).toEqual({
            key: "tint_pricelist",
            label: `${LIST_CHAIN} → Tarifa «Sucursal», regla «Entintado: Vinílica · Galón»: $ 252.00`,
        });

        const half = pricelist([{ id: 2, name: "Mitad", compute_price: "percentage", percent_price: 50 }]);
        const adjusted = computeTintedPriceDetails(pos, base, null, null, doses, { pricelist: half });
        expect(tintPriceOrigin(adjusted, { formatMoney: money, pricelist: half }).label).toBe(
            `${LIST_CHAIN} → Tarifa «Sucursal», regla «Mitad»: $ 140.00 → Ajustado al mínimo de la presentación: $ 150.00`
        );
    });

    test("origen con regla de precio fijo: sin ajuste al rango", () => {
        const list = pricelist([{ id: 1, name: "Fijo", compute_price: "fixed", fixed_price: 300 }]);
        const details = computeTintedPriceDetails(pos, base, null, null, doses, { pricelist: list });
        expect(tintPriceOrigin(details, { formatMoney: money, pricelist: list })).toEqual({
            key: "tint_pricelist",
            label: `${LIST_CHAIN} → Tarifa «Sucursal», regla «Fijo» (precio fijo): $ 300.00`,
        });
    });

    test("origen con acuerdo de precio fijo en la base", () => {
        const details = {
            isFixedPrice: true, basePrice: 180, colorantsPrice: 80, listPrice: 280,
            theoreticalPrice: 260, finalPrice: 260, status: "normal", pricelistRule: null,
        };
        expect(tintPriceOrigin(details, { formatMoney: money })).toEqual({
            key: "tint_fixed_price",
            label: "Precio fijo de acuerdo de la base $ 180.00 + colorantes $ 80.00 = $ 260.00",
        });
    });

    test("los colorantes copian el origen de su base", () => {
        const list = pricelist([
            { id: 1, name: "Entintado: Vinílica · Galón", compute_price: "percentage", percent_price: 10,
              linea_id: line, tint_size_id: gallon },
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
            id: 1, pricelist_id: list, display_applied_on: "4_entintado", name: "Entintado: Vinílica tarifa · Galón",
            compute_price: "percentage", percent_price: 10, linea_id: line, tint_size_id: gallon,
        }];
        const details = computeTintedPriceDetails(pos, base, null, null, doses, { pricelist: list });
        const origin = tintPriceOrigin(details, { formatMoney: (amount) => `$\u00a0${amount.toFixed(2)}`, pricelist: list });
        expect(details.finalPrice).toBe(252);
        expect(origin.key).toBe("tint_pricelist");
        expect(withoutSpaces(origin.label)).toBe(withoutSpaces(
            "Base $ 200.00 + colorantes $ 80.00 = $ 280.00 → Tarifa «Sucursal tarifa entintado», " +
            "regla «Entintado: Vinílica tarifa · Galón»: $ 252.00"
        ));
    });
});
