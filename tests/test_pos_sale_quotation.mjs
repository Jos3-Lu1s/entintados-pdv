import test from 'node:test';
import assert from 'node:assert/strict';
import fs from 'node:fs';
import vm from 'node:vm';

const readOverride = (name) => fs.readFileSync(new URL(`../static/src/app/overrides/${name}`, import.meta.url), 'utf8')
    .replace(/^import [\s\S]*?;\r?\n/gm, '');
const source = readOverride('pos_sale_quotation.js') + readOverride('sale_order_import.js');
const readUtil = (name) => fs.readFileSync(new URL(`../static/src/app/utils/${name}`, import.meta.url), 'utf8')
    .replace(/^export /gm, '');
const quotationUtils = readUtil('quotation_print.js') + readUtil('sale_order_import.js');

function fixture(fail = false, quotationChoice = "save") {
    class ControlButtons {}
    class TicketScreen {}
    class NativeProductScreen { setup() {} }
    class ProductScreen extends NativeProductScreen {}
    const productEffects = [];
    class NativePosStore {
        async _processSaleOrder() {
            assert.fail('The native action menu must not open');
        }
        pay() {
            assert.ok(this.getOrder().lines.some((line) => line.refunded_orderline_id));
            return 'payment';
        }
        async settleSO(saleOrder) {
            (this.nativeSettled ||= []).push({ id: saleOrder.id, lines: saleOrder.order_line?.map((line) => line.id) });
            this.getOrder().setPricelist(saleOrder.pricelist_id);
        }
        async handleComboProduct(values) {
            const [included, extras] = values.payload;
            values.combo_line_ids = [...included, ...extras].map((conf) => ['create', {
                combo_item_id: conf.combo_item_id, qty: conf.qty * values.qty,
            }]);
            return true;
        }
        async addLineToCurrentOrder(values) {
            return { ...values, combo_line_ids: (values.combo_line_ids || []).map(([, child]) => ({
                ...child, update(changes) { Object.assign(this, changes); },
            })) };
        }
        _refreshLinePromotions(order) {
            (this.promotionRefreshes ||= []).push(order);
        }
    }
    class PosStore extends NativePosStore {}
    class NativePosOrderline {
        setQuantityFromSOL(saleOrderLine) {
            this.qty = saleOrderLine.product_uom_qty;
        }
    }
    class PosOrderline extends NativePosOrderline {}
    const BranchStockDialog = class {};
    class NativeOrderSummary {
        async onOrderlineLongPress() {
            return 'configurator';
        }
    }
    class OrderSummary extends NativeOrderSummary {}
    const signature = vm.runInNewContext(quotationUtils + source + "\nquotationDraftSignature;", {
        ControlButtons, TicketScreen, PosStore, OrderSummary, PosOrderline, ProductScreen,
        PosOrder: class {}, PaymentScreen: class {}, SelectionPopup: class {},
        makeAwaitable: async () => quotationChoice,
        useEffect: (...args) => productEffects.push(args), useService() {}, ask: async () => true,
        BranchStockDialog, FormViewDialog: class {}, SelectCreateDialog: class {},
        requiresPosStock: (product) => Boolean(product?.is_storable),
        downloadFile: (...args) => downloads.push(args),
        isTintColorant: (line) => Boolean(line.is_tint_colorant),
        isTintedBase: (line) => Boolean(line.is_tinted_base),
        computeTintedPriceDetails: (pos, base, formula, partner, doses) => ({
            finalPrice: base.lst_price + doses.reduce((sum, dose) => sum + dose.points * dose.colorant.lst_price, 0),
        }),
        orderPricelist: (order) => order?.pricelist_id || false,
        orderMoneyFormatter: () => (amount) => `$ ${amount.toFixed(2)}`,
        applyTintPriceOrigin: (line) => Object.assign(line, { price_origin: 'tint', price_origin_label: 'Entintado' }),
        syncTintColorantsOrigin: (line) => (line.combo_line_ids || []).forEach((child) => Object.assign(child, {
            price_origin: line.price_origin, price_origin_label: line.price_origin_label,
        })),
        _t: (text, ...values) => (values[0] && typeof values[0] === 'object'
            ? text.replace(/%\((\w+)\)s/g, (_match, key) => values[0][key])
            : values.reduce((result, value) => result.replace('%s', value), text)),
        patch: (target, extension) => {
            Object.setPrototypeOf(extension, Object.getPrototypeOf(target));
            Object.defineProperties(target, Object.getOwnPropertyDescriptors(extension));
        } });
    const calls = [];
    const downloads = [];
    const order = { id: 'local', uuid: 'ticket', state: 'draft', payment_ids: [],
        getPartner: () => ({ id: 1 }), lines: [{ uuid: 'line', product_id: { id: 2 }, qty: 1, price_unit: 100, discount: 0 }],
        setOrderPrices() { calls.push('prices'); this.lines[0].price_unit = 120; },
        serializeForORM() { return { uuid: this.uuid, state: this.state, price: this.lines[0].price_unit }; } };
    const button = new ControlButtons();
    Object.assign(button, { dialog: {}, props: {}, notification: { add() {} },
        quotationUI: { block() {}, unblock() { calls.push('unblock'); } },
        pos: Object.assign(new PosStore(), { getOrder: () => order, getOpenOrders: () => [order],
            notification: { add() {} }, getSyncAllOrdersContext: () => ({ config_id: 1 }),
            data: { call: async (model, method, args) => {
                calls.push({ model, method, args });
                if (fail) throw new Error('No connection');
                return { id: 42, name: 'S00042' };
            } },
            removePendingOrder() { calls.push('removePending'); }, removeOrder() { calls.push('remove'); },
            navigate() {}, addNewOrder() {} }) });
    return {
        button, calls, PosStore, PosOrderline, TicketScreen, BranchStockDialog, OrderSummary,
        downloads, ProductScreen, productEffects, signature,
    };
}

