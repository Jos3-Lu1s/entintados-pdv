
import { formatCurrency } from "@web/core/currency";
import { _t } from "@web/core/l10n/translation";
import { recordId, resolveTintAgreement } from "@entintados_pdv/app/utils/agreement_rules";
import { tintPricelistLabel, tintPricelistPrice } from "@entintados_pdv/app/utils/pricelist_rules";
import { isTintOrigin, tintOriginKey } from "@entintados_pdv/common/price_origin_display";

/**
 * Utilidades para transformar fórmulas y bases en líneas de orden enlazadas (padre e hijas de colorante).
 */

// Colorantes ya advertidos por falta de precio en la sesión actual.
const _warnedColorantsWithoutPrice = new Set();

/** Leyenda del origen del precio de un entintado sin regla de tarifa. */
export const TINT_PRICE_LABEL = "Precio del entintado: base más colorantes";

const NO_RANGE = Object.freeze({ priceMin: 0, priceMax: 0, priceOsel: 0, hasRange: false });

/** Obtiene el precio de venta por punto del colorante. */
export function colorantPointPrice(colorant) {
    if (!colorant) {
        return 0;
    }
    const tmpl = colorant.product_tmpl_id;
    const price = colorant.lst_price ?? colorant.list_price ?? tmpl?.list_price ?? 0;
    if (!price && !_warnedColorantsWithoutPrice.has(colorant.id)) {
        _warnedColorantsWithoutPrice.add(colorant.id);
        console.warn(
            "[ENTINTADOS] El colorante «%s» no tiene precio de venta: se cobrará en cero. " +
                "Revisa el campo «Precio de venta» en el producto.",
            colorant.display_name || colorant.name || colorant.id
        );
    }
    return price;
}

/** Obtiene los impuestos configurados en el producto o plantilla. */
function productTaxes(product) {
    return product?.product_tmpl_id?.taxes_id ?? product?.taxes_id ?? [];
}

/** Obtiene las dosis de la fórmula ordenadas por secuencia con sus productos colorante. */
export function formulaDoses(pos, formula) {
    return [...(formula?.line_ids || [])]
        .sort((a, b) => (a.sequence || 0) - (b.sequence || 0))
        .map((line) => {
            const colorantId = recordId(line.colorant_id);
            const colorant = pos.models["product.product"].get(colorantId);
            return {
                id: line.id,
                colorant,
                colorantId,
                points: line.points || 0,
                name:
                    colorant?.display_name ||
                    line.colorant_id?.display_name ||
                    _t("(colorante)"),
            };
        })
        .filter((dose) => dose.colorant && dose.points > 0);
}

/** Obtiene la regla de rango mínimo/máximo configurada para la base y presentación. */
export function resolvePresentationRange(pos, baseProduct) {
    const presentations = pos?.models?.["lines.product.presentation"];
    const tmpl = baseProduct?.product_tmpl_id || baseProduct;
    const lineId = recordId(tmpl?.lines_product_id);
    const sizeId = recordId(tmpl?.tint_size_id);
    const match =
        presentations &&
        lineId &&
        sizeId &&
        (presentations.getAll?.() || []).find(
            (p) => recordId(p.line_id) === lineId && recordId(p.presentation_id) === sizeId
        );
    if (!match) {
        return NO_RANGE;
    }
    const priceMin = match.price_min || 0;
    const priceMax = match.price_max || 0;
    const priceOsel = match.price_osel || 0;
    return { priceMin, priceMax, priceOsel, hasRange: priceMin > 0 || priceMax > 0 };
}


/**
 * Calcula los detalles completos del precio entintado, igual que `sale.order._tint_price_details`.
 *
 * Un acuerdo de precio fijo del cliente para la base y el color gana: es el precio del
 * entintado, sin tarifa ni rango. Si no, la regla «Entintado» de la tarifa se aplica al precio
 * de lista (base más colorantes) y el resultado se ajusta al rango de la presentación, salvo que la regla sea de
 * precio fijo. Un precio fijo de la base sola reemplaza el precio de lista de la base en ese
 * cálculo (`baseFixedPrice`). El descuento del acuerdo va aparte, en el descuento de la línea
 * (`agreement`, sin reducir a la parte de la base: ver `tintEffectiveAgreement`).
 * `doses` permite reutilizar las dosis que el llamador ya calculó.
 *
 * @param {Object} options
 * @param {Object|false} options.pricelist - Tarifa del pedido
 * @param {number} options.containers - Envases, para la cantidad mínima de la regla
 * @param {number|false} options.colorId - Color de la fórmula
 * @param {*} options.date - Fecha de la venta
 */
