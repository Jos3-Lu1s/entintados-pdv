import { describe, expect, test } from "@odoo/hoot";
import {
    resolveAgreement,
    resolveTintAgreement,
    tintEffectiveAgreement,
} from "@entintados_pdv/app/utils/agreement_rules";

// Datos planos con la forma de los modelos del PDV: sin `setupPosEnv`, los modelos propios
// (acuerdos, líneas, esquemas) no tienen datos simulados.

const scheme = { id: 31, name: "Arquitectónico" };
const productLine = { id: 21, name: "Vinílica", scheme };
const product = {
    id: 11,
    product_tmpl_id: { id: 111, lines_product_id: productLine, scheme_id: scheme },
};

const partner = { id: 1, discount: 0.05 };
const otherPartner = { id: 2, discount: 0 };

function rule(id, values) {
    return { id, partner_id: partner, discount: 0, fixed_price: 0, ...values };
}

const fixedRule = rule(1, { rule_type: "fixed_price", applied_on: "0_product", product_id: product, fixed_price: 80 });
const productRule = rule(2, { rule_type: "discount", applied_on: "0_product", product_id: product, discount: 10 });
const lineRule = rule(3, { rule_type: "discount", applied_on: "1_line", line_id: productLine, discount: 12 });
const schemeRule = rule(4, { rule_type: "discount", applied_on: "2_scheme", scheme_id: scheme, discount: 15 });

function models(rules) {
    return { "res.partner.discount.rule": { getAll: () => rules } };
}