test('saves and leaves an imported ticket without cancelling it', async () => {
    const { button } = fixture();
    const order = button.pos.getOrder();
    order.lines[0].sale_order_origin_id = { id: 42 };
    const actions = [];
    button.pos.syncAllOrders = async ({ orders, context, force }) => {
        assert.equal(orders[0], order);
        assert.equal(context.pos_save_quotation_uuid, order.uuid);
        assert.equal(force, true);
        actions.push('sync');
        return [order];
    };
    button.props.close = () => actions.push('close');
    button.pos.navigate = (screen) => actions.push(screen);
    assert.equal(button.canLeaveImportedQuotation, true);
    await button.leaveImportedQuotation();
    assert.deepEqual(actions, ['sync', 'close', 'TicketScreen']);
    assert.equal(order.state, 'draft');
});

test('discards the POS ticket without asking the server to save the quotation', async () => {
    const { button } = fixture(false, "discard");
    const order = button.pos.getOrder();
    order.lines[0].sale_order_origin_id = { id: 42 };
    const actions = [];
    button.pos.deleteOrders = async ([discarded]) => {
        assert.equal(discarded, order);
        actions.push('discard');
        return true;
    };
    button.pos.afterOrderDeletion = async () => actions.push('afterDelete');
    button.pos.syncAllOrders = () => assert.fail('Discard must never save the quotation');
    button.pos.navigate = (screen) => actions.push(screen);
    await button.leaveImportedQuotation();
    assert.deepEqual(actions, ['discard', 'afterDelete', 'TicketScreen']);
});

test('queues edits to an imported draft for synchronization before payment', () => {
    const { ProductScreen, productEffects } = fixture();
    const order = { id: 10, state: 'draft', uiState: {}, lines: [{ uuid: 'line', qty: 2 }] };
    const pending = [];
    const screen = Object.assign(new ProductScreen(), {
        currentOrder: order,
        pos: {
            addPendingOrder: (ids) => pending.push(...ids),
            syncAllOrdersDebounced: () => pending.push('sync'),
        },
    });
    screen.setup();
    const [schedule, dependencies] = productEffects[0];
    schedule(...dependencies());
    assert.deepEqual(pending, []);
    order.lines[0].sale_order_origin_id = { id: 42 };
    const initial = dependencies()[1];
    schedule(...dependencies());
    order.lines[0].qty = 3;
    assert.notEqual(dependencies()[1], initial);
    schedule(...dependencies());
    order.lines = [];
    schedule(...dependencies());
    assert.deepEqual(pending, [10, 'sync', 10, 'sync', 10, 'sync']);
});

test('filters orders marked To Invoice and invoiced quotations from the import selector', async () => {
    const { button } = fixture();
    let options;
    let selected;
    button.dialog.add = (_dialog, props) => { options = props; };
    button.pos.currency = { id: 5 };
    button.pos.onClickSaleOrder = (id) => { selected = id; };

    button.onClickQuotation();
    assert.equal(options.resModel, 'sale.order');
    assert.equal(JSON.stringify(options.domain), JSON.stringify([
        ['state', '!=', 'cancel'],
        ['invoice_status', '!=', 'to invoice'],
        ['pos_has_active_invoice', '=', false],
        ['currency_id', '=', 5],
        ['amount_unpaid', '>', 0],
        ['partner_id', 'any', [['id', 'child_of', [1]]]],
    ]));
    await options.onSelected([42]);
    assert.equal(selected, 42);
});

test('downloads the linked quotation from the clicked ticket row', async () => {
    const { TicketScreen, downloads } = fixture();
    const screen = new TicketScreen();
    const calls = [];
    screen.pos = { data: { call: async (...args) => { calls.push(args); return 'JVBERi0='; } },
        lastCreatedSaleQuotation: { id: 99 }, getOrder: () => ({
        lines: [{ sale_order_origin_id: { id: 42 } }],
    }) };
    const row = { tracking_number: '7015', lines: [{ sale_order_line_id: { order_id: { id: 43 } } }] };
    const unlinked = { lines: [] };

    assert.equal(screen.canDownloadQuotation(unlinked), false);
    await screen.onClickDownloadQuotation(unlinked);
    assert.equal(screen.canDownloadQuotation(row), true);
    await screen.onClickDownloadQuotation(row);
    assert.equal(calls.length, 1);
    assert.equal(calls[0][1], 'print_linked_sale_quotation_from_ui');
    assert.equal(calls[0][2][0], 43);
    assert.equal(downloads[0][1], 'Cotización 7015.pdf');
});

