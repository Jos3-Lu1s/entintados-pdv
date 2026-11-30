import test from 'node:test';
import assert from 'node:assert/strict';
import fs from 'node:fs';
import vm from 'node:vm';

const source = fs.readFileSync(new URL('../static/src/fields/sale_tint/sale_tint_label.js', import.meta.url), 'utf8')
    .replace(/^import .*;\r?\n/gm, '');

function fixture(data) {
    class Field {
        get productName() { return '[211241] Bases revision tecnica'; }
        get label() { return 'Descripción habitual'; }
        get m2oProps() { return { value: this.base, canOpen: true }; }
    }
    vm.runInNewContext(source, { SaleOrderLineProductField: Field,
        formatMonetary: (value, { currencyId }) => `${currencyId} ${value}`,
        patch(target, extension) {
            Object.setPrototypeOf(extension, Object.create(Object.getPrototypeOf(target), Object.getOwnPropertyDescriptors(target)));
            Object.defineProperties(target, Object.getOwnPropertyDescriptors(extension));
        } });
    const field = new Field();
    field.base = { id: 11, display_name: '[211241] Bases revision tecnica' };
    field.props = { record: { data } };
    return field;
}

test('keeps native base code/name and shows only color as description', () => {
    const field = fixture({ tint_display_name: '[211241] Bases revision tecnica',
        tint_color_description: '+ [OMD-0001] Azul Amuro Ray', name: 'Old verbose description with formula' });
    assert.equal(field.productName, '[211241] Bases revision tecnica');
    assert.equal(field.label, '+ [OMD-0001] Azul Amuro Ray');
    assert.equal(field.m2oProps.value, field.base);
    assert.equal(field.m2oProps.readonly, true);
});

test('regular products retain the native label and behavior', () => {
    const field = fixture({ tint_display_name: false });
    assert.equal(field.label, 'Descripción habitual');
    assert.equal(field.m2oProps.value, field.base);
    assert.equal(field.m2oProps.readonly, undefined);
    assert.equal(field.tintPriceRange, null);
});

test('only configured tint limits appear and use the quote currency', () => {
    const field = fixture({
        tint_display_name: 'Entintado', presentation_price_min: 200, presentation_price_max: 0,
    });
    field.props.record.model = { root: { data: { currency_id: { id: 33 } } } };
    assert.equal(field.tintPriceRange.minimum, '33 200');
    assert.equal(field.tintPriceRange.maximum, '');
    field.props.record.data.presentation_price_max = 300;
    assert.equal(field.tintPriceRange.maximum, '33 300');
});
