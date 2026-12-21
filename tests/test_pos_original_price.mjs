import test from 'node:test';
import assert from 'node:assert/strict';
import fs from 'node:fs';

// Carga los módulos de la caja sin sus imports: cada uno recibe por nombre lo que importa,
// tomado de los módulos ya cargados o de los dobles de abajo.
const pool = {
    _t: (text, values = {}) => String(text).replace(/%\((\w+)\)s/g, (_, key) => values[key]),
    formatCurrency: (amount) => `$ ${Number(amount).toFixed(2)}`,
    roundPrecision: (value, precision) => (precision ? Math.round(value / precision) * precision : value),
    PosOrder: class PosOrder {},
    OrderSummary: class OrderSummary {},
    patch(target, extension) {
        Object.setPrototypeOf(extension, Object.create(Object.getPrototypeOf(target),
            Object.getOwnPropertyDescriptors(target)));
        Object.defineProperties(target, Object.getOwnPropertyDescriptors(extension));
    },
};

function load(path) {
    const raw = fs.readFileSync(new URL(`../static/src/${path}`, import.meta.url), 'utf8');
    const imported = [...raw.matchAll(/^import \{([^}]+)\} from [^;]+;/gm)]
        .flatMap((match) => match[1].split(',').map((name) => name.trim()).filter(Boolean));
    const exported = [...raw.matchAll(/^export (?:async )?(?:function|const|class) (\w+)/gm)].map((match) => match[1]);
    const body = raw.replace(/^import [\s\S]*?;\r?\n/gm, '').replace(/^export /gm, '');
    const exports = new Function(...imported, `${body}\nreturn { ${exported.join(', ')} };`)(
        ...imported.map((name) => pool[name]));
    Object.assign(pool, exports);
}

for (const path of [
    'app/utils/origin_badge.js',
    'app/utils/agreement_rules.js',
    'common/price_origin_display.js',
    'app/utils/pricelist_rules.js',
    'app/utils/tint_order.js',
    'app/utils/combo_rules.js',
    'app/utils/pricing_rules.js',
    'app/overrides/pos_order_pricing.js',
]) {
    load(path);
}
const { PosOrder } = pool;

const base = { id: 5, lst_price: 300, product_tmpl_id: { id: 50, tint_role: 'base' } };
const colorants = [{ id: 8, lst_price: 2 }, { id: 9, lst_price: 48, product_tmpl_id: { uom_id: { factor: 48 } } }];
const partner = { id: 1 };

function productLine(values = {}) {
    return {
        product_id: { id: 3, lst_price: 100, product_tmpl_id: { id: 30 } }, qty: 1, price_unit: 100, discount: 0,
        price_type: 'manual', price_origin: 'manual', pricing_rule_type: 'none', promo_reward_id: false,
        getQuantity() { return this.qty; },
        getPriceExtra() { return this.price_extra || 0; },
        ...values,
    };
}

function order(rules, lines) {
    const record = Object.create(PosOrder.prototype);
    Object.assign(record, {
        lines, finalized: false, pricelist_id: false, currency: null,
        models: {
            'res.partner.discount.rule': { getAll: () => rules },
            'decimal.precision': [{ name: 'Product Price', round: (value) => Math.round(value * 100) / 100 }],
        },
        getPartner: () => partner,
    });
    lines.forEach((line) => { line.models = record.models; });
    return record;
}

test('el original es el precio de lista aunque el precio sea fijo o tecleado', () => {
    const product = { id: 3, lst_price: 100, product_tmpl_id: { id: 30 } };
    const rule = {
        id: 1, partner_id: partner, applied_on: '0_product', rule_type: 'fixed_price', product_id: product,
        fixed_price: 70, discount: 0,
    };
    const fixed = productLine({ product_id: product, price_type: 'original', price_origin: 'list' });
    order([rule], [fixed]).refreshOrderPricing({ partnerChanged: true });
    assert.deepEqual([fixed.original_price_unit, fixed.price_unit], [100, 70]);

    const typed = productLine({ price_unit: 120, price_extra: 15.5 });
    order([], [typed]).refreshOrderPricing();
    assert.deepEqual([typed.original_price_unit, typed.price_unit], [115.5, 120]);
});

