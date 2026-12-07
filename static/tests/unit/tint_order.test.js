import { describe, expect, test } from "@odoo/hoot";
import { computeTintedPriceDetails } from "@entintados_pdv/app/utils/tint_order";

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

    test("sin tarifa vale el precio de lista ajustado al rango", () => {
        const details = computeTintedPriceDetails(pos, base, null, null, doses, { pricelist: false });
        expect(details.finalPrice).toBe(260);
        expect(details.status).toBe("adjusted_max");
    });
});
