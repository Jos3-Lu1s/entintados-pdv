/**
 * Reglas de las promociones por línea y de pedido en la caja, con los mismos criterios que
 * Ventas (`sale.order` / `sale.order.line` en `models/sale_order*.py`).
 *
 * Funciones puras: leen el pedido y sus líneas como los modelos del PDV y no escriben nada.
 */

import { accountTaxHelpers } from "@account/helpers/account_tax";
import { _t } from "@web/core/l10n/translation";
import {
    distributeComboPrice,
    isComboItem,
    isComboPackage,
    splitComboLines,
} from "@entintados_pdv/app/utils/combo_rules";
import { roundProductPrice } from "@entintados_pdv/app/utils/pricelist_rules";
import { agreementForLine } from "@entintados_pdv/app/utils/pricing_rules";
import { formatOriginBadge } from "@entintados_pdv/app/utils/origin_badge";
import { isTintedBase, tintBaseShare } from "@entintados_pdv/app/utils/tint_order";

const { DateTime } = luxon;

export const LINE_PROMOTION_PROGRAM_TYPE = "promotion";
const LINE_PROMOTION_APPLICABILITIES = ["order", "specific"];

const idOf = (record) => record?.id ?? record ?? false;

/** Recompensa que se elige por línea y vive en el `discount` de la línea, como `_is_line_promotion`. */
export function isLinePromotionReward(reward) {
    return Boolean(
        reward &&
            reward.reward_type === "discount" &&
            reward.discount_mode === "percent" &&
            LINE_PROMOTION_APPLICABILITIES.includes(reward.discount_applicability) &&
            !reward.discount_max_amount &&
            reward.program_id?.program_type === LINE_PROMOTION_PROGRAM_TYPE
    );
}

function orderLines(order) {
    return order.getOrderlines ? order.getOrderlines() : order.lines || [];
}

export function isColorant(product) {
    return (product?.tint_role || product?.product_tmpl_id?.tint_role) === "colorant";
}

export function isAdvanceLine(line) {
    const product = line.product_id;
    if (product?.is_accounting_advance || product?.product_tmpl_id?.is_accounting_advance) {
        return true;
    }
    if (line.advance_source_ref) {
        return true;
    }
    const config = line.order_id?.config_id;
    return Boolean(
        config?.advance_risk_enabled &&
            product &&
            idOf(product) === idOf(config.down_payment_product_id)
    );
}

/** Línea que puede llevar una promoción por línea: `_admits_line_promotion` y su par del PDV. */
export function admitsLinePromotion(line) {
    if (!line?.product_id || !(Number(line.qty) > 0) || line.refunded_orderline_id) {
        return false;
    }
    return !(
        isColorant(line.product_id) ||
        line.combo_parent_id ||
        line.is_reward_line ||
        line.reward_id ||
        line.pricing_rule_type === "fixed_price" ||
        line.pricing_rule_type === "base_fixed_price" ||
        line.fixed_price_locked ||
        isAdvanceLine(line)
    );
}

/**
 * Importe sin IVA y con IVA con el que la línea cuenta para el mínimo de un programa.
 * La línea en promoción se mide sin ese descuento: aplicarla no puede cancelarla.
 */
export function lineThresholdAmounts(line) {
    const withoutDiscount = Boolean(line.promo_reward_id);
    let untaxed = 0;
    let taxed = 0;
    for (const component of [line, ...(line.combo_line_ids || [])]) {
        if (withoutDiscount) {
            untaxed += component.priceExclNoDiscount || 0;
            taxed += component.priceInclNoDiscount || 0;
        } else {
            untaxed += component.prices?.total_excluded || 0;
            taxed += component.prices?.total_included || 0;
        }
    }
    return { untaxed, taxed };
}

function roundDown2(value) {
    return Math.floor(value * 100 + 1e-9) / 100;
}

/** Base y color del entintado de la línea, o `null` si no es un entintado. */
export function lineTintTarget(line) {
    if (!isTintedBase(line)) {
        return null;
    }
    const recipe = line.sale_order_line_id?.tint_snapshot || {};
    return {
        baseId: idOf(line.product_id),
        colorId: idOf(line.tint_color_id) || recipe.color_id || false,
    };
}

