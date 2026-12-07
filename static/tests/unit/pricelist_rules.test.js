import { describe, expect, test } from "@odoo/hoot";
import {
    computeTintPricelistPrice,
    findPricelistRule,
    findTintPricelistRule,
    pricelistOriginLabel,
    tintPricelistLabel,
    tintPricelistPrice,
} from "@entintados_pdv/app/utils/pricelist_rules";

// Datos planos con la forma de los modelos del PDV: la tarifa trae sus reglas en `item_ids`.

const schemeS = { id: 1, name: "S" };
const schemeT = { id: 2, name: "T" };
const lineA = { id: 10, name: "A", scheme: schemeS };
const lineB = { id: 11, name: "B", scheme: schemeS };
const lineT = { id: 12, name: "T1", scheme: schemeT };
const category = { id: 5, name: "Pinturas", parent_id: false };

function product(id, productLine) {
    return {
        id,
        product_tmpl_id: {
            id: id * 10,
            lines_product_id: productLine,
            scheme_id: productLine.scheme,
            categ_id: category,
            parentCategories: [category.id],
        },
    };
}

const productA = product(1, lineA);
const productB = product(2, lineB);
const productT = product(3, lineT);

function pricelist(items) {
    const record = { id: 7, name: "Mayoreo" };
    record.item_ids = items.map((item) => ({ min_quantity: 0, pricelist_id: record, ...item }));
    return record;
}

function schemeItem(id, values = {}) {
    return { id, display_applied_on: "3_esquema", esquema_id: schemeS, linea_id: false, ...values };
}

describe("entintados_pdv: pricelist_rules", () => {
    test("una regla de esquema no aplica a un producto de otro esquema", () => {
        const list = pricelist([schemeItem(1)]);
        expect(findPricelistRule(list, productA, 1)?.id).toBe(1);
        expect(findPricelistRule(list, productT, 1)).toBe(null);
    });

    test("con línea, la regla de esquema solo aplica a esa línea", () => {
        const list = pricelist([schemeItem(1, { linea_id: lineA })]);
        expect(findPricelistRule(list, productA, 1)?.id).toBe(1);
        expect(findPricelistRule(list, productB, 1)).toBe(null);
    });

    test("min_quantity", () => {
        const list = pricelist([schemeItem(1, { min_quantity: 5 })]);
        expect(findPricelistRule(list, productA, 4)).toBe(null);
        expect(findPricelistRule(list, productA, 5)?.id).toBe(1);
    });

    test("la regla de variante gana sobre la de esquema", () => {
        const list = pricelist([schemeItem(1), { id: 2, product_id: productA, product_tmpl_id: productA.product_tmpl_id }]);
        expect(findPricelistRule(list, productA, 1)?.id).toBe(2);
        expect(findPricelistRule(list, productB, 1)?.id).toBe(1);
    });

    test("una regla de esquema con mayor min_quantity gana sobre una global", () => {
        const list = pricelist([{ id: 9 }, schemeItem(1, { min_quantity: 2 })]);
        expect(findPricelistRule(list, productA, 2)?.id).toBe(1);
        expect(findPricelistRule(list, productA, 1)?.id).toBe(9);
        expect(findPricelistRule(list, productT, 2)?.id).toBe(9);
    });

    test("leyenda del origen del precio de tarifa", () => {
        const list = pricelist([]);
        const item = { id: 1, name: "Esquema: S", price: "10% de descuento" };
        expect(pricelistOriginLabel(list, item)).toBe("Tarifa: Mayoreo — Esquema: S: 10% de descuento");
        expect(pricelistOriginLabel(list, null)).toBe("Precio de venta del producto");
    });
});

// Entintado: base Deep Galón de la línea A con fórmula de la galería 30. Precio de lista 300.

const gallon = { id: 20, name: "Galón" };
const liter = { id: 21, name: "Litro" };
const deep = { id: 40, name: "Deep" };
const white = { id: 41, name: "White" };
const tintBase = {
    id: 50,
    product_tmpl_id: {
        id: 500,
        lines_product_id: lineA,
        scheme_id: schemeS,
        tint_size_id: gallon,
        tint_base_type_id: deep,
        categ_id: category,
        parentCategories: [category.id],
    },
};
const tint = { base: tintBase, galleryId: 30, colorId: 60, containers: 1, date: new Date("2026-06-15T12:00:00Z") };

function tintItem(id, values = {}) {
    return { id, display_applied_on: "4_entintado", compute_price: "percentage", percent_price: 10, ...values };
}