export function computeTintedPriceDetails(
    pos,
    baseProduct,
    formula,
    partner = null,
    doses = formulaDoses(pos, formula),
    {
        pricelist = false,
        containers = 1,
        colorId = recordId(formula?.color_id),
        date = new Date(),
    } = {}
) {
    const listBasePrice =
        baseProduct?.lst_price ?? baseProduct?.product_tmpl_id?.list_price ?? 0;
    // El acuerdo de la base con el color (su precio fijo es el del entintado) o el de la base.
    const agreement = resolveTintAgreement(pos?.models, partner, baseProduct, colorId, {
        currency: pos?.currency,
    });
    const isFixedPrice = agreement.type === "fixed_price";
    const baseFixedPrice = agreement.type === "base_fixed_price" ? agreement.price : false;
    const basePrice = baseFixedPrice === false ? listBasePrice : baseFixedPrice;

    const colorantsPrice = doses.reduce(
        (acc, dose) => acc + dose.points * colorantPointPrice(dose.colorant),
        0
    );
    const listPrice = basePrice + colorantsPrice;
    const range = resolvePresentationRange(pos, baseProduct);

    let theoreticalPrice = isFixedPrice ? agreement.price : listPrice;
    let pricelistRule = null;
    let status = "normal";

    if (!isFixedPrice) {
        ({ price: theoreticalPrice, rule: pricelistRule } = tintPricelistPrice(pricelist, listPrice, {
            base: baseProduct,
            colorId: colorId || false,
            containers,
            date,
        }));
    }
    let finalPrice = theoreticalPrice;

    if (pricelistRule?.compute_price === "fixed") {
        status = "pricelist_fixed";
    } else if (!isFixedPrice) {
        if (range.priceMin > 0 && theoreticalPrice < range.priceMin) {
            finalPrice = range.priceMin;
            status = "adjusted_min";
        } else if (range.priceMax > 0 && theoreticalPrice > range.priceMax) {
            finalPrice = range.priceMax;
            status = "adjusted_max";
        }
    }

    return {
        basePrice,
        listBasePrice,
        baseFixedPrice,
        colorantsPrice,
        listPrice,
        theoreticalPrice,
        finalPrice,
        status,
        range,
        isFixedPrice,
        agreement,
        pricelistRule,
        pricelistLabel: tintPricelistLabel(pricelist, pricelistRule),
    };
}

/** Formateador de los montos de las leyendas del origen del precio, en la moneda del pedido. */
export function orderMoneyFormatter(order) {
    const currencyId = order?.currency?.id ?? recordId(order?.currency_id);
    return (amount) => formatCurrency(amount, currencyId);
}

/**
 * Origen del precio de un entintado y la cadena de su cálculo, igual que
 * `sale.order._tint_price_origin`.
 *
 * @param {Object} details - Resultado de `computeTintedPriceDetails`
 * @param {Object} options
 * @param {(amount: number) => string} options.formatMoney
 * @param {Object|false} options.pricelist - Tarifa del pedido
 * @returns {{ key: string, label: string }}
 */
export function tintPriceOrigin(details, { formatMoney, pricelist = false }) {
    const money = formatMoney;
    const rule = details.pricelistRule;
    const key = tintOriginKey({ hasPricelistRule: Boolean(rule), hasAgreement: details.isFixedPrice });
    if (details.isFixedPrice) {
        return {
            key,
            label: _t("Precio fijo de acuerdo del entintado: %(price)s", {
                price: money(details.finalPrice),
            }),
        };
    }
    const amounts = {
        base: money(details.basePrice),
        colorants: money(details.colorantsPrice),
        total: money(details.listPrice),
    };
    const steps = [
        details.baseFixedPrice
            ? _t("Base %(base)s (precio fijo de acuerdo) + colorantes %(colorants)s = %(total)s", amounts)
            : _t("Base %(base)s + colorantes %(colorants)s = %(total)s", amounts),
    ];
    if (rule) {
        const values = { pricelist: pricelist?.name || "", rule: rule.name || "", price: money(details.theoreticalPrice) };
        steps.push(
            details.status === "pricelist_fixed"
                ? _t("Tarifa «%(pricelist)s», regla «%(rule)s» (precio fijo): %(price)s", values)
                : _t("Tarifa «%(pricelist)s», regla «%(rule)s»: %(price)s", values)
        );
    }
    if (details.status === "adjusted_min") {
        steps.push(_t("Ajustado al mínimo de la presentación: %(price)s", { price: money(details.finalPrice) }));
    } else if (details.status === "adjusted_max") {
        steps.push(_t("Ajustado al máximo de la presentación: %(price)s", { price: money(details.finalPrice) }));
    }
    return { key, label: steps.join(" → ") };
}

/** Los colorantes de un entintado muestran el mismo origen del precio que su base. */
export function syncTintColorantsOrigin(base) {
    for (const child of base?.combo_line_ids || []) {
        if (isTintColorant(child)) {
            child.price_origin = base.price_origin;
            child.price_origin_label = base.price_origin_label;
        }
    }
}