/** Objetivo de entintado (regla o recompensa) que alcanza el entintado `tint`, como `_matches_tint`. */
function matchesTint(target, tint) {
    if (!target?.tint_target || !tint?.baseId) {
        return false;
    }
    const baseId = idOf(target.tint_base_product_id);
    if (baseId && baseId !== tint.baseId) {
        return false;
    }
    const colorId = idOf(target.tint_color_id);
    return !colorId || colorId === tint.colorId;
}

/**
 * Cuánto aporta la línea al mínimo de la regla, como `_promotion_line_weight`:
 * `{ counts, factor }`. Una regla de entintado cuenta el entintado que coincide completo; una
 * regla con filtro de productos que incluye la base cuenta solo la parte de la base.
 */
export function ruleLineWeight(rule, line) {
    const tint = lineTintTarget(line);
    if (rule.tint_target) {
        return matchesTint(rule, tint) ? { counts: true, factor: 1 } : { counts: false, factor: 0 };
    }
    const product = line.product_id;
    if (!(rule.any_product || (product && rule.validProductIds?.has(product.id)))) {
        return { counts: false, factor: 0 };
    }
    if (tint && !rule.any_product) {
        return { counts: true, factor: tintBaseShare(line) };
    }
    return { counts: true, factor: 1 };
}

/**
 * Puntos que el pedido genera en `program`, o `null` si no cumple ninguna de sus reglas.
 * Como `_get_line_promotion_points`: el mínimo se mide sin el descuento de la propia
 * promoción pero con el del acuerdo.
 */
export function programPoints(order, program) {
    const lines = orderLines(order).filter((line) => !line.combo_parent_id);
    const activatedRules = order.uiState?.codeActivatedProgramRules || [];
    let points = null;
    for (const rule of program.rule_ids || []) {
        if (rule.mode === "with_code" && !activatedRules.includes(rule.id)) {
            continue;
        }
        let untaxed = 0;
        let taxed = 0;
        let qty = 0;
        let matched = false;
        for (const line of lines) {
            const { counts, factor } = ruleLineWeight(rule, line);
            if (!counts) {
                continue;
            }
            matched = true;
            if (line.product_id && !line.reward_id) {
                qty += Number(line.qty || 0);
            }
            // Las recompensas automáticas y las del propio programa no cuentan para su mínimo.
            const reward = line.reward_id;
            if (
                reward?.reward_type === "discount" &&
                (reward.program_id?.trigger === "auto" || idOf(reward.program_id) === program.id)
            ) {
                continue;
            }
            const amounts = lineThresholdAmounts(line);
            untaxed += amounts.untaxed * factor;
            taxed += amounts.taxed * factor;
        }
        if (rule.tint_target && !matched) {
            continue;
        }
        const reached = rule.minimum_amount_tax_mode === "incl" ? taxed : untaxed;
        if ((rule.minimum_amount || 0) > reached + 1e-9) {
            continue;
        }
        if (qty < (rule.minimum_qty || 0)) {
            continue;
        }
        points = points || 0;
        if (rule.reward_point_mode === "order") {
            points += rule.reward_point_amount || 0;
        } else if (rule.reward_point_mode === "unit") {
            points += (rule.reward_point_amount || 0) * qty;
        } else if (rule.reward_point_mode === "money") {
            points += roundDown2((rule.reward_point_amount || 0) * taxed);
        }
    }
    return points;
}