test('the ticket trash saves the clicked imported quotation even when another ticket is active', async () => {
    const { button, TicketScreen } = fixture();
    const row = { id: 23, uuid: 'clicked', state: 'draft', lines: [{ sale_order_origin_id: { id: 43 } }] };
    const active = button.pos.getOrder();
    const screen = Object.assign(new TicketScreen(), { pos: button.pos, dialog: {}, getSelectedOrder: () => row });
    button.pos.getOpenOrders = () => [active, row];
    button.pos.deleteOrders = () => assert.fail('Saving must keep the ticket pending');
    let synced = false;
    button.pos.syncAllOrders = async ({ orders, context }) => {
        assert.equal(orders[0], row);
        assert.equal(context.pos_save_quotation_uuid, row.uuid);
        synced = true;
        return [row];
    };
    await screen.onDeleteOrder(row);
    assert.equal(synced, true);
    assert.equal(button.pos.getOrder(), active);
});

test('downloads the full PDF of a draft created in the POS from its row', async () => {
    const { button, TicketScreen, calls, downloads } = fixture();
    const screen = Object.assign(new TicketScreen(), { pos: button.pos });
    const row = {
        state: 'draft', uuid: 'local-row', tracking_number: '7013', getPartner: () => ({ id: 2 }),
        payment_ids: [{ id: 1, amount: 10 }], amount_paid: 10,
        lines: [{ serializeForORM: () => ({ product_id: 12 }) }],
        setOrderPrices() {}, serializeForORM() { return { uuid: this.uuid, state: this.state }; },
    };
    button.pos.data.call = async (_model, method, [snapshot]) => {
        assert.equal(method, 'print_sale_quotation_from_ui');
        assert.equal(snapshot.uuid, row.uuid);
        assert.equal(snapshot.lines[0][2].product_id, 12);
        assert.equal(snapshot.payment_ids.length, 0);
        assert.equal(snapshot.amount_paid, 0);
        calls.push('print');
        return 'JVBERi0=';
    };
    assert.equal(screen.canDownloadQuotation(row), true);
    await screen.onClickDownloadQuotation(row);
    assert.deepEqual(calls, ['print']);
    assert.equal(downloads.length, 1);
    assert.equal(downloads[0][1], 'Cotización 7013.pdf');
    assert.equal(row.payment_ids.length, 1);
});

test('opens the sales quotation in a new ticket when the current one has lines', async () => {
    const { PosStore } = fixture();
    const firstQuotation = { id: 42, partner_id: { id: 1 }, fiscal_position_id: { id: 7 } };
    const secondQuotation = { ...firstQuotation, id: 43 };
    const newOrder = () => ({
        getName: () => '6009',
        lines: [],
        setPartner(partner) { this.partner_id = partner; },
        update(values) { Object.assign(this, values); },
    });
    const original = newOrder();
    let current = original;
    const notices = [];
    const store = Object.assign(new PosStore(), {
        getOrder: () => current,
        getOpenOrders: () => current === original ? [original] : [original, current],
        addNewOrder() { current = newOrder(); },
        async settleSO(quotation, fiscalPosition) {
            assert.equal(current.partner_id, quotation.partner_id);
            assert.equal(current.fiscal_position_id, fiscalPosition);
            current.lines.push({ sale_order_origin_id: quotation });
        },
        selectOrderLine(order, line) { assert.equal(line, order.lines.at(-1)); },
        notification: { add: (...args) => notices.push(args) },
    });

    await store._processSaleOrder(firstQuotation);
    assert.equal(current, original);
    assert.equal(notices.length, 0);
    assert.equal(await store._processSaleOrder(firstQuotation), undefined);
    assert.equal(current, original);
    assert.equal(original.lines.length, 1);
    assert.match(notices[0][0], /ya está en la orden 6009/);
    assert.equal(notices[0][1].type, 'warning');
    await store._processSaleOrder(secondQuotation);
    const next = current;
    assert.equal(next, current);
    assert.notEqual(next, original);
    assert.equal(next.lines.length, 1);
    assert.equal(next.lines[0].sale_order_origin_id, secondQuotation);
    assert.equal(original.lines.length, 1);
    assert.equal(original.lines[0].sale_order_origin_id, firstQuotation);
    assert.equal(notices[1][1].type, 'warning');
    assert.match(notices[1][0], /se abrirá en una orden nueva/);
    assert.equal(await store._processSaleOrder(firstQuotation), undefined);
    assert.equal(current, next);
    assert.equal(next.lines.length, 1);
    assert.match(notices[2][0], /ya está en la orden 6009/);

    const captured = newOrder();
    const product = { product_id: { id: 7 } };
    captured.lines.push(product);
    current = captured;
    const thirdQuotation = { ...firstQuotation, id: 44 };
    await store._processSaleOrder(thirdQuotation);
    assert.notEqual(current, captured);
    assert.deepEqual(captured.lines, [product]);
    assert.equal(current.lines[0].sale_order_origin_id, thirdQuotation);
    assert.match(notices[3][0], /se abrirá en una orden nueva/);
});