describe("entintados_pdv: reglas de tarifa de entintados", () => {
    test("una regla de entintado no fija el precio de un producto", () => {
        const list = pricelist([tintItem(1)]);
        expect(findPricelistRule(list, productA, 1)).toBe(null);
        expect(findPricelistRule(list, tintBase, 1)).toBe(null);
    });

    test("una regla de producto o global no aplica a un entintado", () => {
        const list = pricelist([{ id: 9 }, schemeItem(2)]);
        expect(findTintPricelistRule(list, tint)).toBe(null);
        expect(tintPricelistPrice(list, 300, tint)).toEqual({ price: 300, rule: null });
    });

    test("cada filtro debe coincidir", () => {
        const all = tintItem(1, {
            esquema_id: schemeS, linea_id: lineA, tint_size_id: gallon, tint_base_type_id: deep, tint_gallery_id: 30,
        });
        expect(findTintPricelistRule(pricelist([all]), tint)?.id).toBe(1);
        for (const values of [
            { linea_id: lineB }, { tint_size_id: liter }, { tint_base_type_id: white }, { tint_gallery_id: 31 },
        ]) {
            expect(findTintPricelistRule(pricelist([tintItem(2, values)]), tint)).toBe(null);
        }
        expect(findTintPricelistRule(pricelist([tintItem(3, { tint_gallery_id: 30 })]), { ...tint, galleryId: false })).toBe(null);
    });

    test("el producto base y el color deben coincidir", () => {
        const both = tintItem(1, { tint_base_product_id: 50, tint_color_id: 60 });
        expect(findTintPricelistRule(pricelist([both]), tint)?.id).toBe(1);
        for (const values of [
            { tint_base_product_id: 51 }, { tint_color_id: 61 }, { tint_base_product_id: 51, tint_color_id: 60 },
        ]) {
            expect(findTintPricelistRule(pricelist([tintItem(2, values)]), tint)).toBe(null);
        }
        expect(findTintPricelistRule(pricelist([both]), { ...tint, colorId: false })).toBe(null);
        // Con la plantilla no se conoce la variante: el filtro de producto base no coincide.
        expect(findTintPricelistRule(pricelist([both]), { ...tint, base: tintBase.product_tmpl_id })).toBe(null);
    });

    test("base y color, solo base y solo color ganan a las reglas generales", () => {
        const general = tintItem(1, {
            esquema_id: schemeS, linea_id: lineA, tint_size_id: gallon, tint_base_type_id: deep, tint_gallery_id: 30,
        });
        const colorOnly = tintItem(2, { tint_color_id: 60 });
        const baseOnly = tintItem(3, { tint_base_product_id: 50 });
        const both = tintItem(4, { tint_base_product_id: 50, tint_color_id: 60 });
        expect(findTintPricelistRule(pricelist([general]), tint)?.id).toBe(1);
        expect(findTintPricelistRule(pricelist([general, colorOnly]), tint)?.id).toBe(2);
        expect(findTintPricelistRule(pricelist([general, colorOnly, baseOnly]), tint)?.id).toBe(3);
        expect(findTintPricelistRule(pricelist([both, general, colorOnly, baseOnly]), tint)?.id).toBe(4);
    });

    test("gana la regla más específica, después la de mayor min_quantity", () => {
        const list = pricelist([
            tintItem(1),
            tintItem(2, { linea_id: lineA, tint_size_id: gallon }),
            tintItem(3, { tint_size_id: gallon }),
        ]);
        expect(findTintPricelistRule(list, tint)?.id).toBe(2);

        const byQuantity = pricelist([tintItem(1), tintItem(2, { min_quantity: 4 })]);
        expect(findTintPricelistRule(byQuantity, { ...tint, containers: 3 })?.id).toBe(1);
        expect(findTintPricelistRule(byQuantity, { ...tint, containers: 4 })?.id).toBe(2);
    });

    test("vigencia de la regla", () => {
        const list = pricelist([
            tintItem(1, { date_end: "2026-06-14 23:59:59" }),
            tintItem(2, { date_start: "2026-06-16 00:00:00" }),
        ]);
        expect(findTintPricelistRule(list, tint)).toBe(null);
        const current = pricelist([tintItem(3, { date_start: "2026-06-01 00:00:00", date_end: "2026-06-30 00:00:00" })]);
        expect(findTintPricelistRule(current, tint)?.id).toBe(3);
    });

    test("tipos de regla sobre el precio de lista del entintado", () => {
        expect(computeTintPricelistPrice(tintItem(1), 300, tint)).toBe(270);
        expect(computeTintPricelistPrice(tintItem(1, { compute_price: "fixed", fixed_price: 280 }), 300, tint)).toBe(280);
        const formula = tintItem(1, {
            compute_price: "formula", base: "list_price", price_discount: 10, price_round: 5, price_surcharge: 3,
        });
        expect(computeTintPricelistPrice(formula, 300, tint)).toBe(273);
    });

    test("base «Otra tarifa» usa la regla de entintado de esa tarifa", () => {
        const other = pricelist([]);
        const rule = tintItem(1, { compute_price: "formula", base: "pricelist", base_pricelist_id: other, price_discount: 10 });
        expect(tintPricelistPrice(pricelist([rule]), 300, tint).price).toBe(270);

        other.item_ids = [tintItem(2, { pricelist_id: other })];
        expect(tintPricelistPrice(pricelist([rule]), 300, tint).price).toBe(243);
    });

    test("leyenda del origen del precio del entintado", () => {
        const list = pricelist([]);
        expect(tintPricelistLabel(list, { name: "Entintado: A" })).toBe(
            "Precio del entintado con tarifa «Mayoreo» — regla «Entintado: A»"
        );
        expect(tintPricelistLabel(list, null)).toBe(false);
    });
});
