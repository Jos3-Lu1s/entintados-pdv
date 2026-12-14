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
const { PosOrder, agreementForLine } = pool;

const scheme = { id: 31, name: 'Arquitectónico' };
const productLine = { id: 21, name: 'Vinílica', scheme };
const gallon = { id: 2, name: 'Galón' };
const base = {
    id: 5, lst_price: 200,
    product_tmpl_id: { id: 50, lines_product_id: productLine, scheme_id: scheme, tint_size_id: gallon },
};
const color = { id: 60, gallery_id: { id: 30 } };
const partner = { id: 1, discount: 0.05 };
const colorants = [{ id: 8, lst_price: 2 }, { id: 9, lst_price: 1.5 }];

const schemeRule = {
    id: 4, partner_id: partner, applied_on: '2_scheme', rule_type: 'discount', scheme_id: scheme,
    discount: 15, fixed_price: 0,
};
const tintRule = (values) => ({
    id: 9, partner_id: partner, applied_on: '0_product', product_id: base, tint_color_id: color,
    discount: 0, fixed_price: 0, ...values,
});

function tintedBase(extra = {}) {
    const line = {
        product_id: base, qty: 1, price_unit: 280, discount: 0, tint_color_id: color,
        price_type: 'manual', price_origin: 'tint', pricing_rule_type: 'none', promo_reward_id: false,
        combo_line_ids: [],
        getQuantity() { return this.qty; },
        ...extra,
    };
    line.combo_line_ids = colorants.map((colorant, index) => ({
        is_tint_colorant: true, product_id: colorant, unit_points: [25, 20][index], combo_parent_id: line,
    }));
    return line;
}

function order(rules, lines, { orderPartner = partner } = {}) {
    const record = Object.create(PosOrder.prototype);
    Object.assign(record, {
        lines,
        finalized: false,
        pricelist_id: false,
        currency: null,
        models: {
            'res.partner.discount.rule': { getAll: () => rules },
            'lines.product.presentation': {
                getAll: () => [{ line_id: productLine, presentation_id: gallon, price_min: 150, price_max: 260 }],
            },
            'tint.color': { get: (id) => (id === color.id ? color : undefined) },
        },
        getPartner: () => orderPartner,
        _writeLinePrice(line, price) { line.price_unit = price; },
    });
    return record;
}

// Lista del entintado: base 200 + colorantes 80 = 280; la base es 200/280 del entintado.

test('sin acuerdo con color, la base entintada toma el esquema de su base sobre la parte de la base', () => {
    const line = tintedBase();
    order([schemeRule], [line]).refreshOrderPricing();
    assert.deepEqual(
        [line.discount, line.pricing_rule_type, line.pricing_rule_origin, line.pricing_rule_id],
        [10.71, 'scheme', 'Base: Esquema Arquitectónico · 10.71%', schemeRule]);
});

test('sin acuerdos de la base, el descuento global del cliente va completo', () => {
    const line = tintedBase();
    order([], [line]).refreshOrderPricing();
    assert.deepEqual([line.discount, line.pricing_rule_type, line.pricing_rule_origin], [5, 'global', 'Cliente · 5%']);
});

test('el precio fijo de la base entra al precio del entintado y quita la promoción', () => {
    const line = tintedBase({ promo_reward_id: { id: 70 }, discount: 20, pricing_rule_type: 'promo' });
    const fixedBase = {
        id: 5, partner_id: partner, applied_on: '0_product', rule_type: 'fixed_price', product_id: base,
        fixed_price: 150, discount: 0,
    };
    order([fixedBase, schemeRule], [line]).refreshOrderPricing({ partnerChanged: true, repriceTints: true });
    // 150 + 80 = 230, dentro del rango 150-260.
    assert.equal(line.price_unit, 230);
    assert.deepEqual(
        [line.discount, line.pricing_rule_type, line.pricing_rule_origin, line.promo_reward_id, line.fixed_price_locked],
        [0, 'base_fixed_price', 'Precio fijo base', false, false]);
    assert.ok(line.price_origin_label.startsWith('Base $ 150.00 (precio fijo de acuerdo)'));
});

test('con acuerdo de entintado de descuento, la base lo toma con su badge', () => {
    const rule = tintRule({ rule_type: 'discount', discount: 10 });
    const line = tintedBase();
    order([schemeRule, rule], [line]).refreshOrderPricing();
    assert.deepEqual(
        [line.discount, line.pricing_rule_type, line.pricing_rule_origin, line.pricing_rule_id],
        [10, 'tint', 'Entintado · 10%', rule]);
});

test('el descuento del acuerdo cede ante la promoción de la línea', () => {
    const line = tintedBase({ promo_reward_id: { id: 70 }, discount: 20, pricing_rule_type: 'promo' });
    order([tintRule({ rule_type: 'discount', discount: 10 })], [line]).refreshOrderPricing();
    assert.deepEqual([line.discount, line.pricing_rule_type], [20, 'promo']);
});

test('al cambiar de cliente, el precio fijo del acuerdo fija el precio y quita la promoción', () => {
    const line = tintedBase({ promo_reward_id: { id: 70 }, discount: 20, pricing_rule_type: 'promo' });
    const fixed = tintRule({ rule_type: 'fixed_price', fixed_price: 500 });
    order([fixed], [line]).refreshOrderPricing({ partnerChanged: true, repriceTints: true });
    assert.equal(line.price_unit, 500);
    assert.deepEqual(
        [line.discount, line.pricing_rule_type, line.promo_reward_id, line.price_origin],
        [0, 'fixed_price', false, 'tint_fixed_price']);
});

test('el acuerdo de un producto vendido solo no cambia', () => {
    const plain = { product_id: base, qty: 1, price_type: 'original', pricing_rule_type: 'none', combo_line_ids: [] };
    assert.equal(agreementForLine(order([schemeRule], [plain]), plain).originType, 'scheme');
});

test('las promociones vuelven al acuerdo de entintado de la base entintada', () => {
    const rule = tintRule({ rule_type: 'discount', discount: 10 });
    const line = tintedBase();
    const result = agreementForLine(order([schemeRule, rule], [line]), line);
    assert.deepEqual([result.type, result.originType, result.discount], ['discount', 'tint', 10]);
    const base = agreementForLine(order([schemeRule], [line]), line);
    assert.deepEqual([base.originType, base.discount, base.scope], ['scheme', 10.71, 'base']);
});

test('«Liquidar» toma el acuerdo del cliente del pedido de caja', () => {
    const fixed = tintRule({ rule_type: 'fixed_price', fixed_price: 500 });
    const line = tintedBase();
    order([fixed], [line], { orderPartner: { id: 2, discount: 0 } }).refreshOrderPricing({ repriceTints: true });
    assert.equal(line.price_unit, 260);
    order([fixed], [line]).refreshOrderPricing({ repriceTints: true });
    assert.equal(line.price_unit, 500);
});
