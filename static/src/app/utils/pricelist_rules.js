/** @odoo-module **/

import { roundPrecision } from "@web/core/utils/numbers";

/** Regla «por Esquema»: se guarda como `3_global`, sin producto ni categoría. */
export const SCHEME_APPLIED_ON = "3_esquema";

/** Regla «Entintado»: solo fija el precio de entintados, nunca el de un producto. */
export const TINT_APPLIED_ON = "4_entintado";

/** Leyenda del precio cuando ninguna regla de la tarifa aplica. */
export const LIST_PRICE_LABEL = "Precio de venta del producto";

/** Redondeo de los precios que calcula la caja. */
export function roundProductPrice(models, price) {
    const precision = models?.["decimal.precision"]?.find?.((dp) => dp.name === "Product Price");
    const value = Number(price) || 0;
    return precision ? precision.round(value) : value;
}

function recordId(value) {
    return value?.id ?? value ?? false;
}

function belongsTo(item, pricelist) {
    return recordId(item.pricelist_id) === pricelist.id;
}

function isSchemeRule(item) {
    return item.display_applied_on === SCHEME_APPLIED_ON;
}

function isTintRule(item) {
    return item.display_applied_on === TINT_APPLIED_ON;
}

/** `applied_on` de Ventas; la caja no lo carga, se deduce de la regla. */
function appliedOnRank(item) {
    if (isSchemeRule(item)) {
        return 3;
    }
    if (item.product_id) {
        return 0;
    }
    if (item.product_tmpl_id) {
        return 1;
    }
    return item.categ_id ? 2 : 3;
}

/** `complete_name` de la categoría, que es su orden en Ventas. */
function categoryPath(category) {
    const names = [];
    const seen = new Set();
    let current = category;
    while (current && typeof current === "object" && !seen.has(current.id)) {
        seen.add(current.id);
        names.unshift(current.name || "");
        current = current.parent_id;
    }
    return names.join(" / ");
}

/** Orden de Ventas: `applied_on, min_quantity desc, categ_id desc, id desc`. */
function compareRules(a, b) {
    const byAppliedOn = appliedOnRank(a) - appliedOnRank(b);
    if (byAppliedOn) {
        return byAppliedOn;
    }
    const byQuantity = (b.min_quantity || 0) - (a.min_quantity || 0);
    if (byQuantity) {
        return byQuantity;
    }
    if (a.categ_id && b.categ_id) {
        const byCategory = categoryPath(b.categ_id).localeCompare(categoryPath(a.categ_id));
        if (byCategory) {
            return byCategory;
        }
    }
    return (b.id || 0) - (a.id || 0);
}

/**
 * Reglas que pueden aplicar al producto. Con los modelos de la caja usa los mismos índices
 * que el core (`backLink` del producto y las reglas generales por categoría de la tarifa);
 * sin ellos, recorre `item_ids`.
 */
function candidateItems(pricelist, product, template, categoryIds) {
    const itemModel = pricelist.models?.["product.pricelist.item"];
    if (itemModel && typeof pricelist.getGeneralRulesIdsByCategories === "function") {
        const variantRules = product.product_tmpl_id
            ? product.backLink?.("<-product.pricelist.item.product_id") || []
            : [];
        const templateRules = template.backLink?.("<-product.pricelist.item.product_tmpl_id") || [];
        const generalRules = itemModel.readMany(pricelist.getGeneralRulesIdsByCategories([...categoryIds]));
        return [...variantRules, ...templateRules, ...generalRules];
    }
    return pricelist.item_ids || [];
}

function parentCategoryIds(template) {
    if (Array.isArray(template?.parentCategories)) {
        return template.parentCategories.map(recordId);
    }
    const ids = [];
    let category = template?.categ_id;
    while (category) {
        ids.push(recordId(category));
        category = category.parent_id;
    }
    return ids;
}

/**
 * Regla de la tarifa que aplica al producto, con las reglas «por Esquema» y la prioridad
 * de Ventas (`product.pricelist.item._is_applicable_for` y su `_order`).
 *
 * Candidatas: las de la variante, las de la plantilla, las generales (por categoría o
 * globales) y las de esquema cuyo esquema es el del producto y cuya línea está vacía o
 * es la del producto. Gana la primera con `min_quantity <= quantity`.
 *
 * @param {Object} pricelist - `product.pricelist`
 * @param {Object} product - `product.product` o `product.template`
 * @param {number} quantity - Cantidad de la línea
 * @returns {Object|null} La regla aplicable, o `null` si rige el precio de venta
 */
export function findPricelistRule(pricelist, product, quantity = 1) {
    if (!pricelist || !product) {
        return null;
    }
    const template = product.product_tmpl_id || product;
    const variantId = product.product_tmpl_id ? product.id : false;
    const templateId = template.id;
    const categoryIds = new Set(parentCategoryIds(template));
    const schemeId = recordId(template.scheme_id);
    const lineId = recordId(template.lines_product_id);

    const isCandidate = (item) => {
        if (isSchemeRule(item)) {
            if (!schemeId || recordId(item.esquema_id) !== schemeId) {
                return false;
            }
            return !item.linea_id || recordId(item.linea_id) === lineId;
        }
        if (item.product_id) {
            return Boolean(variantId) && recordId(item.product_id) === variantId;
        }
        if (item.product_tmpl_id) {
            return recordId(item.product_tmpl_id) === templateId;
        }
        if (item.categ_id) {
            return categoryIds.has(recordId(item.categ_id));
        }
        return true;
    };

    const rules = [...new Set(candidateItems(pricelist, product, template, categoryIds))]
        .filter((item) => belongsTo(item, pricelist) && !isTintRule(item))
        .filter((item) => !item.min_quantity || item.min_quantity <= quantity)
        .filter(isCandidate)
        .sort(compareRules);
    return rules[0] || null;
}

