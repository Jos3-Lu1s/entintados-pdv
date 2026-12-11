/** @odoo-module **/

import {
    resolveAgreement,
    resolveTintAgreement,
    tintEffectiveAgreement,
} from "@entintados_pdv/app/utils/agreement_rules";
import { isTintedBase, tintBaseShare } from "@entintados_pdv/app/utils/tint_order";

/**
 * Acuerdo comercial vigente de la línea, en la moneda del pedido. Una base entintada toma el
 * acuerdo de su base con su color o, sin él, el de su base: el descuento de producto, línea o
 * esquema de la base solo sobre la parte de la base, como en Ventas.
 *
 * Es el único punto por el que las promociones leen el acuerdo al que vuelve una línea.
 *
 * @param {Object} order - Pedido del PDV
 * @param {Object} line - Línea del pedido
 * @returns {Object} El mismo resultado que `resolveAgreement`
 */
export function agreementForLine(order, line) {
    const options = { currency: order?.currency };
    if (isTintedBase(line)) {
        const agreement = resolveTintAgreement(
            order?.models, order?.getPartner?.(), line.product_id, line.tint_color_id, options
        );
        return tintEffectiveAgreement(agreement, tintBaseShare(line), order?.models);
    }
    return resolveAgreement(order?.models, order?.getPartner?.(), line?.product_id, options);
}