test('prints the original Sales quotation for an imported ticket', async () => {
    const { button, calls, signature } = fixture();
    const order = button.pos.getOrder();
    const quotation = { id: 43, name: 'S00114' };
    order.lines[0].sale_order_origin_id = quotation;
    order.uiState = { quotationDraftSignature: signature(order) };
    button.pos.lastCreatedSaleQuotation = { id: 99 };
    button.pos.data.call = async (_model, method, [id]) => {
        calls.push([method, id]);
        return 'JVBERi0=';
    };

    assert.equal(button.canPrintCurrentQuotation, false);
    await button.onClickPrintCurrentQuotation();
    assert.equal(calls.length, 0);
    await button.onClickPrintSaleQuotation();
    assert.deepEqual(calls, [['print_linked_sale_quotation_from_ui', 43]]);
});

test('saves the edits of a linked ticket before downloading its quotation from the row', async () => {
    const { button, calls, TicketScreen, signature } = fixture();
    const row = button.pos.getOrder();
    row.lines[0].sale_order_origin_id = { id: 43, name: 'S00114' };
    row.uiState = { quotationDraftSignature: signature(row) };
    row.lines.push({ uuid: 'added', product_id: { id: 29 }, qty: 2 });
    button.pos.syncAllOrders = async ({ orders, context }) => {
        assert.equal(orders[0].lines[1].product_id.id, 29);
        assert.equal(context.pos_save_quotation_uuid, row.uuid);
        calls.push('save');
        return [row];
    };
    button.pos.data.call = async (_model, method, [id]) => {
        calls.push([method, id]);
        return 'JVBERi0=';
    };
    const screen = Object.assign(new TicketScreen(), { pos: button.pos, dialog: {} });
    await screen.onClickDownloadQuotation(row);
    assert.deepEqual(calls, ['save', ['print_linked_sale_quotation_from_ui', 43]]);
    assert.equal(row.uiState.quotationDraftSignature, signature(row));
});

test('printing the saved version preserves payments and does not save the edits', async () => {
    const { button, calls } = fixture(false, 'discard');
    const order = button.pos.getOrder();
    order.lines[0].sale_order_origin_id = { id: 43 };
    order.payment_ids.push({ amount: 10 });
    button.pos.syncAllOrders = () => assert.fail('Cannot save edits when printing the saved version');
    button.pos.deleteOrders = () => assert.fail('Cannot delete an order with payments');
    await button.onClickPrintSaleQuotation();
    assert.equal(order.payment_ids.length, 1);
    assert.equal(calls[0].method, 'print_linked_sale_quotation_from_ui');
});

test('settles with the customer pricelist available in the POS, not the quotation one', async () => {
    const { PosStore } = fixture();
    const quotationPricelist = { id: 1 };
    const customerPricelist = { id: 2 };
    const posPricelist = { id: 3 };
    const order = { lines: [], partner: null, pricelist_id: null, refreshOrderPricing() {},
        getPartner() { return this.partner; }, setPricelist(pricelist) { this.pricelist_id = pricelist; } };
    const store = Object.assign(new PosStore(), {
        getOrder: () => order,
        config: { pricelist_id: posPricelist, use_presets: false },
        models: { 'product.pricelist': [quotationPricelist, customerPricelist, posPricelist] },
    });

    order.partner = { property_product_pricelist: { id: 2 } };
    await store.settleSO({ pricelist_id: quotationPricelist, order_line: [] });
    assert.equal(order.pricelist_id, customerPricelist);

    order.partner = { property_product_pricelist: { id: 99 } };
    await store.settleSO({ pricelist_id: quotationPricelist, order_line: [] });
    assert.equal(order.pricelist_id, posPricelist);
});

test('settling drops quotation prices and discounts before one final recalculation', async () => {
    const { PosStore } = fixture();
    const quoted = (id) => ({ sale_order_line_id: { id, is_downpayment: false }, price_type: 'automatic',
        price_unit: 90, discount: 10, pricing_rule_type: 'manual', pricing_rule_origin: 'Manual 10%',
        pricing_rule_id: false, promo_reward_id: { id: 7 } });
    const lines = [quoted(1), quoted(2), quoted(3)];
    const deduction = { sale_order_line_id: { id: 4, is_downpayment: true }, price_type: 'automatic',
        price_unit: -50, discount: 0 };
    const tinted = { ...quoted(5), is_tinted_base: true, product_id: { lst_price: 200 } };
    const captured = { product_id: { id: 9 }, price_type: 'manual', discount: 3 };
    const order = { lines: [...lines, deduction, tinted, captured], refreshed: [],
        getPartner: () => null, setPricelist() {}, _writeLinePrice(line, price) { line.price_unit = price; },
        refreshOrderPricing() { this.refreshed.push(this.lines.map((line) => line.discount)); } };
    const store = Object.assign(new PosStore(), {
        getOrder: () => order, config: { pricelist_id: { id: 3 }, use_presets: false },
        models: { 'product.pricelist': [] },
    });

    await store.settleSO({ pricelist_id: { id: 1 }, order_line: [] });
    for (const line of lines) {
        assert.equal(line.price_type, 'original');
        assert.equal(line.discount, 0);
        assert.equal(line.pricing_rule_type, 'none');
        assert.equal(line.promo_reward_id, false);
    }
    assert.equal(deduction.price_type, 'automatic');
    assert.equal(tinted.discount, 0);
    assert.equal(tinted.price_type, 'manual');
    assert.equal(captured.discount, 3);
    assert.deepEqual(order.refreshed, [[0, 0, 0, 0, 0, 3]]);
});