/** Escribe en la base entintada y en sus colorantes el origen de un precio recién calculado. */
export function applyTintPriceOrigin(line, details, { formatMoney, pricelist = false }) {
    const { key, label } = tintPriceOrigin(details, { formatMoney, pricelist });
    line.price_origin = key;
    line.price_origin_label = label;
    syncTintColorantsOrigin(line);
}

/** Precio tecleado por el cajero: lo conservan la cantidad, la tarifa y el cliente. */
export function hasTypedPrice(line) {
    return line.price_type === "manual" && line.price_origin === "manual";
}

/**
 * Origen del precio de una base entintada: lo fija el flujo de entintado con la cadena de su
 * cálculo. Un precio tecleado por el cajero conserva su origen manual. Los colorantes copian
 * el de su base.
 */
export function refreshTintedBaseOrigin(line) {
    if (!hasTypedPrice(line) && (!isTintOrigin(line.price_origin) || !line.price_origin_label)) {
        line.price_origin = "tint";
        line.price_origin_label = TINT_PRICE_LABEL;
    }
    syncTintColorantsOrigin(line);
}

/**
 * Precio de una base entintada del ticket con la tarifa y el cliente vigentes del pedido.
 * Parte de los puntos de sus colorantes y de los precios cargados en la caja; el color sale
 * de `tint_color_id`. Devuelve `false` si el cajero tecleó el precio o si la línea no conoce
 * su color: en ambos casos conserva su precio.
 *
 * @param {Object} pos - Servicio POS (o un objeto con `models` y `currency`)
 * @param {Object} order - Pedido de la caja
 * @param {Object} line - Base entintada
 * @returns {Object|false} El resultado de `computeTintedPriceDetails`
 */
export function repriceTintedBase(pos, order, line) {
    const colorId = recordId(line.tint_color_id);
    if (!colorId || hasTypedPrice(line)) {
        return false;
    }
    const doses = (line.combo_line_ids || [])
        .filter(isTintColorant)
        .map((child) => ({ colorant: child.product_id, points: tintDose(child, line) }));
    return computeTintedPriceDetails(pos, line.product_id, null, order.getPartner?.() || null, doses, {
        pricelist: orderPricelist(order),
        containers: line.getQuantity?.() || line.qty || 1,
        colorId,
    });
}

/** Tarifa del pedido con la que se valúan los entintados. */
export function orderPricelist(order) {
    return order?.pricelist_id || false;
}

/** Calcula los litros a extraer según el porcentaje de extracción de la base. */
export function extractionLiters(baseType, size) {
    if (!baseType?.requires_extraction || !size) {
        return 0;
    }
    return (size.volume_liters * (baseType.extraction_percentage || 0)) / 100;
}

/** Genera la nota comercial limpia y confidencial para el cliente (sin revelar receta). */
export function buildCustomerNote({ color }) {
    const colorCode = color?.code ? `[${color.code}] ` : "";
    const colorName = color?.name || "";
    if (!colorName && !colorCode) {
        return "";
    }
    return _t("Color: %(code)s%(name)s", {
        code: colorCode,
        name: colorName,
    });
}

/**
 * Agrega a la orden activa la línea base con el precio total consolidado y sus líneas hijas de colorantes a $0.00.
 * @param {Object} pos - Servicio POS.
 * @param {Object} params - Base, fórmula, color y cantidad.
 * @returns {Promise<Object|undefined>} Línea padre creada.
 */
