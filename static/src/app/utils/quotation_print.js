export function printableQuotations(order, lastCreated) {
    const quotations = new Map();
    for (const line of order?.lines || []) {
        const quotation = line.sale_order_origin_id || line.sale_order_line_id?.order_id;
        if (Number.isInteger(quotation?.id) && quotation.id > 0) {
            quotations.set(quotation.id, quotation);
        }
    }
    if (Number.isInteger(order?.uiState?.quotationOrigin?.id) && !quotations.size) {
        const origin = order.uiState.quotationOrigin;
        quotations.set(origin.id, origin);
    }
    if (!quotations.size && Number.isInteger(lastCreated?.id) && lastCreated.id > 0) {
        quotations.set(lastCreated.id, lastCreated);
    }
    return [...quotations.values()];
}

export function quotationDraftSignature(order) {
    return JSON.stringify([
        order.getPartner?.()?.id, order.pricelist_id?.id, order.fiscal_position_id?.id,
        order.lines.map((line) => [
            line.uuid, line.product_id?.id, line.qty, line.price_unit, line.discount,
            line.customer_note, line.tax_ids?.map((tax) => tax.id), line.pricing_rule_id?.id,
            line.promo_reward_id?.id, line.tint_color_code, line.combo_parent_id?.uuid,
        ]),
    ]);
}