test('lets the POS promotion engine decide after the final recalculation', async () => {
    const { PosStore } = fixture();
    const line = { sale_order_line_id: { id: 1, is_downpayment: false }, price_type: 'automatic',
        discount: 15, pricing_rule_type: 'promo', promo_reward_id: { id: 7 } };
    const steps = [];
    const order = { lines: [line], getPartner: () => null, setPricelist() {},
        refreshOrderPricing() { steps.push('pricing'); } };
    const store = Object.assign(new PosStore(), {
        getOrder: () => order, config: { pricelist_id: { id: 3 }, use_presets: false },
        models: { 'product.pricelist': [] },
        _refreshLinePromotions(target) { steps.push(['promotions', target, target.lines[0].promo_reward_id]); },
    });

    await store.settleSO({ order_line: [] });
    assert.deepEqual(steps, ['pricing', ['promotions', order, false]]);
});

function tintFixture(snapshot, products) {
    const { PosStore } = fixture();
    const line = { sale_order_line_id: { id: 1, is_downpayment: false, tint_snapshot: snapshot },
        is_tinted_base: true, product_id: { lst_price: 200, display_name: 'Base W' }, price_type: 'automatic',
        price_unit: 224, discount: 10, pricing_rule_type: 'promo', promo_reward_id: { id: 7 } };
    const notices = [];
    const order = { lines: [line], getPartner: () => null, setPricelist() {},
        _writeLinePrice(target, price) { target.price_unit = price; },
        refreshOrderPricing() { line.price_origin = 'tint'; } };
    const byId = new Map(products.map((product) => [product.id, product]));
    const store = Object.assign(new PosStore(), {
        getOrder: () => order, config: { pricelist_id: { id: 3 }, use_presets: false },
        notification: { add: (...args) => notices.push(args) },
        models: { 'product.pricelist': [], 'product.product': { get: (id) => byId.get(id) } },
    });
    return { store, line, notices };
}

test('reprices a quoted tint with today base and colorant prices on the frozen points', async () => {
    const snapshot = { doses: [{ product_id: 21, points: 12, name: 'Colorante A', unit_price: 1 }] };
    const { store, line, notices } = tintFixture(snapshot, [{ id: 21, lst_price: 2 }]);

    await store.settleSO({ order_line: [] });
    assert.equal(line.price_unit, 224);
    assert.equal(line.price_type, 'manual');
    assert.equal(line.price_origin, 'tint');
    assert.equal(line.discount, 0);
    assert.equal(line.promo_reward_id, false);
    assert.equal(notices.length, 0);
});

test('keeps the quoted tint price when a colorant is not loaded in the POS', async () => {
    const snapshot = { doses: [{ product_id: 21, points: 12, name: 'Colorante A' }] };
    const { store, line, notices } = tintFixture(snapshot, []);

    await store.settleSO({ order_line: [] });
    assert.equal(line.price_unit, 224);
    assert.equal(line.price_type, 'manual');
    assert.equal(line.price_origin, 'manual');
    assert.equal(notices.length, 1);
    assert.match(notices[0][0], /Colorante A/);
});

function totalFixture(lineTotal) {
    const { PosStore, PosOrderline } = fixture();
    const quotation = { id: 42, name: 'S00042', order_line: [] };
    const line = Object.assign(new PosOrderline(), {
        sale_order_line_id: { id: 1, is_downpayment: false }, sale_order_origin_id: quotation,
        price_type: 'automatic', discount: 10, priceIncl: lineTotal,
    });
    // Ventas cotizó 4 cajas (8 piezas) por $464; la caja trae las 8 piezas.
    line.setQuantityFromSOL({ product_uom_qty: 8, price_total: 464 });
    const notices = [];
    const order = { lines: [line], getPartner: () => null, setPricelist() {}, refreshOrderPricing() {} };
    const store = Object.assign(new PosStore(), {
        getOrder: () => order, config: { pricelist_id: { id: 3 }, use_presets: false },
        models: { 'product.pricelist': [] },
        currency: { isZero: (value) => Math.abs(value) < 0.005 },
        env: { utils: { formatCurrency: (value) => `$ ${value.toFixed(2)}` } },
        notification: { add: (...args) => notices.push(args) },
    });
    return { store, quotation, line, notices };
}

test('warns with both totals when current rules change the quoted amount', async () => {
    const { store, quotation, line, notices } = totalFixture(406);

    await store.settleSO(quotation);
    assert.equal(line.qty, 8);
    assert.equal(notices.length, 1);
    assert.equal(notices[0][1].type, 'warning');
    assert.equal(notices[0][0],
        'La cotización S00042 valía $ 464.00; con las reglas vigentes el ticket queda en $ 406.00.');
});

