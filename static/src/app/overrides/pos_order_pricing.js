/** @odoo-module **/

import { PosOrder } from "@point_of_sale/app/models/pos_order";
import { OrderSummary } from "@point_of_sale/app/screens/product_screen/order_summary/order_summary";
import { patch } from "@web/core/utils/patch";
import { _t } from "@web/core/l10n/translation";
import { resolveAgreement, resolveTintAgreement } from "@entintados_pdv/app/utils/agreement_rules";
import { findPricelistRule, pricelistOriginLabel } from "@entintados_pdv/app/utils/pricelist_rules";
import {
    applyTintPriceOrigin,
    hasTypedPrice,
    isTintColorant,
    isTintedBase,
    orderMoneyFormatter,
    orderPricelist,
    refreshTintedBaseOrigin,
    repriceTintedBase,
    TINT_PRICE_LABEL,
} from "@entintados_pdv/app/utils/tint_order";
import {
    comboItemAgreementValues,
    comboPriceOrigin,
    distributeComboPrice,
    isComboItem,
    isComboPackage,
    splitComboLines,
} from "@entintados_pdv/app/utils/combo_rules";

const MANUAL_PRICE_LABEL = "Modificado de forma manual";

function isAdvanceLine(order, line) {
    const nativeAdvanceProduct = order.config?.down_payment_product_id;
    return Boolean(
        line.product_id?.product_tmpl_id?.is_accounting_advance ||
            line.advance_source_ref ||
            (line.sale_order_origin_id && nativeAdvanceProduct && line.product_id?.id === nativeAdvanceProduct.id)
    );
}

function hasManualPricing(line) {
    return hasTypedPrice(line) || line.pricing_rule_type === "manual";
}

function clearAgreement(line) {
    line.discount = 0;
    line.pricing_rule_type = "none";
    line.pricing_rule_origin = "";
    line.pricing_rule_id = false;
}

function writeFixedPriceAgreement(line, agreement) {
    line.discount = 0;
    line.pricing_rule_type = "fixed_price";
    line.pricing_rule_origin = agreement.originLabel;
    line.pricing_rule_id = agreement.rule || false;
    line.promo_reward_id = false;
    line.fixed_price_locked = true;
}

/** Descuento del acuerdo con su badge, o ninguno. */
function writeDiscountAgreement(line, agreement) {
    if (agreement.type !== "discount") {
        clearAgreement(line);
        return;
    }
    line.discount = Number(agreement.discount || 0);
    line.pricing_rule_type = agreement.originType;
    line.pricing_rule_origin = agreement.originLabel;
    line.pricing_rule_id = agreement.rule || false;
}

/**
 * Precio de tarifa y acuerdo comercial de las líneas, con las reglas de Ventas: el precio
 * fijo del cliente gana; el precio y el descuento tecleados sobreviven a la cantidad, a la
 * tarifa y al cliente; la promoción de la línea la decide el motor de promociones.
 *
 * Escribe los campos directamente, con el redondeo de `Product Price`.
 */
