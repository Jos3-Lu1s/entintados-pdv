import fs from "node:fs";
import assert from "node:assert/strict";

const source = fs.readFileSync(new URL("../static/src/app/utils/invoice_options.js", import.meta.url), "utf8");
const { canSplitInvoice, setInvoiceSplitCount, initializePaymentInvoice } = await import(
    "data:text/javascript;base64," + Buffer.from(source).toString("base64"));
const makeOrder = (values = {}) => ({
    uiState: {}, lines: [], payment_ids: [], state: "draft", to_invoice: false,
    getPartner: () => ({ l10n_mx_edi_usage: "G03" }),
    // Como en México: sin uso de CFDI no se puede marcar para facturar.
    setToInvoice(value) { this.to_invoice = Boolean(value && this.l10n_mx_edi_usage); }, ...values,
});
const order = makeOrder();
initializePaymentInvoice(order, true);
assert.equal(order.l10n_mx_edi_usage, false, "The cashier must choose the CFDI usage, even if the customer has one");
assert.equal(order.to_invoice, false);
assert.equal(order.l10n_mx_edi_cfdi_to_public, false);
order.l10n_mx_edi_usage = "G01";
initializePaymentInvoice(order, true);
assert.equal(order.l10n_mx_edi_usage, "G01", "The chosen usage survives payment screen remounts");
assert.equal(order.to_invoice, true, "Choosing the usage enables the invoice");
const saved = makeOrder({ l10n_mx_edi_usage: "G01", l10n_mx_edi_cfdi_to_public: true,
    invoice_split_count: 3, uiState: { invoice_split_count: 3, paymentInvoiceDefaultApplied: true } });
initializePaymentInvoice(saved, true);
assert.equal(saved.l10n_mx_edi_usage, "G01");
assert.equal(saved.l10n_mx_edi_cfdi_to_public, true);
assert.equal(saved.invoice_split_count, 3);
assert.equal(setInvoiceSplitCount(saved, "4"), 4);
assert.equal(saved.uiState.invoice_split_count, 4);
assert.equal(saved.invoice_split_count, 4);
for (const values of [
    { pos_payment_flow: "credit" }, { pos_payment_flow: "ppd_partial" },
    { l10n_mx_edi_payment_policy: "PPD" },
    { payment_ids: [{ amount: 10, payment_method_id: { type: "pay_later" } }] },
]) {
    const credit = makeOrder(values);
    assert.equal(canSplitInvoice(credit), false);
    assert.equal(setInvoiceSplitCount(credit, 5), 1);
}
for (const values of [
    { lines: [{ settled_invoice_id: { id: 1 } }] },
    { lines: [{ settled_order_id: { account_move: { id: 2 } } }] },
    { finalized: true }, { state: "paid" }, { state: "done" },
]) {
    const excluded = makeOrder(values);
    initializePaymentInvoice(excluded, true);
    assert.equal(excluded.to_invoice, false);
}
for (const value of ["", "bad", "0", "-5"]) {
    assert.equal(setInvoiceSplitCount(makeOrder(), value), 1);
}
console.log("PASS: CFDI usage chosen by the cashier, saved fiscal choices, ordinary split counts, credit/PPD restrictions, collections and finalized orders preserved.");