test('el entintado lleva en su base la lista de la base y de sus colorantes; los colorantes, 0', () => {
    const line = productLine({ product_id: base, qty: 2, price_unit: 500, price_origin: 'tint', tint_color_id: { id: 4 } });
    line.combo_line_ids = colorants.map((product_id, index) => ({
        product_id, is_tint_colorant: true, unit_points: [20, 60][index], combo_parent_id: line,
    }));
    const fixedBase = {
        id: 2, partner_id: partner, applied_on: '0_product', rule_type: 'fixed_price', product_id: base,
        fixed_price: 200, discount: 0,
    };
    order([fixedBase], [line, ...line.combo_line_ids]).refreshOrderPricing({ repriceTints: true });
    // 300 + 20 puntos × 2 + 60 puntos × 1 (48 por onza de 48 puntos).
    assert.equal(line.original_price_unit, 400);
    assert.deepEqual(line.combo_line_ids.map((child) => child.original_price_unit), [0, 0]);
});

test('en un combo cada producto lleva su precio individual y el paquete 0', () => {
    const tmpl = { id: 70, getPrice: () => 100 };
    const packageLine = productLine({ product_id: { id: 7, type: 'combo', lst_price: 100, product_tmpl_id: tmpl } });
    const items = [60, 60].map((lst_price, index) => productLine({
        product_id: { id: 80 + index, lst_price, product_tmpl_id: { id: 90 + index } },
        combo_item_id: { combo_id: { id: index, base_price: 60, qty_free: 1 }, extra_price: 0 },
        attribute_value_ids: index ? [{ price_extra: 5 }] : [], combo_parent_id: packageLine,
    }));
    packageLine.combo_line_ids = items;
    order([], [packageLine, ...items]).refreshOrderPricing();
    assert.equal(packageLine.original_price_unit, 0);
    assert.deepEqual(items.map((item) => [item.original_price_unit, item.price_unit]), [[60, 50], [65, 55]]);
});

test('un precio conservado conserva su original y uno de lista toma la lista vigente', () => {
    const kept = productLine({ original_price_unit: 90 });
    const current = productLine({
        product_id: { id: 3, lst_price: 100, product_tmpl_id: { id: 30, getPrice: () => 85 } },
        original_price_unit: 90, price_type: 'original', price_origin: 'list',
    });
    order([], [kept, current]).refreshOrderPricing();
    assert.equal(kept.original_price_unit, 90);
    // La tarifa baja el precio, no el original.
    assert.deepEqual([current.original_price_unit, current.price_unit], [100, 85]);
});

test('la recompensa nativa queda sin capturar y un pedido cobrado no cambia', () => {
    const reward = productLine({ is_reward_line: true, price_unit: -50 });
    order([], [reward]).refreshOrderPricing();
    assert.equal(reward.original_price_unit, undefined);

    const paid = productLine({ original_price_unit: 90 });
    const finalized = order([], [paid]);
    finalized.finalized = true;
    finalized.refreshOrderPricing();
    assert.equal(paid.original_price_unit, 90);
});

test('el original se redondea igual que el precio que cobra la caja', () => {
    const product = { id: 3, lst_price: 0.125, product_tmpl_id: { id: 30, getPrice: () => 0.125 } };
    const line = productLine({ product_id: product, price_type: 'original', price_origin: 'list' });
    order([], [line]).refreshOrderPricing();
    assert.deepEqual([line.original_price_unit, line.price_unit], [0.13, 0.13]);

    // Producto de un combo.
    const packageLine = productLine({
        product_id: { id: 7, type: 'combo', lst_price: 0.125, product_tmpl_id: { id: 70, getPrice: () => 0.125 } },
    });
    const item = productLine({
        product_id: product, combo_parent_id: packageLine, attribute_value_ids: [],
        combo_item_id: { combo_id: { id: 1, base_price: 0.125, qty_free: 1 }, extra_price: 0 },
    });
    packageLine.combo_line_ids = [item];
    order([], [packageLine, item]).refreshOrderPricing();
    assert.deepEqual([item.original_price_unit, item.price_unit], [0.13, 0.13]);
});