/** Programa vigente para el pedido: fechas, tarifa, cliente nominativo y reglas activables. */
export function isProgramCurrent(order, program, now = DateTime.now()) {
    if (!program || program.active === false) {
        return false;
    }
    const activatedRules = order.uiState?.codeActivatedProgramRules || [];
    const rules = program.rule_ids || [];
    if (
        program.trigger === "auto" &&
        !rules.some((rule) => rule.mode === "auto" || activatedRules.includes(rule.id))
    ) {
        return false;
    }
    if (program.trigger === "with_code" && !rules.some((rule) => activatedRules.includes(rule.id))) {
        return false;
    }
    if (program.is_nominative && !order.getPartner?.()) {
        return false;
    }
    if (program.date_from && program.date_from.startOf("day") > now) {
        return false;
    }
    if (program.date_to && program.date_to.endOf("day") < now) {
        return false;
    }
    const pricelists = program.pricelist_ids || [];
    if (pricelists.length && !pricelists.some((pricelist) => idOf(pricelist) === idOf(order.pricelist_id))) {
        return false;
    }
    return true;
}

function appliedProgramIds(order) {
    const ids = new Set();
    for (const line of orderLines(order)) {
        for (const reward of [line.promo_reward_id, line.reward_id]) {
            if (reward?.program_id) {
                ids.add(idOf(reward.program_id));
            }
        }
    }
    if (order.order_promo_reward_id?.program_id) {
        ids.add(idOf(order.order_promo_reward_id.program_id));
    }
    return ids;
}

/**
 * Mayor % primero y, en empate, el menor id: el orden en que se elige y se ofrece. Con `line`,
 * el % efectivo sobre esa línea.
 */
export function sortByDiscount(rewards, line = null) {
    const discount = (reward) => (line ? linePromotionDiscount(reward, line) : reward.discount || 0);
    return [...rewards].sort((a, b) => discount(b) - discount(a) || a.id - b.id);
}

/**
 * Recompensas por línea cuyo programa cumple sus condiciones en el pedido, como
 * `_get_available_promotion_rewards`. `required_points` se exige pero no se consume.
 */
export function availablePromotionRewards(order, { programs = null, now = DateTime.now() } = {}) {
    const allPrograms = programs || order.models?.["loyalty.program"]?.getAll?.() || [];
    const applied = appliedProgramIds(order);
    const rewards = [];
    for (const program of allPrograms) {
        if (program.program_type !== LINE_PROMOTION_PROGRAM_TYPE || !isProgramCurrent(order, program, now)) {
            continue;
        }
        if (
            program.limit_usage &&
            program.total_order_count >= program.max_usage &&
            !applied.has(program.id)
        ) {
            continue;
        }
        const points = programPoints(order, program);
        if (points === null) {
            continue;
        }
        for (const reward of program.reward_ids || []) {
            if (isLinePromotionReward(reward) && points >= (reward.required_points || 0)) {
                rewards.push(reward);
            }
        }
    }
    return rewards;
}

/**
 * Cómo alcanza la recompensa a la línea, como `_promotion_line_kind`: "order", "tint" (entintado
 * que coincide), "base" (el producto de la línea; en un entintado, su base) o `false`.
 */
export function rewardLineKind(reward, line) {
    if (reward.discount_applicability === "order") {
        return "order";
    }
    const tint = lineTintTarget(line);
    if (reward.tint_target) {
        return matchesTint(reward, tint) ? "tint" : false;
    }
    // Una `specific` solo vale para los productos de su dominio (`all_discount_product_ids`).
    if (!(reward.all_discount_product_ids || []).some((item) => idOf(item) === idOf(line.product_id))) {
        return false;
    }
    // Un entintado sin precio de lista de la base no tiene parte que descontar.
    if (tint && !tintBaseShare(line)) {
        return false;
    }
    return "base";
}

/** La promoción de la base sobre un entintado: descuenta solo la parte de la base. */
function isBasePromotionOnTint(reward, line) {
    return Boolean(lineTintTarget(line)) && rewardLineKind(reward, line) === "base";
}

function roundDiscount(line, value) {
    const precision = line?.models?.["decimal.precision"]?.find?.((dp) => dp.name === "Discount");
    if (precision?.round) {
        return precision.round(value);
    }
    return Math.round(value * 100 + 1e-9) / 100;
}

/** % que la recompensa deja en el descuento de la línea, como `_promotion_line_discount`. */
export function linePromotionDiscount(reward, line) {
    if (isBasePromotionOnTint(reward, line)) {
        return roundDiscount(line, (reward.discount || 0) * tintBaseShare(line));
    }
    return reward.discount || 0;
}