export async function addTintedBaseToOrder(
    pos,
    { baseProduct, formula, color, qty = 1 }
) {
    if (!baseProduct || !formula) {
        return undefined;
    }

    const order = pos.getOrder();
    if (!order) {
        return undefined;
    }

    const pricelist =
        order.pricelist ||
        pos.pricelist ||
        pos.default_pricelist ||
        pos.config?.pricelist_id ||
        (pos.models["product.pricelist"]?.getAll?.()?.[0]) ||
        false;

    const doses = formulaDoses(pos, formula);
    const details = computeTintedPriceDetails(
        pos,
        baseProduct,
        formula,
        order.getPartner(),
        doses,
        { pricelist: orderPricelist(order), containers: qty }
    );
    const finalUnitPrice = details.finalPrice;

    // Las líneas hijas representan el consumo físico de colorante para inventario a $0.00 comercial.
    const comboLines = doses.map((dose) => [
        "create",
        {
            product_id: dose.colorant,
            order_id: order,
            qty: dose.points * qty,
            price_unit: 0.0,
            price_type: "manual",
            manual_price: true,
            pricelist: pricelist,
            tax_ids: productTaxes(dose.colorant).map((tax) => ["link", tax]),
            customer_note: "",
            unit_points: dose.points,
            is_tint_colorant: true,
        },
    ]);

    // Cotiza y agrega la base con el precio consolidado final.
    const parent = await pos.addLineToCurrentOrder(
        {
            product_tmpl_id: baseProduct.product_tmpl_id,
            product_id: baseProduct,
            qty,
            price_unit: finalUnitPrice,
            combo_line_ids: comboLines,
            is_tinted_base: true,
            tint_color_code: color?.code || false,
            tint_color_id: pos.models["tint.color"]?.get(recordId(formula?.color_id) || color?.id) || false,
        },
        {
            price_unit: finalUnitPrice,
            pricelist: pricelist,
        },
        false
    );

    if (parent) {
        parent.is_tinted_base = true;
        parent.combo_line_ids?.forEach((child, index) => {
            child.is_tint_colorant = true;
            child.unit_points ??= doses[index]?.points ?? tintDose(child, parent);
        });
        parent.setUnitPrice(finalUnitPrice);
        parent.price_type = "manual";
        parent.manual_price = true;
        parent.setCustomerNote(buildCustomerNote({ color }));
        applyTintPriceOrigin(parent, details, {
            formatMoney: orderMoneyFormatter(order),
            pricelist: orderPricelist(order),
        });
        // Con la línea ya marcada como entintado, el acuerdo y el origen del precio los
        // aplica `_refreshTintedBaseAgreement`, igual que en cualquier otro cambio del pedido.
        order.refreshOrderPricing();
    }
    return parent;
}

export function isTintColorant(line) {
    return Boolean(line?.is_tint_colorant || line?.product_id?.tint_role === "colorant" ||
        line?.product_id?.product_tmpl_id?.tint_role === "colorant");
}

export function tintedProductName(line) {
    if (!isTintedBase(line)) {
        return "";
    }
    const product = line.product_id;
    const recipe = line.sale_order_line_id?.tint_snapshot || {};
    const code = recipe.color_code || line.tint_color_code || "";
    const color = code ? line.models?.["tint.color"]?.getAll()?.find((item) => item.code === code) : null;
    let name = recipe.color_name || color?.name || "";
    if (!name) {
        const note = (line.customer_note || "").split("\n").find((part) => /^\s*(Color:|\+)/.test(part)) || "";
        name = note.replace(/^\s*(?:Color:|\+)\s*/, "").trim();
        if (code && name.startsWith(`[${code}]`)) {
            name = name.slice(code.length + 2).trim();
        }
        const gallery = line.models?.["tint.gallery"]?.getAll()?.find(
            (item) => item.name && name.endsWith(` (${item.name})`));
        if (gallery) {
            name = name.slice(0, -(gallery.name.length + 3)).trim();
        }
    }
    const productCode = product?.default_code || product?.product_tmpl_id?.default_code || "";
    const baseName = product?.name || product?.display_name || "";
    const base = productCode && !baseName.startsWith(`[${productCode}] `)
        ? `[${productCode}] ${baseName}` : baseName;
    const colorName = [code ? `[${code}]` : "", name].filter(Boolean).join(" ");
    return [base, colorName].filter(Boolean).join(" + ");
}

export function isTintedBase(line) {
    return Boolean(line && !isTintColorant(line) && (line.is_tinted_base || line.tint_color_code ||
        line.combo_line_ids?.some(isTintColorant)));
}

export function tintParent(line) {
    const parent = line?.combo_parent_id || line;
    return isTintedBase(parent) ? parent : null;
}

export function tintDose(child, parent) {
    const source = child.refunded_orderline_id || child;
    const sourceParent = source.combo_parent_id || parent.refunded_orderline_id || parent;
    return Number(child.unit_points ?? (sourceParent.qty ? source.qty / sourceParent.qty : 0));
}

/**
 * Parte de la base en el precio de lista del entintado, como `_tint_base_share` de Ventas: la
 * promoción de la base descuenta solo esa parte. Una cotización importada de Ventas trae sus
 * precios de lista en el snapshot; si no, salen de la base y de los puntos de sus colorantes.
 * Con lista total 0 devuelve 0.
 */
export function tintBaseShare(line) {
    const recipe = line?.sale_order_line_id?.tint_snapshot;
    let base;
    let colorants;
    if (recipe && "base_list_price" in recipe) {
        base = Number(recipe.base_list_price) || 0;
        colorants = Number(recipe.colorants_list_price) || 0;
    } else {
        const product = line?.product_id;
        base = Number(product?.lst_price ?? product?.product_tmpl_id?.list_price ?? 0) || 0;
        colorants = (line?.combo_line_ids || [])
            .filter(isTintColorant)
            .reduce((sum, child) => sum + colorantPointPrice(child.product_id) * tintDose(child, line), 0);
    }
    const total = base + colorants;
    return total > 0 ? base / total : 0;
}