test('does not warn when the ticket keeps the quoted amount', async () => {
    const { store, quotation, notices } = totalFixture(464);

    await store.settleSO(quotation);
    assert.equal(notices.length, 0);
});

test('prints all current order lines without converting or removing the ticket', async () => {
    const { button, calls, downloads } = fixture();
    const order = button.pos.getOrder();
    button.pos.lastCreatedSaleQuotation = { id: 99 };
    const base = order.lines[0];
    base.serializeForORM = () => ({ uuid: base.uuid, product_id: 2, price_subtotal: base.price_subtotal });
    order.lines.push({
        combo_parent_id: base,
        serializeForORM: () => ({ uuid: 'component', product_id: 3 }),
    });
    order.amount_total = 0;
    order.tracking_number = '6009';
    order.setOrderPrices = () => {
        calls.push('prices');
        order.amount_total = 65076.70;
        order.amount_tax = 8976.10;
        base.price_subtotal = 56100.60;
    };
    order.serializeForORM = () => ({ state: 'draft', lines: [], amount_total: order.amount_total,
        amount_tax: order.amount_tax });
    button.pos.data.call = async (model, method, [snapshot]) => {
        assert.equal(model, 'pos.order');
        assert.equal(method, 'print_sale_quotation_from_ui');
        assert.equal(snapshot.amount_total, 65076.70);
        assert.equal(snapshot.tracking_number, '6009');
        assert.equal(snapshot.amount_tax, 8976.10);
        assert.equal(JSON.stringify(snapshot.lines), '[[0,0,{"uuid":"line","product_id":2,"price_subtotal":56100.6,"combo_parent_id":false}],[0,0,{"uuid":"component","product_id":3,"combo_parent_id":"line"}]]');
        return 'JVBERi0=';
    };
    await button.onClickPrintCurrentQuotation();
    assert.deepEqual(downloads, [['data:application/pdf;base64,JVBERi0=', 'Cotización 6009.pdf', 'application/pdf']]);
    assert.deepEqual(calls, ['prices', 'unblock']);
    assert.equal(button.pos.getOrder(), order);
});

test('opens the original invoice when SAT confirmation is pending', async () => {
    const { button } = fixture();
    button.pos.session = { id: 7 };
    button.pos.data.call = async (model, method, args) => {
        assert.equal(method, 'restore_order');
        assert.equal(JSON.stringify(args), '["pos.order",8,7,true]');
        return { invoice_id: 9 };
    };
    let opened;
    button.dialog.add = (dialog, props) => { opened = props; };
    await button.recoverReinvoiceTicket('pos.order', 8);
    assert.equal(opened.resModel, 'account.move');
    assert.equal(opened.resId, 9);
});

test('selects the new draft ticket after restoring an order from Ventas', async () => {
    const { button } = fixture();
    button.pos.session = { id: 7 };
    button.pos.data.call = async () => ({ uuid: 'replacement' });
    const replacement = { uuid: 'replacement', state: 'draft' };
    button.pos.data.loadServerOrders = async () => [replacement];
    let selected;
    button.pos.setOrder = (ticket) => { selected = ticket; };
    await button.recoverReinvoiceTicket('sale.order', 8);
    assert.equal(selected, replacement);
});

test('checks branch availability for the selected line and its tint formula without saving', async () => {
    const { button, calls, BranchStockDialog } = fixture();
    const order = button.pos.getOrder();
    const base = { id: 2, is_storable: true };
    const nativeColorant = { product_id: { id: 3 }, qty: 24, is_tint_colorant: true };
    const importedColorant = { product_id: { id: 3 }, qty: 4, is_tint_colorant: true };
    order.lines = [
        { product_id: base, qty: 1 },
        { product_id: base, qty: 2, combo_line_ids: [nativeColorant] },
        { product_id: base, qty: -1 },
        { product_id: base, qty: 2, combo_line_ids: [importedColorant], sale_order_line_id: {
            tint_snapshot: { base_id: 2, doses: [{ product_id: 3, points: 2 }, { product_id: 5, points: 8 }] },
        } },
        nativeColorant,
        importedColorant,
        { product_id: { id: 4 }, qty: 1 },
    ];
    const stockRows = [{ warehouse: 'Centro', product: 'Base', available: 2, shortage: true }];
    button.pos.config = { id: 7 };
    button.pos.data.call = async (model, method, args) => {
        calls.push([model, method, JSON.stringify(args)]);
        return stockRows;
    };
    let dialogProps;
    button.dialog.add = (component, props) => {
        assert.equal(component, BranchStockDialog);
        dialogProps = props;
    };
    button.onClickQuotationStock();
    assert.equal(calls.length, 0);
    assert.equal(dialogProps.entries.length, 3);
    for (const entry of dialogProps.entries) {
        assert.equal(await dialogProps.loadStock(entry), stockRows);
    }
    assert.deepEqual(calls, [
        ['product.product', 'get_pos_quotation_branch_stock', '[7,{"2":1},{}]'],
        ['product.product', 'get_pos_quotation_branch_stock', '[7,{"2":2},{"3":24}]'],
        ['product.product', 'get_pos_quotation_branch_stock', '[7,{"2":2},{"3":4,"5":16}]'],
    ]);
    order.finalized = true;
    assert.equal(button.canCheckQuotationStock, false);
});