/** Badge de la promoción en la línea, como `_line_promotion_values`. */
export function linePromotionBadge(reward, line) {
    const name = reward.program_id?.name || "";
    return formatOriginBadge(
        isBasePromotionOnTint(reward, line) ? _t("Promo base: %s", name) : name,
        linePromotionDiscount(reward, line)
    );
}

/** Recompensas que cada línea puede elegir, como `_get_line_promotion_rewards`. */
export function lineRewards(order, options = {}) {
    const result = new Map(orderLines(order).map((line) => [line, []]));
    const eligible = orderLines(order).filter(admitsLinePromotion);
    if (!eligible.length) {
        return result;
    }
    let rewards = availablePromotionRewards(order, options);
    if (order.order_promo_reward_id) {
        // La promoción de pedido es de todo o nada: no convive con la de un producto.
        rewards = rewards.filter((reward) => reward.discount_applicability === "order");
    }
    for (const reward of rewards) {
        for (const line of eligible) {
            if (rewardLineKind(reward, line)) {
                result.get(line).push(reward);
            }
        }
    }
    return result;
}

/**
 * Decisión de «mejores promociones», como `_apply_best_line_promotions`: la promoción de pedido
 * de mayor %; si no hay, la `specific` de mayor % de cada línea, solo si supera su descuento.
 */
export function bestPromotionPlan(order, options = {}) {
    const available = availablePromotionRewards(order, options);
    const [orderReward] = sortByDiscount(
        available.filter((reward) => reward.discount_applicability === "order")
    );
    if (orderReward) {
        return { orderReward };
    }
    const lines = new Map();
    for (const [line, rewards] of lineRewards(order, options)) {
        const [best] = sortByDiscount(
            rewards.filter((reward) => reward.discount_applicability === "specific"),
            line
        );
        if (
            best &&
            idOf(best) !== idOf(line.promo_reward_id) &&
            linePromotionDiscount(best, line) > Number(line.discount || 0) + 1e-9
        ) {
            lines.set(line, best);
        }
    }
    return { lines };
}

/** Motivo por el que el pedido pierde `reward`, como `_get_order_promotion_loss_reason`. */
export function orderLossReason(order, reward, now = DateTime.now()) {
    if (!isProgramCurrent(order, reward.program_id, now) || reward.active === false) {
        return _t("ya no está vigente");
    }
    return _t("el pedido ya no cumple la condición");
}

/** Motivo por el que la línea pierde `reward`, como `_get_line_promotion_loss_reason`. */
export function lossReason(order, line, reward, now = DateTime.now()) {
    if (reward.active !== false && isProgramCurrent(order, reward.program_id, now)) {
        if (!admitsLinePromotion(line)) {
            return _t("la línea ya no la admite");
        }
        if (reward.discount_applicability === "specific" && !rewardLineKind(reward, line)) {
            return reward.tint_target ? _t("el entintado ya no la admite") : _t("el producto ya no la admite");
        }
    }
    return orderLossReason(order, reward, now);
}

function promotionOption(reward, difference, applied, line = null) {
    return {
        reward_id: reward.id,
        name: reward.program_id?.name || "",
        target: reward.reward_target_label || "",
        discount: line ? linePromotionDiscount(reward, line) : reward.discount,
        reward_discount: reward.discount,
        kind: line && isBasePromotionOnTint(reward, line) ? "base" : reward.discount_applicability,
        difference,
        applied,
        scope: reward.discount_applicability,
    };
}

/** La línea y sus hijas: el paquete de un combo vale 0 y su importe es el de sus productos. */
function linesWithPrice(line) {
    return [line, ...(line.combo_line_ids || [])];
}

/** Importe sin IVA de la línea con otro precio y sin descuento, con sus impuestos. */
function untaxedAmount(order, line, priceUnit) {
    const baseLine = line.getBaseLine({ price_unit: priceUnit, discount: 0 });
    accountTaxHelpers.add_tax_details_in_base_line(baseLine, order.company);
    return order.currency.round(baseLine.tax_details.raw_total_excluded_currency);
}

