/** @odoo-module **/

import { formatOriginBadge } from "@entintados_pdv/app/utils/origin_badge";

/** Leyenda del acuerdo de precio fijo, igual que `FIXED_PRICE_LABEL` de Ventas. */
export const FIXED_PRICE_LABEL = "Precio fijo";

/** Badge del entintado cuya base tiene precio fijo de acuerdo, igual que en Ventas. */
export const BASE_FIXED_PRICE_LABEL = "Precio fijo base";

export function recordId(value) {
    return value?.id ?? value ?? false;
}

function pricingResult(type, originType, originLabel = "", { price = null, discount = 0, rule = null } = {}) {
    return { type, originType, originLabel, price, discount, rule };
}

function discountResult(originType, name, rule) {
    const discount = Number(rule.discount || 0);
    return { ...pricingResult("discount", originType, formatOriginBadge(name, discount), { discount, rule }), name };
}

function companyCurrency(models) {
    const company =
        models?.["res.company"]?.getFirst?.() || models?.["pos.config"]?.getFirst?.()?.company_id;
    return company?.currency_id || null;
}

function currencyRecord(models, currency) {
    if (!currency) {
        return null;
    }
    return typeof currency === "object" ? currency : models?.["res.currency"]?.get?.(currency) || null;
}

/** Convierte un importe de la moneda de la compañía a la del pedido con las tasas cargadas. */
function toOrderCurrency(models, amount, currency) {
    const from = currencyRecord(models, companyCurrency(models));
    const to = currencyRecord(models, currency);
    if (!from || !to || from.id === to.id) {
        return amount;
    }
    const fromRate = Number(from.rate || 0);
    const toRate = Number(to.rate || 0);
    if (fromRate <= 0 || toRate <= 0) {
        return amount;
    }
    return (amount / fromRate) * toRate;
}

/**
 * Acuerdo comercial del cliente para un producto, con la misma prioridad y las mismas
 * leyendas que `res.partner._get_partner_pricing_rule` de Ventas:
 *   1. precio fijo por producto;
 *   2. descuento por producto;
 *   3. descuento por la línea del producto;
 *   4. descuento por el esquema del producto;
 *   5. descuento global del cliente.
 *
 * La línea del PDV siempre está en la UdM del producto, así que el precio fijo no se
 * convierte de UdM; sí se convierte de la moneda de la compañía a la del pedido.
 *
 * @param {Object} models - Modelos de la caja
 * @param {Object} partner - Cliente del pedido
 * @param {Object} product - `product.product`
 * @param {{ currency?: Object|number }} options - Moneda del pedido
 * @returns {{ type: string, originType: string, originLabel: string, price: number|null,
 *            discount: number, rule: Object|null }}
 */
export function resolveAgreement(models, partner, product, { currency = null } = {}) {
    if (!partner || !product) {
        return pricingResult("none", "none");
    }
    const partnerId = recordId(partner);
    const productId = recordId(product);
    const partnerRules = (models?.["res.partner.discount.rule"]?.getAll?.() || []).filter(
        (rule) => recordId(rule.partner_id) === partnerId
    );
    // Un acuerdo de producto con color es el del entintado: no aplica al producto vendido solo.
    const firstRule = (ruleType, appliedOn, field, targetId) =>
        partnerRules.find(
            (rule) =>
                rule.rule_type === ruleType &&
                rule.applied_on === appliedOn &&
                recordId(rule[field]) === targetId &&
                !recordId(rule.tint_color_id)
        );

    const fixedRule = firstRule("fixed_price", "0_product", "product_id", productId);
    if (fixedRule) {
        const price = toOrderCurrency(models, Number(fixedRule.fixed_price || 0), currency);
        return pricingResult("fixed_price", "fixed_price", FIXED_PRICE_LABEL, { price, rule: fixedRule });
    }

    const productRule = firstRule("discount", "0_product", "product_id", productId);
    if (productRule) {
        return discountResult("product", "Producto", productRule);
    }

    const template = product.product_tmpl_id || product;
    const targets = [
        ["1_line", "line_id", template.lines_product_id, "line", "Línea"],
        ["2_scheme", "scheme_id", template.scheme_id, "scheme", "Esquema"],
    ];
    for (const [appliedOn, field, target, originType, prefix] of targets) {
        const targetId = recordId(target);
        const rule = targetId && firstRule("discount", appliedOn, field, targetId);
        if (rule) {
            const name = target?.name || rule[field]?.name || "";
            return discountResult(originType, `${prefix} ${name}`, rule);
        }
    }

    const globalDiscount = Number(partner.discount || 0) * 100;
    if (globalDiscount) {
        return pricingResult("discount", "global", formatOriginBadge("Cliente", globalDiscount), {
            discount: globalDiscount,
        });
    }

    return pricingResult("none", "none");
}

