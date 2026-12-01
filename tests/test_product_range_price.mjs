import test from 'node:test';
import assert from 'node:assert/strict';
import fs from 'node:fs';
import vm from 'node:vm';

const source = fs.readFileSync(new URL('../static/src/app/screens/product_screen/tint_products_widget.js', import.meta.url), 'utf8')
    .replace(/^import .*;\r?\n/gm, '');

function fixture(price) {
    class ProductScreen {
        async addProductToOrder(product) { this.nativeProduct = product; }
    }
    vm.runInNewContext(source, {
        ProductScreen, TintPanel: {}, TintTable: {}, TintCreateColorPopup: {},
        runTintFlow: async (_screen, values) => { screen.tintSelection = values; return true; },
        patch(target, extension) {
            Object.setPrototypeOf(extension, Object.create(Object.getPrototypeOf(target), Object.getOwnPropertyDescriptors(target)));
            Object.defineProperties(target, Object.getOwnPropertyDescriptors(extension));
        },
    });
    const screen = new ProductScreen();
    screen.tintUi = { tab: 'products', viewMode: 'list' };
    screen.env = { utils: { formatCurrency: String } };
    screen.order = { uiState: {} };
    screen.pos = {
        config: {}, requireCustomer: () => true, getOrder: () => screen.order,
    };
    screen.product = { getPrice: () => price, tint_role: 'base', product_variant_ids: [{}] };
    return screen;
}

test('regular product and untinted base use their price list and native product flow', async () => {
    for (const [role, price] of [[false, 300], ['base', 600]]) {
        const screen = fixture(price);
        screen.product.tint_role = role;
        assert.equal(screen.tintRowPriceFormatted(screen.product), String(price));
        await screen.addProductToOrder(screen.product);
        assert.equal(screen.nativeProduct, screen.product);
        assert.equal(screen.tintSelection, undefined);
    }
});

test('base with a selected color uses the tint flow for that base', async () => {
    const screen = fixture(300);
    screen.order.uiState.selectedTintColor = { id: 12 };
    await screen.addProductToOrder(screen.product);
    assert.equal(screen.nativeProduct, undefined);
    assert.equal(screen.tintSelection.baseProduct, screen.product.product_variant_ids[0]);
    assert.equal(screen.tintSelection.initialColorId, 12);
});