patch(PosOrder.prototype, {
    setPartner(partner) {
        const previousPartner = this.getPartner();
        const result = super.setPartner(...arguments);
        const currentPartner = this.getPartner();
        if (!this.finalized && previousPartner?.id !== currentPartner?.id && !currentPartner?.is_distributor) {
            for (const line of [...(this.lines || [])]) {
                const product = line.product_id;
                if ((product?.tint_role || product?.product_tmpl_id?.tint_role) === "base" &&
                    line.qty > 0 && !isTintedBase(line) &&
                    !line.isPartOfCombo() && !line.refunded_orderline_id) {
                    this.removeOrderline(line);
                }
            }
        }
        this.refreshOrderPricing({ partnerChanged: true, repriceTints: true });
        return result;
    },

    setPricelist(pricelist) {
        const result = super.setPricelist(...arguments);
        this.refreshOrderPricing({ repriceTints: true });
        return result;
    },

    /**
     * @param {{ partnerChanged?: boolean, repriceTints?: boolean }} options - Con
     *     `partnerChanged`, el precio fijo del cliente nuevo gana también sobre el precio y el
     *     descuento manuales. Con `repriceTints`, las bases entintadas toman la tarifa y el
     *     cliente vigentes.
     */
    refreshOrderPricing({ partnerChanged = false, repriceTints = false } = {}) {
        if (this.finalized) {
            return;
        }
        const partner = this.getPartner();
        for (const line of this.lines || []) {
            this._refreshLinePricing(line, partner, partnerChanged, repriceTints);
        }
    },

    _refreshLinePricing(line, partner, partnerChanged, repriceTints = false) {
        // Un reembolso conserva lo que se cobró; una recompensa nativa la maneja el core.
        if (line.refunded_orderline_id || line.is_reward_line || line.reward_id) {
            return;
        }
        // El producto de un combo no tiene acuerdo propio: lo resuelve su paquete.
        if (isComboItem(line)) {
            return;
        }
        if (isComboPackage(line)) {
            this._refreshComboPricing(line, partner, partnerChanged);
            return;
        }
        if (isAdvanceLine(this, line)) {
            clearAgreement(line);
            line.price_origin = "manual";
            line.price_origin_label = MANUAL_PRICE_LABEL;
            return;
        }
        if (isTintColorant(line)) {
            // Muestra el origen de su base; la base lo vuelve a copiar al refrescarse.
            clearAgreement(line);
            const base = line.combo_parent_id;
            line.price_origin = base?.price_origin || "tint";
            line.price_origin_label = base?.price_origin_label || TINT_PRICE_LABEL;
            return;
        }

        if (isTintedBase(line)) {
            const details = repriceTints && repriceTintedBase(this, this, line);
            if (details) {
                this._writeLinePrice(line, details.finalPrice);
                line.price_type = "manual";
                applyTintPriceOrigin(line, details, {
                    formatMoney: orderMoneyFormatter(this),
                    pricelist: orderPricelist(this),
                });
            }
            refreshTintedBaseOrigin(line);
            // Solo el acuerdo de producto de su base con su color, como en Ventas.
            const tintAgreement = resolveTintAgreement(this.models, partner, line.product_id, line.tint_color_id, {
                currency: this.currency,
            });
            this._refreshTintedBaseAgreement(line, tintAgreement);
            return;
        }

        const agreement = resolveAgreement(this.models, partner, line.product_id, {
            currency: this.currency,
        });

        if (agreement.type === "fixed_price" && (partnerChanged || !hasManualPricing(line))) {
            this._writeLinePrice(line, agreement.price);
            line.price_type = "manual";
            line.price_origin = "fixed_price";
            line.price_origin_label = agreement.originLabel;
            writeFixedPriceAgreement(line, agreement);
            return;
        }

        if (line.fixed_price_locked) {
            line.fixed_price_locked = false;
            line.price_type = "original";
        }
        if (line.price_type === "original") {
            this._refreshListPrice(line);
        }

        if (line.promo_reward_id || line.pricing_rule_type === "manual") {
            return;
        }
        writeDiscountAgreement(line, agreement);
    },

    /**
     * Acuerdo del combo, resuelto sobre el paquete como en Ventas: el paquete vale 0, su precio
     * (tarifa o precio fijo) se reparte entre sus productos y estos copian su descuento y badge.
     */
    _refreshComboPricing(packageLine, partner, partnerChanged) {
        const product = packageLine.product_id;
        const pricelist = this.pricelist_id;
        const agreement = resolveAgreement(this.models, partner, product, { currency: this.currency });
        const origin = { packageLine, pricelist, formatMoney: orderMoneyFormatter(this) };
        let total;
        packageLine.price_unit = 0;
        if (agreement.type === "fixed_price" && (partnerChanged || !hasManualPricing(packageLine))) {
            writeFixedPriceAgreement(packageLine, agreement);
            total = agreement.price;
            origin.agreement = agreement;
        } else {
            packageLine.fixed_price_locked = false;
            total = product.product_tmpl_id.getPrice(pricelist, 1, 0, false, product);
            origin.rule = findPricelistRule(pricelist, product, 1);
            if (!packageLine.promo_reward_id && packageLine.pricing_rule_type !== "manual") {
                writeDiscountAgreement(packageLine, agreement);
            }
        }
        origin.total = total;
        const packageOrigin = comboPriceOrigin(origin);
        packageLine.price_origin = packageOrigin.key;
        packageLine.price_origin_label = packageOrigin.label;

        const { freeLines, extraLines, packageQty } = splitComboLines(packageLine);
        const prices = distributeComboPrice({
            total,
            packageQty,
            freeLines,
            extraLines,
            rounding: this.currency,
        });
        for (const [itemLine, price] of prices) {
            this._writeLinePrice(itemLine, price);
            const itemOrigin = comboPriceOrigin({ ...origin, itemLine });
            itemLine.price_origin = itemOrigin.key;
            itemLine.price_origin_label = itemOrigin.label;
        }
        this.syncComboItems(packageLine);
    },

    /** Copia a los productos del combo el descuento y el badge de su paquete. */
    syncComboItems(packageLine) {
        const values = comboItemAgreementValues(packageLine);
        for (const itemLine of packageLine.combo_line_ids || []) {
            if (!isComboItem(itemLine)) {
                continue;
            }
            Object.assign(itemLine, values);
            itemLine.promo_reward_id = false;
        }
    },

    /**
     * Acuerdo de la base entintada con su color: el precio fijo no admite promoción ni descuento;
     * el descuento cede ante la promoción de la línea; sin acuerdo, la línea queda sin descuento
     * de acuerdo.
     */
    _refreshTintedBaseAgreement(line, agreement) {
        if (agreement.type === "fixed_price") {
            writeFixedPriceAgreement(line, agreement);
            return;
        }
        line.fixed_price_locked = false;
        if (line.promo_reward_id) {
            return;
        }
        writeDiscountAgreement(line, agreement);
    },

    /** Precio de la tarifa del pedido y su origen. */
    _refreshListPrice(line) {
        const product = line.product_id;
        const pricelist = this.pricelist_id;
        const quantity = line.getQuantity();
        const price = product.product_tmpl_id.getPrice(
            pricelist,
            quantity,
            line.getPriceExtra(),
            false,
            product,
            line,
            []
        );
        const rule = findPricelistRule(pricelist, product, quantity);
        this._writeLinePrice(line, price);
        line.price_origin = rule ? "pricelist" : "list";
        line.price_origin_label = pricelistOriginLabel(pricelist, rule);
    },

    _writeLinePrice(line, price) {
        const precision = this.models["decimal.precision"].find((dp) => dp.name === "Product Price");
        const value = Number(price) || 0;
        line.price_unit = precision ? precision.round(value) : value;
    },
});