test('loads missing original lines before the native refund payment validation', async () => {
    const { PosStore } = fixture();
    const store = new PosStore();
    const order = { id: 10, uuid: 'refund', isRefund: true, lines: [{}] };
    const calls = [];
    store.getOrder = () => order;
    store.data = { async callRelated(model, method) {
        calls.push(method);
        if (method === 'read_pos_data_uuid') {
            order.lines[0].refunded_orderline_id = { id: 9 };
        }
    } };
    assert.equal(await store.pay(), 'payment');
    assert.deepEqual(calls, ['read_refund_origin_for_payment', 'read_pos_data_uuid']);
});

test('creates quotation using one atomic RPC before removing the ticket', async () => {
    const { button, calls } = fixture();
    await button.onClickCreateSaleQuotation();
    assert.equal(calls[0], 'prices');
    assert.equal(calls[1].method, 'create_sale_quotation_from_ui');
    assert.equal(calls[1].args[0].state, 'draft');
    assert.equal(calls[1].args[1].lines[0][3], calls[1].args[0].price);
    assert.equal(calls[2], 'removePending');
    assert.equal(calls[3], 'remove');
});

test('sends zero for an unset component discount', async () => {
    const { button, calls } = fixture();
    const order = button.pos.getOrder();
    order.lines.push({ uuid: 'colorant', product_id: { id: 3 }, qty: 1, price_unit: 0,
        combo_parent_id: order.lines[0] });
    await button.onClickCreateSaleQuotation();
    assert.equal(calls[1].args[1].lines[1][4], 0);
    assert.equal(calls[1].args[1].lines[1][5], 'line');
});

test('keeps ticket on RPC failure and releases UI for retry', async () => {
    const { button, calls } = fixture(true);
    await button.onClickCreateSaleQuotation();
    assert.equal(calls.includes('remove'), false);
    assert.equal(calls.at(-1), 'unblock');
    assert.equal(button._creatingSaleQuotation, false);
});

test('the native flow never receives combo products, only their package', async () => {
    const { PosStore } = fixture();
    const order = { lines: [], getPartner: () => null, setPricelist() {}, refreshOrderPricing() {} };
    const store = Object.assign(new PosStore(), {
        getOrder: () => order, config: { pricelist_id: { id: 3 }, use_presets: false },
        models: { 'product.pricelist': [] },
    });
    const quotation = { id: 42, name: 'S00042', order_line: [
        { id: 1 },
        { id: 2, product_uom_qty: 1 },
        { id: 3, combo_item_id: { id: 11 }, linked_line_id: { id: 2 } },
    ] };

    await store.settleSO(quotation);
    assert.deepEqual(store.nativeSettled, [{ id: 42, lines: [1, 2] }]);
    assert.equal(quotation.order_line.length, 3);
});

test('rebuilds a quoted combo under its package and links each product to its sale line', async () => {
    const { PosStore } = fixture();
    const mesa = { id: 11, combo_id: { id: 1, qty_free: 1 } };
    const silla = { id: 12, combo_id: { id: 2, qty_free: 1 } };
    const packageSale = { id: 2, product_uom_qty: 2 };
    const mesaSale = { id: 3, combo_item_id: mesa, linked_line_id: { id: 2 }, product_uom_qty: 2, price_total: 200 };
    const sillaSale = { id: 4, combo_item_id: silla, linked_line_id: 2, product_uom_qty: 2, price_total: 100 };
    const otherSale = { id: 5, combo_item_id: mesa, linked_line_id: { id: 9 }, product_uom_qty: 1 };
    const quotation = { id: 42, order_line: [packageSale, mesaSale, sillaSale, otherSale] };
    const store = Object.assign(new PosStore(), {
        getOrder: () => ({ lines: [] }),
        models: { 'sale.order': { get: (id) => (id === 42 ? quotation : undefined) } },
    });

    const line = await store.addLineToCurrentOrder({
        product_id: { type: 'combo' }, qty: 2, sale_order_line_id: packageSale, sale_order_origin_id: { id: 42 },
    }, {}, false);
    assert.equal(line.payload, undefined);
    assert.deepEqual(line.combo_line_ids.map((child) => [child.combo_item_id.id, child.qty]), [[11, 2], [12, 2]]);
    assert.deepEqual(line.combo_line_ids.map((child) => child.sale_order_line_id), [mesaSale, sillaSale]);
    assert.ok(line.combo_line_ids.every((child) => child.sale_order_origin_id.id === 42));
    assert.equal(mesaSale.quotedConverted.product_uom_qty, 2);
    assert.equal(mesaSale.quotedConverted.price_total, 200);
    assert.equal(otherSale.quotedConverted, undefined);
});

