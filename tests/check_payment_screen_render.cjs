// Render the real payment summary with Odoo's installed Owl in an isolated DOM.
const fs = require('node:fs');
const path = require('node:path');
const os = require('node:os');
const assert = require('node:assert/strict');
const runtime = process.argv[2] || path.join(os.tmpdir(), 'owl-render-check');
if (!['owl.js', 'node_modules/jsdom'].every((file) => fs.existsSync(path.join(runtime, file)))) {
    console.error(`Falta el entorno de renderizado en ${runtime}.\n` +
        `Prepararlo con: npm install --prefix "${runtime}" jsdom@26\n` +
        'y copiar ahí addons/web/static/lib/owl/owl.js de Odoo, o indicar otra carpeta como primer argumento.');
    process.exit(1);
}
const { JSDOM } = require(path.join(runtime, 'node_modules/jsdom'));
const dom = new JSDOM('<!doctype html><html><body><main id="app"></main></body></html>', {
    runScripts: 'outside-only', pretendToBeVisual: true, url: 'http://localhost/',
});
const w = dom.window;
w.eval(fs.readFileSync(path.join(runtime, 'owl.js'), 'utf8'));
const { Component, App, reactive, useEffect } = w.owl;
const root = path.join(__dirname, '..');
const read = (file) => fs.readFileSync(path.join(root, file), 'utf8');
const readModule = (file) => read(file).replace(/^import\s[^;]*;\r?\n/gm, '').replace(/^export /gm, '');
const componentXml = read('static/src/app/components/customer_payment_summary/customer_payment_summary.xml').replace(/^<\?xml[^>]*\?>\s*/, '');
const template = `<templates>${componentXml}<t t-name="PaymentFixture"><CustomerPaymentSummary currentOrder="currentOrder"/></t><t t-name="entintados_pdv.CustomerContactInfo"><span>Cliente</span></t></templates>`;
class CustomerContactInfo extends Component {
    static template = 'entintados_pdv.CustomerContactInfo';
    static props = { partner: { type: Object, optional: true } };
}
const utils = new w.Function(readModule('static/src/app/utils/invoice_options.js') +
    '; return {canSplitInvoice, initializePaymentInvoice, isInvoiceCollection, setInvoiceSplitCount};')();
const componentSource = readModule('static/src/app/components/customer_payment_summary/customer_payment_summary.js');
const CustomerPaymentSummary = new w.Function('Component', 'useEffect', 'onMounted', 'formatFloat', 'usePos', 'ProductInfoPopup', 'CustomerContactInfo', 'customerSummary',
    ...Object.keys(utils), componentSource + '; return CustomerPaymentSummary;')(
    Component, useEffect, (fn) => fn(), String, () => ({ company: { country_id: { code: 'MX' } }, config: { _l10n_mx_edi_usage: [{ value: 'G01', name: 'Adquisición de mercancías' }, { value: 'G03', name: 'Gastos en general' }] }, models: { 'account.payment.term': { getAll: () => [] } } }),
    { prototype: { _hasMarginsCostsAccessRights: () => false } }, CustomerContactInfo,
    () => ({ rows: [], showMargins: false, gross: 100, discounts: 0, promotions: 0,
        subtotal: 100, taxes: [], tax: 16, rounding: 0, total: 116 }), ...Object.values(utils));
class PaymentScreen extends Component {
    static template = 'PaymentFixture';
    static components = { CustomerPaymentSummary, CustomerContactInfo };
    static props = {};
    setup() {
        this.order = reactive({
            uuid: 'render-check', state: 'draft', lines: [], payment_ids: [], uiState: {},
            to_invoice: false, currency: { isZero: () => true },
            getPartner: () => null,
            isToInvoice() { return this.to_invoice; },
            setToInvoice(value) { this.to_invoice = value; },
        });
        this.pos = { company: { country_id: { code: 'MX' } }, config: {
            _l10n_mx_edi_usage: [{ value: 'G01', name: 'Adquisición de mercancías' }, { value: 'G03', name: 'Gastos en general' }],
        } };
    }
    onMounted() {}
    get currentOrder() { return process.argv.includes('--missing-order') ? undefined : this.order; }
}
function patch(target, extension) {
    const parent = Object.create(Object.getPrototypeOf(target));
    Object.defineProperties(parent, Object.getOwnPropertyDescriptors(target));
    Object.setPrototypeOf(extension, parent);
    Object.defineProperties(target, Object.getOwnPropertyDescriptors(extension));
}
const overrideSource = readModule('static/src/app/overrides/payment_screen.js');
new w.Function('patch', 'PaymentScreen', 'PaymentScreenStatus', 'CustomerPaymentSummary',
    ...Object.keys(utils), overrideSource)(patch, PaymentScreen, PaymentScreen, CustomerPaymentSummary, ...Object.values(utils));
(async () => {
    try {
        const app = new App(PaymentScreen, { templates: template,
            env: { utils: { formatCurrency: (amount) => '$' + amount } } });
        const component = await app.mount(w.document.querySelector('#app'));
        await new Promise((resolve) => w.setTimeout(resolve, 60));
        if (process.argv.includes('--missing-order')) {
            assert.equal(w.document.querySelector('#payment_invoice_usage'), null);
            console.log('PASS: actual Owl payment summary tolerates a cold reload before the order is available.');
            app.destroy();
            return;
        }
        assert.ok(w.document.querySelector('#payment_invoice_usage'));
        assert.deepEqual(Array.from(w.document.querySelector('#payment_invoice_usage').options, (option) => option.value),
            ['', 'G01', 'G03']);
        assert.equal(w.document.querySelector('#payment_invoice_usage').value, '');
        assert.ok(w.document.querySelector('#payment_invoice_public'));
        assert.ok(w.document.querySelector('#payment_invoice_count'));
        assert.equal(component.currentOrder.to_invoice, true);
        console.log('PASS: actual Owl payment template mounts with all three invoice selectors and invoicing enabled.');
        app.destroy();
    } catch (error) {
        console.error(error.stack);
        for (let cause = error.cause; cause; cause = cause.cause) console.error('CAUSE:', cause.stack);
        process.exitCode = 1;
    } finally { w.close(); }
})();