/** Aviso de por qué no se teclea el precio de una línea de combo, o `null`. */
function comboPriceLockMessage(line) {
    if (isComboItem(line)) {
        return _t(
            "No se puede cambiar el precio de «%(product)s»: es parte del combo «%(package)s» y su precio sale del reparto del paquete. Cambia el precio o el descuento en el paquete.",
            {
                product: line.product_id?.display_name || "",
                package: line.combo_parent_id?.product_id?.display_name || "",
            }
        );
    }
    if (isComboPackage(line)) {
        return _t("El precio de un combo es el reparto de sus productos: no se teclea.");
    }
    return null;
}

patch(OrderSummary.prototype, {
    /** Precio tecleado: queda manual solo si cambió, como `_onchange_price_unit_manual`. */
    async setLinePrice(line, price) {
        const lockMessage = comboPriceLockMessage(line);
        if (lockMessage) {
            this.numberBuffer.reset();
            this.pos.notification.add(lockMessage, { type: "warning" });
            return;
        }
        const previousPrice = line.price_unit;
        const previousType = line.price_type;
        const result = await super.setLinePrice(...arguments);
        if (line.price_unit === previousPrice) {
            line.price_type = previousType;
            return result;
        }
        line.price_origin = "manual";
        line.price_origin_label = MANUAL_PRICE_LABEL;
        return result;
    },
});