/**
 * Importe sin IVA de la línea con el precio fijo `price`, como `_promotion_fallback_hint` de
 * Ventas: el de un combo se reparte entre sus productos, cada uno con sus extras e impuestos.
 */
function fixedPriceAmount(order, line, price) {
    const prices = isComboPackage(line)
        ? distributeComboPrice({ total: price, ...splitComboLines(line), rounding: order.currency })
        : new Map([[line, price]]);
    let amount = 0;
    for (const [priceLine, unitPrice] of prices) {
        amount += untaxedAmount(order, priceLine, roundProductPrice(order.models, unitPrice));
    }
    return amount;
}

/**
 * Lo que la estrella de la línea ofrece, con la forma de `promo_available_info` de Ventas
 * (`_compute_promo_available`): una opción por promoción con cuánto cambia el importe y, con
 * una aplicada, la vuelta al acuerdo vigente. `false` si la línea no tiene nada que ofrecer.
 *
 * @param {Object} order
 * @param {Object} line
 * @param {Object} [options]
 * @param {Map} [options.rewardsByLine] - `lineRewards(order)` ya calculado.
 * @param {(order: Object, line: Object) => Object} [options.agreementFor] - Acuerdo vigente.
 */
export function linePromotionInfo(order, line, options = {}) {
    const { rewardsByLine = null, agreementFor = agreementForLine, ...rewardOptions } = options;
    if (isComboItem(line)) {
        // Un producto del combo solo informa la promoción de su paquete: se elige allá.
        const packageReward = line.combo_parent_id?.promo_reward_id;
        return packageReward
            ? { options: [promotionOption(packageReward, 0, true)], fallback: false, from_package: true }
            : false;
    }
    const applied = line.promo_reward_id || false;
    const offered = (rewardsByLine || lineRewards(order, rewardOptions)).get(line) || [];
    const rewards = offered.filter((reward) => idOf(reward) !== idOf(applied));
    if (!rewards.length && !applied) {
        return false;
    }
    const round = (value) => (order.currency?.round ? order.currency.round(value) : value);
    const priceLines = linesWithPrice(line);
    const baseAmount = priceLines.reduce((sum, item) => sum + (Number(item.priceExclNoDiscount) || 0), 0);
    const currentDiscount = Number(line.discount) || 0;
    const difference = (discount) => round((baseAmount * ((Number(discount) || 0) - currentDiscount)) / 100);

    const optionsList = sortByDiscount(applied ? [...rewards, applied] : rewards, line).map((reward) =>
        promotionOption(
            reward,
            difference(linePromotionDiscount(reward, line)),
            idOf(reward) === idOf(applied),
            line
        )
    );
    let fallback = false;
    if (applied) {
        const agreement = agreementFor(order, line);
        if (agreement.type === "fixed_price") {
            const current = priceLines.reduce((sum, item) => sum + (Number(item.priceExcl) || 0), 0);
            fallback = {
                label: agreement.originLabel || _t("Precio fijo"),
                difference: round(current - fixedPriceAmount(order, line, Number(agreement.price) || 0)),
            };
        } else {
            const withAgreement = agreement.type === "discount" || agreement.type === "base_fixed_price";
            fallback = {
                label: (withAgreement && agreement.originLabel) || _t("sin acuerdo"),
                difference: difference(agreement.type === "discount" ? agreement.discount : 0),
            };
        }
        // Quitar la promoción de pedido de una línea la quita de todo el pedido.
        fallback.scope = idOf(applied) === idOf(order.order_promo_reward_id) ? "order" : "specific";
    }
    return { options: optionsList, fallback };
}

/**
 * Líneas con alguna promoción disponible distinta de la que ya tienen, como
 * `promo_available_line_count` de Ventas.
 */
export function promotionLineCount(order, options = {}) {
    let count = 0;
    for (const [line, rewards] of lineRewards(order, options)) {
        if (rewards.some((reward) => idOf(reward) !== idOf(line.promo_reward_id))) {
            count++;
        }
    }
    return count;
}