/**
 * Acuerdo del cliente para el entintado de `base` con el color `colorId`, con el mismo
 * resultado y las mismas leyendas que `res.partner._get_partner_tint_rule` de Ventas.
 *
 * El acuerdo de producto de la base con ese color es el del entintado y excluye a los demás:
 * su precio fijo es el del entintado completo y se convierte a la moneda del pedido. Sin él,
 * el entintado toma los acuerdos de su base con la jerarquía de `resolveAgreement`: el precio
 * fijo de la base llega como "base_fixed_price", en moneda de la compañía como el precio de
 * lista que reemplaza, y el descuento de producto, línea o esquema llega sin ajustar (lo
 * reduce `tintEffectiveAgreement`).
 *
 * @param {Object} models - Modelos de la caja
 * @param {Object} partner - Cliente del pedido
 * @param {Object} base - `product.product` de la base
 * @param {Object|number} colorId - `tint.color` del entintado, o su id
 * @param {{ currency?: Object|number }} options - Moneda del pedido
 * @returns {{ type: string, originType: string, originLabel: string, price: number|null,
 *            discount: number, rule: Object|null, scope: string|false }}
 *          `scope`: "tint" (acuerdo con color), "base" (de la base), "order" (global) o false.
 */
export function resolveTintAgreement(models, partner, base, colorId, { currency = null } = {}) {
    const partnerId = recordId(partner);
    const baseId = recordId(base);
    const color = recordId(colorId);
    if (!partnerId || !baseId) {
        return { ...pricingResult("none", "none"), scope: false };
    }
    const rule =
        color &&
        (models?.["res.partner.discount.rule"]?.getAll?.() || []).find(
            (candidate) =>
                candidate.applied_on === "0_product" &&
                recordId(candidate.partner_id) === partnerId &&
                recordId(candidate.product_id) === baseId &&
                recordId(candidate.tint_color_id) === color
        );
    if (rule) {
        if (rule.rule_type === "fixed_price") {
            const price = toOrderCurrency(models, Number(rule.fixed_price || 0), currency);
            return { ...pricingResult("fixed_price", "fixed_price", FIXED_PRICE_LABEL, { price, rule }), scope: "tint" };
        }
        return { ...discountResult("tint", "Entintado", rule), scope: "tint" };
    }
    const result = resolveAgreement(models, partner, base, { currency });
    if (result.type === "fixed_price") {
        return {
            ...result,
            type: "base_fixed_price",
            originType: "base_fixed_price",
            originLabel: BASE_FIXED_PRICE_LABEL,
            price: Number(result.rule.fixed_price || 0),
            scope: "base",
        };
    }
    if (result.type === "none") {
        return { ...result, scope: false };
    }
    return { ...result, scope: result.originType === "global" ? "order" : "base" };
}

function roundDiscount(models, value) {
    const precision = models?.["decimal.precision"]?.find?.((dp) => dp.name === "Discount");
    if (precision?.round) {
        return precision.round(value);
    }
    return Math.round(value * 100 + 1e-9) / 100;
}

/**
 * Acuerdo de `resolveTintAgreement` como lo toma el entintado, igual que
 * `sale.order._tint_effective_agreement`: el descuento de producto, línea o esquema de la base
 * se reduce a la parte `share` de la base, con su badge «Base: …»; sin parte de la base no hay
 * acuerdo. Los demás acuerdos no cambian.
 */
export function tintEffectiveAgreement(agreement, share, models = null) {
    if (agreement.scope !== "base" || agreement.type !== "discount") {
        return agreement;
    }
    if (!share) {
        return { ...pricingResult("none", "none"), scope: false };
    }
    const discount = roundDiscount(models, agreement.discount * share);
    const baseName = agreement.name;
    return {
        ...agreement,
        discount,
        baseDiscount: agreement.discount,
        baseName,
        originLabel: formatOriginBadge(`Base: ${baseName}`, discount),
    };
}