test('a product that is not a combo package is added as before', async () => {
    const { PosStore } = fixture();
    const store = Object.assign(new PosStore(), { getOrder: () => ({ lines: [] }), models: {} });
    const line = await store.addLineToCurrentOrder({
        product_id: { type: 'consu' }, sale_order_line_id: { id: 1 }, sale_order_origin_id: { id: 42 },
    }, {}, false);
    assert.deepEqual(line.combo_line_ids, []);
});

test('the quoted combo package and its products are reset before the single recalculation', async () => {
    const { PosStore } = fixture();
    const quoted = (values) => ({ price_type: 'automatic', price_unit: 50, discount: 10, pricing_rule_type: 'manual',
        pricing_rule_origin: 'Manual 10%', pricing_rule_id: false, promo_reward_id: { id: 7 }, ...values });
    const packageLine = quoted({ sale_order_line_id: { id: 2, is_downpayment: false }, product_id: { type: 'combo' } });
    const itemLine = quoted({ sale_order_line_id: { id: 3, is_downpayment: false }, combo_item_id: { id: 11 },
        combo_parent_id: packageLine });
    packageLine.combo_line_ids = [itemLine];
    const order = { lines: [packageLine, itemLine], refreshed: 0, getPartner: () => null, setPricelist() {},
        refreshOrderPricing() { this.refreshed += 1; } };
    const store = Object.assign(new PosStore(), {
        getOrder: () => order, config: { pricelist_id: { id: 3 }, use_presets: false },
        models: { 'product.pricelist': [] },
    });

    await store.settleSO({ id: 42, order_line: [] });
    for (const line of [packageLine, itemLine]) {
        assert.equal(line.price_type, 'original');
        assert.equal(line.discount, 0);
        assert.equal(line.pricing_rule_type, 'none');
        assert.equal(line.promo_reward_id, false);
    }
    assert.equal(order.refreshed, 1);
});

test('a quoted combo cannot be reconfigured from the ticket, a captured one can', async () => {
    const { OrderSummary } = fixture();
    const notices = [];
    const summary = Object.assign(new OrderSummary(), { pos: { notification: { add: (...args) => notices.push(args) } } });
    const packageLine = { product_id: { type: 'combo', display_name: 'Paquete oficina' },
        sale_order_line_id: { id: 2 }, sale_order_origin_id: { id: 42, name: 'S00042' } };
    const itemLine = { product_id: { type: 'consu' }, combo_parent_id: packageLine, sale_order_line_id: { id: 3 } };

    assert.equal(await summary.onOrderlineLongPress({}, packageLine), false);
    assert.equal(await summary.onOrderlineLongPress({}, itemLine), false);
    assert.equal(notices.length, 2);
    assert.match(notices[0][0], /El combo «Paquete oficina» viene de la cotización S00042: cambia la cantidad o quítalo/);
    assert.equal(notices[0][1].type, 'warning');

    const captured = { product_id: { type: 'combo', display_name: 'Paquete' } };
    const regular = { product_id: { type: 'consu' }, sale_order_line_id: { id: 4 } };
    assert.equal(await summary.onOrderlineLongPress({}, captured), 'configurator');
    assert.equal(await summary.onOrderlineLongPress({}, regular), 'configurator');
    assert.equal(notices.length, 2);
});

test('a quoted tinted base comes with its colorants as $0 children, like a tint captured in the POS', async () => {
    const { PosStore } = fixture();
    const tax = { id: 8 };
    const colorantA = { id: 21, product_tmpl_id: { taxes_id: [tax] } };
    const colorantB = { id: 22, product_tmpl_id: { taxes_id: [] } };
    const products = new Map([[21, colorantA], [22, colorantB]]);
    const order = { lines: [] };
    const store = Object.assign(new PosStore(), {
        getOrder: () => order,
        models: { 'product.product': { get: (id) => products.get(id) } },
    });
    const recipe = { base_only: true, color_code: 'QA-AZUL', color_name: 'Azul', doses: [
        { product_id: 21, points: 4 }, { product_id: 22, points: 1.5 }, { product_id: 23, points: 0 },
    ] };

    const line = await store.addLineToCurrentOrder({
        product_id: { type: 'consu' }, qty: 2,
        sale_order_line_id: { id: 1, name: 'Base QA\n+ [QA-AZUL] Azul\nPara fachada',
                              tint_note: 'Para fachada', tint_snapshot: recipe },
    }, {}, false);
    assert.equal(line.is_tinted_base, true);
    assert.equal(line.tint_color_code, 'QA-AZUL');
    assert.equal(line.tint_color_name, 'Azul');
    assert.equal(line.customer_note, 'Para fachada');
    assert.deepEqual(line.combo_line_ids.map((child) => [child.product_id.id, child.qty, child.price_unit, child.unit_points]),
        [[21, 8, 0, 4], [22, 3, 0, 1.5]]);
    assert.ok(line.combo_line_ids.every((child) => child.is_tint_colorant && child.price_type === 'manual'
        && child.order_id === order));
    assert.deepEqual(line.combo_line_ids.map((child) => child.tax_ids.map(([command, record]) => [command, record.id])),
        [[['link', 8]], []]);
});