describe("entintados_pdv: agreement_rules", () => {
    test("prioridad: precio fijo, producto, línea, esquema y cliente", () => {
        const all = [schemeRule, lineRule, productRule, fixedRule];
        expect(resolveAgreement(models(all), partner, product).originType).toBe("fixed_price");
        expect(resolveAgreement(models(all.slice(0, 3)), partner, product).originType).toBe("product");
        expect(resolveAgreement(models(all.slice(0, 2)), partner, product).originType).toBe("line");
        expect(resolveAgreement(models(all.slice(0, 1)), partner, product).originType).toBe("scheme");
        expect(resolveAgreement(models([]), partner, product).originType).toBe("global");
    });

    test("leyendas iguales a las de Ventas", () => {
        const fixed = resolveAgreement(models([fixedRule]), partner, product);
        expect(fixed).toEqual({
            type: "fixed_price",
            originType: "fixed_price",
            originLabel: "Precio fijo",
            price: 80,
            discount: 0,
            rule: fixedRule,
        });
        expect(resolveAgreement(models([productRule]), partner, product).originLabel).toBe("Producto · 10%");
        expect(resolveAgreement(models([lineRule]), partner, product).originLabel).toBe("Línea Vinílica · 12%");
        expect(resolveAgreement(models([schemeRule]), partner, product).originLabel).toBe(
            "Esquema Arquitectónico · 15%"
        );
        const global = resolveAgreement(models([]), partner, product);
        expect(global.originLabel).toBe("Cliente · 5%");
        expect(global.discount).toBe(5);
    });

    test("sin cliente no hay acuerdo", () => {
        const result = resolveAgreement(models([productRule]), false, product);
        expect(result.type).toBe("none");
        expect(result.originType).toBe("none");
        expect(result.originLabel).toBe("");
        expect(result.discount).toBe(0);
    });

    test("las reglas de otro cliente no cuentan", () => {
        const foreign = [fixedRule, productRule, lineRule, schemeRule].map((r) => ({
            ...r,
            partner_id: otherPartner,
        }));
        expect(resolveAgreement(models(foreign), partner, product).originType).toBe("global");
        expect(resolveAgreement(models(foreign), { id: 3, discount: 0 }, product).type).toBe("none");
    });

    describe("acuerdo de entintado (producto base con color)", () => {
        const color = { id: 60 };
        const otherColor = { id: 61 };
        const tintRule = (id, values) =>
            rule(id, { applied_on: "0_product", product_id: product, tint_color_id: color, ...values });

        test("precio fijo, descuento y sin acuerdo, como `_get_partner_tint_rule`", () => {
            const fixed = tintRule(10, { rule_type: "fixed_price", fixed_price: 500 });
            const result = resolveTintAgreement(models([fixed]), partner, product, color);
            expect([result.type, result.originType, result.originLabel, result.price, result.rule])
                .toEqual(["fixed_price", "fixed_price", "Precio fijo", 500, fixed]);

            const discount = tintRule(11, { rule_type: "discount", discount: 10 });
            const discounted = resolveTintAgreement(models([discount]), partner, product, color.id);
            expect([discounted.type, discounted.originType, discounted.originLabel, discounted.discount])
                .toEqual(["discount", "tint", "Entintado · 10%", 10]);

            expect(resolveTintAgreement(models([]), otherPartner, product, color).type).toBe("none");
        });

        test("el acuerdo con color solo aplica a su base y su color, y solo del cliente", () => {
            const discount = tintRule(12, { rule_type: "discount", discount: 10 });
            const scope = (...args) => resolveTintAgreement(models([discount]), ...args);
            expect(scope(partner, product, color).scope).toBe("tint");
            // Sin el acuerdo con color queda el descuento global del cliente.
            expect(scope(partner, product, otherColor).scope).toBe("order");
            expect(scope(partner, { id: 12 }, color).scope).toBe("order");
            expect(scope(partner, product, false).scope).toBe("order");
            expect(scope(otherPartner, product, color).type).toBe("none");
        });

        test("el acuerdo con color excluye a los de la base", () => {
            const tint = tintRule(15, { rule_type: "discount", discount: 5 });
            const result = resolveTintAgreement(models([tint, fixedRule, productRule]), partner, product, color);
            expect([result.originType, result.rule, result.scope]).toEqual(["tint", tint, "tint"]);
        });

        test("sin acuerdo con color: los de la base y el global, como `_get_partner_tint_rule`", () => {
            const fixed = resolveTintAgreement(models([fixedRule, productRule]), partner, product, color);
            expect([fixed.type, fixed.originType, fixed.originLabel, fixed.price, fixed.rule, fixed.scope])
                .toEqual(["base_fixed_price", "base_fixed_price", "Precio fijo base", 80, fixedRule, "base"]);
            for (const [rules, originType] of [
                [[productRule], "product"], [[lineRule], "line"], [[schemeRule], "scheme"],
            ]) {
                const result = resolveTintAgreement(models(rules), partner, product, color);
                expect([result.type, result.originType, result.discount, result.scope])
                    .toEqual(["discount", originType, rules[0].discount, "base"]);
            }
            const global = resolveTintAgreement(models([]), partner, product, color);
            expect([global.originType, global.discount, global.scope]).toEqual(["global", 5, "order"]);
            const none = resolveTintAgreement(models([]), otherPartner, product, color);
            expect([none.type, none.scope]).toEqual(["none", false]);
        });

        test("el descuento de la base se reduce a la parte de la base, como en Ventas", () => {
            const productAgreement = resolveTintAgreement(models([productRule]), partner, product, color);
            const effective = tintEffectiveAgreement(productAgreement, 0.8);
            expect([effective.discount, effective.originLabel, effective.baseDiscount, effective.baseName])
                .toEqual([8, "Base: Producto · 8%", 10, "Producto"]);
            const lineAgreement = resolveTintAgreement(models([lineRule]), partner, product, color);
            expect(tintEffectiveAgreement(lineAgreement, 0.8).originLabel).toBe("Base: Línea Vinílica · 9.6%");
            expect(tintEffectiveAgreement(productAgreement, 2 / 3).discount).toBe(6.67);
            expect(tintEffectiveAgreement(productAgreement, 0).type).toBe("none");
            const global = resolveTintAgreement(models([]), partner, product, color);
            expect(tintEffectiveAgreement(global, 0.8)).toBe(global);
        });

        test("el acuerdo con color no aplica al producto vendido solo", () => {
            const fixed = tintRule(13, { rule_type: "fixed_price", fixed_price: 500 });
            expect(resolveAgreement(models([fixed]), otherPartner, product).type).toBe("none");
            expect(resolveAgreement(models([fixed]), partner, product).originType).toBe("global");
        });

        test("la base sola toma su acuerdo sin color y el entintado, el de su color", () => {
            const tint = tintRule(14, { rule_type: "discount", discount: 10 });
            const all = [tint, productRule];
            const alone = resolveAgreement(models(all), partner, product);
            expect([alone.originType, alone.rule]).toEqual(["product", productRule]);
            const tinted = resolveTintAgreement(models(all), partner, product, color);
            expect([tinted.originType, tinted.rule]).toEqual(["tint", tint]);
        });
    });
});