/**
 * Leyenda del origen del precio de tarifa, igual que `sale.order.line._set_price_origin`:
 * `Tarifa: <tarifa> — <regla>: <precio>`, o el precio de venta del producto sin regla.
 */
export function pricelistOriginLabel(pricelist, item) {
    if (!item) {
        return LIST_PRICE_LABEL;
    }
    return `Tarifa: ${pricelist?.name || ""} — ${item.name || ""}: ${item.price || ""}`;
}

/** Milisegundos de una fecha del PDV: luxon, `Date` o el texto UTC del servidor. */
function toMillis(value) {
    if (!value) {
        return null;
    }
    if (typeof value.toMillis === "function") {
        return value.toMillis();
    }
    if (value instanceof Date) {
        return value.getTime();
    }
    return Date.parse(`${String(value).replace(" ", "T")}Z`);
}

function isActiveOn(item, date) {
    const now = toMillis(date);
    const start = toMillis(item.date_start);
    const end = toMillis(item.date_end);
    return (start === null || start <= now) && (end === null || end >= now);
}

/**
 * Prioridad de una regla, igual que `product.pricelist.item._tint_specificity`: base y color,
 * solo base, solo color y, al final, la regla para todo entintado.
 */
function tintSpecificity(item) {
    const hasBase = Boolean(recordId(item.tint_base_product_id));
    const hasColor = Boolean(recordId(item.tint_color_id));
    return hasBase && hasColor ? 3 : hasBase ? 2 : hasColor ? 1 : 0;
}

/**
 * Regla «Entintado» de la tarifa que aplica, igual que `product.pricelist._get_tint_rule`:
 * vigente en `date`, con `min_quantity` contra los envases y cuyo producto base y color, si
 * los tiene, son la variante `base` y el color de la fórmula. Con varias, gana la más
 * específica (`tintSpecificity`), después la de mayor `min_quantity` y después la más reciente.
 *
 * @param {Object} pricelist - `product.pricelist`
 * @param {Object} params
 * @param {Object} params.base - Producto base (`product.product`)
 * @param {number|false} params.colorId - Color de la fórmula
 * @param {number} params.containers - Número de envases
 * @param {*} params.date - Fecha de la venta
 * @returns {Object|null}
 */
export function findTintPricelistRule(
    pricelist,
    { base, colorId = false, containers = 1, date = new Date() } = {}
) {
    if (!pricelist || !base) {
        return null;
    }
    // Un `product.template` no identifica la variante de la base: una regla con base no coincide.
    const baseId = base.product_tmpl_id ? base.id : false;
    const color = recordId(colorId);
    const matches = (item) => {
        const ruleBase = recordId(item.tint_base_product_id);
        const ruleColor = recordId(item.tint_color_id);
        return (!ruleBase || ruleBase === baseId) && (!ruleColor || ruleColor === color);
    };
    const rules = (pricelist.item_ids || [])
        .filter((item) => belongsTo(item, pricelist) && isTintRule(item))
        .filter((item) => !item.min_quantity || item.min_quantity <= containers)
        .filter((item) => isActiveOn(item, date))
        .filter(matches)
        .sort(
            (a, b) =>
                tintSpecificity(b) - tintSpecificity(a) ||
                (b.min_quantity || 0) - (a.min_quantity || 0) ||
                (b.id || 0) - (a.id || 0)
        );
    return rules[0] || null;
}

/**
 * Precio de un entintado con una regla «Entintado», con la aritmética de
 * `product.pricelist.item._compute_price`. La base de la regla es el precio de lista del
 * entintado; con base «Otra tarifa», el precio del entintado en esa tarifa.
 *
 * @param {Object} rule - `product.pricelist.item` de tipo «Entintado»
 * @param {number} listPrice - Base más colorantes a precio de lista
 * @param {Object} params - Los mismos de `findTintPricelistRule`
 * @returns {number}
 */
export function computeTintPricelistPrice(rule, listPrice, params = {}) {
    if (rule.compute_price === "fixed") {
        return rule.fixed_price;
    }
    let price = listPrice;
    if (rule.base === "pricelist" && rule.base_pricelist_id) {
        price = tintPricelistPrice(rule.base_pricelist_id, listPrice, params).price;
    }
    if (rule.compute_price === "percentage") {
        return price - price * ((rule.percent_price || 0) / 100);
    }
    const priceLimit = price;
    price -= price * ((rule.price_discount || 0) / 100);
    if (rule.price_round) {
        price = roundPrecision(price, rule.price_round);
    }
    if (rule.price_surcharge) {
        price += rule.price_surcharge;
    }
    if (rule.price_min_margin) {
        price = Math.max(price, priceLimit + rule.price_min_margin);
    }
    if (rule.price_max_margin) {
        price = Math.min(price, priceLimit + rule.price_max_margin);
    }
    return price;
}

/**
 * Precio de un entintado en la tarifa y la regla usada. Sin regla que aplique, o si la
 * tarifa no está cargada en la caja, el entintado vale su precio de lista.
 *
 * @returns {{price: number, rule: Object|null}}
 */
export function tintPricelistPrice(pricelist, listPrice, params = {}) {
    const rule = typeof pricelist === "object" ? findTintPricelistRule(pricelist, params) : null;
    if (!rule) {
        return { price: listPrice, rule: null };
    }
    return { price: computeTintPricelistPrice(rule, listPrice, params), rule };
}

/** Leyenda del origen del precio de un entintado con tarifa, igual que en Ventas. */
export function tintPricelistLabel(pricelist, rule) {
    if (!rule) {
        return false;
    }
    return `Precio del entintado con tarifa «${pricelist?.name || ""}» — regla «${rule.name || ""}»`;
}
