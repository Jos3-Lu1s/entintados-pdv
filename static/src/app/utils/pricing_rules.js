/** @odoo-module **/

import { resolveAgreement, resolveTintAgreement } from "@entintados_pdv/app/utils/agreement_rules";
import { isTintedBase } from "@entintados_pdv/app/utils/tint_order";

/**
 * Acuerdo comercial vigente de la línea, en la moneda del pedido. Una base entintada solo toma
 * el acuerdo de producto de su base con su color, como en Ventas.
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
        return resolveTintAgreement(order?.models, order?.getPartner?.(), line.product_id, line.tint_color_id, options);
    }
    return resolveAgreement(order?.models, order?.getPartner?.(), line?.product_id, options);
}
