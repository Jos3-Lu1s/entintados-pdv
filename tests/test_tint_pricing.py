# -*- coding: utf-8 -*-

from datetime import timedelta

from odoo import Command
from odoo.exceptions import ValidationError
from odoo.tests import Form
from odoo.tests.common import TransactionCase, tagged
from odoo.tools import format_amount


@tagged('post_install', '-at_install')
class TestTintPricing(TransactionCase):
    """Pruebas para el costeo de mínimos, máximos y carga de presentaciones de línea."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.templates = cls.env['product.template']
        cls.products = cls.env['product.product']
        cls.base_types = cls.env['tint.base.type']
        cls.sizes = cls.env['tint.size']
        cls.schemas = cls.env['tint.schema']
        cls.lines = cls.env['lines.product']
        cls.presentations = cls.env['lines.product.presentation']
        cls.galleries = cls.env['tint.gallery']
        cls.colors = cls.env['tint.color']
        cls.formulas = cls.env['tint.color.formula']
        cls.formula_lines = cls.env['tint.color.formula.line']
        cls.point = cls.env.ref('entintados_pdv.uom_tint_point')

        cls.white = cls.base_types.search([('code', '=', 'W')], limit=1)
        cls.gallon = cls.sizes.search([('code', '=', 'G')], limit=1)
        cls.bucket = cls.sizes.search([('code', '=', 'Q')], limit=1)

        # Galería y color de prueba
        cls.gallery = cls.galleries.create({
            'name': 'Galería de Prueba',
            'code': 'TST',
        })
        cls.color = cls.colors.create({
            'name': 'Azul de Prueba',
            'code': 'AZ-99',
            'gallery_id': cls.gallery.id,
        })

        # Esquema y línea de producto
        cls.schema = cls.schemas.create({
            'name': 'Esquema Premium',
        })
        cls.line = cls.lines.create({
            'name': 'Línea Vinílica',
            'scheme': cls.schema.id,
        })

        # Presentación con rango: Mínimo $400, Máximo $600
        cls.presentation_gallon = cls.presentations.create({
            'line_id': cls.line.id,
            'presentation_id': cls.gallon.id,
            'price_min': 400.0,
            'price_max': 600.0,
        })

        # Colorante con costo y precio
        cls.colorant_tmpl = cls.templates.create({
            'name': 'Colorante Negro TST',
            'tint_role': 'colorant',
            'uom_id': cls.point.id,
            'list_price': 2.0,
            'standard_price': 1.0,
            'is_storable': True,
        })
        cls.colorant = cls.colorant_tmpl.product_variant_id

    def _create_base_product(self, base_type, size, list_price=300.0, line=None):
        tmpl = self.templates.create({
            'name': f'Base {base_type.code} {size.code}',
            'tint_role': 'base',
            'tint_base_type_id': base_type.id,
            'tint_size_id': size.id,
            'lines_product_id': line.id if line else False,
            'list_price': list_price,
            'is_storable': True,
        })
        return tmpl.product_variant_id

    def _create_formula(self, base_type, size, points=10, color=None):
        formula = self.formulas.create({
            'color_id': (color or self.color).id,
            'base_type_id': base_type.id,
            'size_id': size.id,
        })
        self.formula_lines.create({
            'formula_id': formula.id,
            'colorant_id': self.colorant.id,
            'points': points,
            'sequence': 10,
        })
        return formula

    # --- Validaciones del modelo de presentación ------------------------

    def test_price_min_greater_or_equal_to_max_fails(self):
        """El precio mínimo no puede ser mayor o igual que el máximo."""
        with self.assertRaises(ValidationError):
            self.presentations.create({
                'line_id': self.line.id,
                'presentation_id': self.bucket.id,
                'price_min': 500.0,
                'price_max': 500.0,
            })

    def test_unique_line_presentation_constraint(self):
        """No se puede duplicar la misma presentación en una línea."""
        with self.assertRaises(Exception):
            self.presentations.create({
                'line_id': self.line.id,
                'presentation_id': self.gallon.id,
                'price_min': 300.0,
                'price_max': 500.0,
            })

    # --- Carga de campos al POS -----------------------------------------

    def test_pos_data_fields_registered(self):
        """Verifica que los modelos expongan sus campos requeridos para POS."""
        pres_fields = self.presentations._load_pos_data_fields(False)
        self.assertIn('line_id', pres_fields)
        self.assertIn('presentation_id', pres_fields)
        self.assertIn('price_min', pres_fields)
        self.assertIn('price_max', pres_fields)

        tmpl_fields = self.templates._load_pos_data_fields(False)
        self.assertIn('lines_product_id', tmpl_fields)
        self.assertIn('scheme_id', tmpl_fields)

    # --- Lógica de Costeo y Rango en Fórmulas ---------------------------

    def test_formula_cost_min_and_cost_max(self):
        """Verifica el cálculo de costo (standard_price) y precio (list_price) en la fórmula."""
        formula = self._create_formula(self.white, self.gallon, points=20)
        # 20 pts * standard_price ($1.0) = $20.0
        self.assertEqual(formula.cost_min, 20.0)
        # 20 pts * list_price ($2.0) = $40.0
        self.assertEqual(formula.cost_max, 40.0)

    def test_presentation_price_osel_computed(self):
        """Verifica que price_osel se sincronice con price_min."""
        pres = self.presentations.create({
            'line_id': self.line.id,
            'presentation_id': self.bucket.id,
            'price_min': 1500.0,
            'price_max': 2000.0,
        })
        self.assertEqual(pres.price_osel, 1500.0)

    def test_base_product_linked_to_line_and_scheme(self):
        """Verifica que el producto base conserve su línea y esquema relacionado."""
        base = self._create_base_product(self.white, self.gallon, line=self.line)
        self.assertEqual(base.lines_product_id, self.line)
        self.assertEqual(base.scheme_id, self.schema)

    # --- Validación de Modelos en Sesión POS y Lógica de Rango ---------

    def test_pos_session_loads_pricing_models(self):
        """Verifica que la sesión del POS incluya los modelos de esquema, líneas y presentaciones."""
        pos_config = self.env['pos.config'].create({'name': 'Test POS'})
        models_to_load = self.env['pos.session']._load_pos_data_models(pos_config)
        self.assertIn('tint.schema', models_to_load)
        self.assertIn('lines.product', models_to_load)
        self.assertIn('lines.product.presentation', models_to_load)

    def test_price_clamping_scenarios(self):
        """Valida matemáticamente las 3 condiciones de acotamiento de precio según el rango configurado."""
        # Rango configurado: Min $400.0, Max $600.0
        base = self._create_base_product(self.white, self.gallon, list_price=300.0, line=self.line)
        pres = self.presentation_gallon

        # Escenario 1: Tinte ligero (Teórico $300 + $40 = $340 < $400) -> Acota a $400.0
        color_low = self.colors.create({'gallery_id': self.gallery.id, 'name': 'Color Low', 'code': 'C-LOW'})
        formula_low = self._create_formula(self.white, self.gallon, points=20, color=color_low)
        colorant_price_low = sum(line.colorant_id.list_price * line.points for line in formula_low.line_ids)
        theoretical_low = base.list_price + colorant_price_low
        self.assertEqual(theoretical_low, 340.0)

        clamped_low = pres.price_min if theoretical_low < pres.price_min else (
            pres.price_max if theoretical_low > pres.price_max else theoretical_low
        )
        self.assertEqual(clamped_low, 400.0)

        # Escenario 2: Tinte medio (Teórico $300 + $150 = $450 en [$400, $600]) -> Queda en $450.0
        color_mid = self.colors.create({'gallery_id': self.gallery.id, 'name': 'Color Mid', 'code': 'C-MID'})
        formula_mid = self._create_formula(self.white, self.gallon, points=75, color=color_mid)
        colorant_price_mid = sum(line.colorant_id.list_price * line.points for line in formula_mid.line_ids)
        theoretical_mid = base.list_price + colorant_price_mid
        self.assertEqual(theoretical_mid, 450.0)

        clamped_mid = pres.price_min if theoretical_mid < pres.price_min else (
            pres.price_max if theoretical_mid > pres.price_max else theoretical_mid
        )
        self.assertEqual(clamped_mid, 450.0)

        # Escenario 3: Tinte saturado (Teórico $300 + $400 = $700 > $600) -> Acota a $600.0
        color_high = self.colors.create({'gallery_id': self.gallery.id, 'name': 'Color High', 'code': 'C-HIGH'})
        formula_high = self._create_formula(self.white, self.gallon, points=200, color=color_high)
        colorant_price_high = sum(line.colorant_id.list_price * line.points for line in formula_high.line_ids)
        theoretical_high = base.list_price + colorant_price_high
        self.assertEqual(theoretical_high, 700.0)

        clamped_high = pres.price_min if theoretical_high < pres.price_min else (
            pres.price_max if theoretical_high > pres.price_max else theoretical_high
        )
        self.assertEqual(clamped_high, 600.0)



def _without_spaces(text):
    """Leyenda sin espacios ni espacios duros: Python y la caja separan distinto el símbolo
    de la moneda del monto."""
    return ''.join(text.split())


@tagged('post_install', '-at_install')
class TestTintPricelistPrice(TransactionCase):
    """Precio del entintado en Ventas con las reglas «Entintado» de la tarifa del pedido.

    Precio de lista del entintado: base 200 + 50 puntos de colorante a 2 = 300.
    """

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.point = cls.env.ref('entintados_pdv.uom_tint_point')
        cls.deep = cls.env.ref('entintados_pdv.tint_base_type_d')
        cls.white = cls.env.ref('entintados_pdv.tint_base_type_w')
        cls.gallon = cls.env.ref('entintados_pdv.tint_size_gallon')
        cls.liter = cls.env.ref('entintados_pdv.tint_size_liter')
        cls.scheme = cls.env['tint.schema'].create({'name': 'Esquema tarifa entintado'})
        cls.line = cls.env['lines.product'].create({'name': 'Vinílica tarifa', 'scheme': cls.scheme.id})
        cls.range = cls.env['lines.product.presentation'].create({
            'line_id': cls.line.id, 'presentation_id': cls.gallon.id,
        })
        cls.gallery = cls.env['tint.gallery'].create({'name': 'Galería tarifa', 'code': 'GTF'})
        cls.base = cls.env['product.product'].create({
            'name': 'Base Deep Galón tarifa', 'default_code': 'TINT-PL-BASE',
            'tint_role': 'base', 'tint_base_type_id': cls.deep.id, 'tint_size_id': cls.gallon.id,
            'lines_product_id': cls.line.id, 'list_price': 200, 'taxes_id': [Command.clear()],
            'is_storable': True,
        })
        cls.colorant = cls.env['product.product'].create({
            'name': 'Colorante tarifa', 'default_code': 'TINT-PL-COL',
            'tint_role': 'colorant', 'uom_id': cls.point.id, 'list_price': 2,
            'taxes_id': [Command.clear()], 'is_storable': True,
        })
        cls.color = cls.env['tint.color'].create({
            'name': 'Azul tarifa', 'code': 'AZ-PL', 'gallery_id': cls.gallery.id,
        })
        cls.other_color = cls.env['tint.color'].create({
            'name': 'Rojo tarifa', 'code': 'RJ-PL', 'gallery_id': cls.gallery.id,
        })
        cls.formula = cls.env['tint.color.formula'].create({
            'color_id': cls.color.id, 'base_type_id': cls.deep.id, 'size_id': cls.gallon.id,
            'line_ids': [Command.create({'colorant_id': cls.colorant.id, 'points': 50})],
        })
        cls.partner = cls.env['res.partner'].create({
            'name': 'Cliente tarifa entintado', 'is_customer': True, 'phone': '5512340000',
        })
        cls.pricelist = cls.env['product.pricelist'].create({'name': 'Sucursal tarifa entintado'})

    def _order(self, pricelist=None):
        return self.env['sale.order'].create({
            'partner_id': self.partner.id, 'pricelist_id': (pricelist or self.pricelist).id,
        })

    def _rule(self, pricelist=None, **values):
        values.setdefault('compute_price', 'percentage')
        return self.env['product.pricelist.item'].create({
            'pricelist_id': (pricelist or self.pricelist).id,
            'display_applied_on': '4_entintado',
            'tint_base_product_id': self.base.id,
            'tint_color_id': self.color.id,
            **values,
        })

    def _details(self, containers=1, order=None):
        return (order or self._order())._tint_price_details(self.formula, self.base, containers)

    def _price(self, containers=1, order=None):
        return self._details(containers, order)['price']

    # --- Sin regla --------------------------------------------------------

    def test_without_rule_keeps_list_price(self):
        details = self._details()

        self.assertEqual(details['price'], 300)
        self.assertEqual(details['status'], 'normal')
        self.assertFalse(details['pricelist_rule_id'])
        self.assertFalse(details['pricelist_label'])

    def test_product_rules_do_not_apply(self):
        self.env['product.pricelist.item'].create({
            'pricelist_id': self.pricelist.id, 'compute_price': 'percentage', 'percent_price': 50,
        })

        self.assertEqual(self._price(), 300)
        self.assertEqual(self.pricelist._get_product_price(self.base, 1.0), 100)

    # --- Tipos de regla ---------------------------------------------------

    def test_percentage_rule_on_total(self):
        rule = self._rule(percent_price=10)
        details = self._details()

        self.assertEqual(details['price'], 270)
        self.assertEqual(details['list_price'], 300)
        self.assertEqual(details['pricelist_rule_id'], rule.id)
        self.assertEqual(details['pricelist_label'], 'Precio del entintado con tarifa «%s» — regla «%s»' % (
            self.pricelist.name, rule.name))

    def test_fixed_rule(self):
        self._rule(compute_price='fixed', fixed_price=280)

        self.assertEqual(self._price(), 280)

    def test_formula_rule(self):
        self._rule(compute_price='formula', base='list_price', price_discount=10,
                   price_round=5, price_surcharge=3)

        self.assertEqual(self._price(), 273)

    def test_other_pricelist_rule(self):
        other = self.env['product.pricelist'].create({'name': 'Tarifa base entintado'})
        self._rule(compute_price='formula', base='pricelist', base_pricelist_id=other.id, price_discount=10)

        self.assertEqual(self._price(), 270)

        self._rule(pricelist=other, percent_price=10)
        self.assertEqual(self._price(), 243)

    # --- Prioridad, cantidad y vigencia -----------------------------------

    def test_newest_rule_wins_on_tie(self):
        self._rule(percent_price=10)
        self._rule(percent_price=20)

        self.assertEqual(self._price(), 240)

    def test_min_quantity_counts_containers(self):
        self._rule(percent_price=20, min_quantity=5)
        self._rule(percent_price=10, min_quantity=1)

        self.assertEqual(self._price(containers=2), 270)
        self.assertEqual(self._price(containers=5), 240)

    def test_rule_out_of_dates_ignored(self):
        order = self._order()
        self._rule(percent_price=10, date_end=order.date_order - timedelta(days=1))
        self._rule(percent_price=20, date_start=order.date_order + timedelta(days=1))

        self.assertEqual(self._price(order=order), 300)

    def test_rule_only_for_its_base_and_color(self):
        other_base = self.env['product.product'].create({
            'name': 'Base Deep Galón tarifa 2', 'default_code': 'TINT-PL-BASE2',
            'tint_role': 'base', 'tint_base_type_id': self.deep.id, 'tint_size_id': self.gallon.id,
            'lines_product_id': self.line.id, 'list_price': 200, 'is_storable': True,
        })
        self.env['tint.color.formula'].create({
            'color_id': self.other_color.id, 'base_type_id': self.deep.id, 'size_id': self.gallon.id,
        })
        self._rule(percent_price=50, tint_base_product_id=other_base.id)
        self._rule(percent_price=40, tint_color_id=self.other_color.id)
        self.assertEqual(self._price(), 300)

        self._rule(percent_price=10)
        self.assertEqual(self._price(), 270)
        self.assertEqual(self.pricelist._get_product_price(self.base, 1.0), 200)

    def test_general_rule_applies_to_every_tint(self):
        self._rule(percent_price=5, tint_base_product_id=False, tint_color_id=False)

        self.assertEqual(self._price(), 285)
        self.assertEqual(self.pricelist._get_product_price(self.base, 1.0), 200)

    def test_most_specific_rule_wins(self):
        self._rule(percent_price=10)
        self._rule(percent_price=40, tint_base_product_id=False)
        self._rule(percent_price=20, tint_color_id=False)
        self._rule(percent_price=5, tint_base_product_id=False, tint_color_id=False)

        self.assertEqual(self._price(), 270)

    def test_base_only_beats_color_only(self):
        self._rule(percent_price=20, tint_color_id=False)
        self._rule(percent_price=40, tint_base_product_id=False)

        self.assertEqual(self._price(), 240)

    # --- Rango de la presentación -----------------------------------------

    def test_range_applies_after_rule(self):
        self.range.write({'price_min': 150, 'price_max': 260})
        rule = self._rule(percent_price=10)

        details = self._details()
        self.assertEqual((details['price'], details['status']), (260, 'max'))
        self.assertEqual(details['pricelist_price'], 270)

        rule.percent_price = 60
        details = self._details()
        self.assertEqual((details['price'], details['status']), (150, 'min'))

    def test_fixed_rule_ignores_range(self):
        self.range.write({'price_min': 150, 'price_max': 260})
        self._rule(compute_price='fixed', fixed_price=280)

        details = self._details()
        self.assertEqual((details['price'], details['status']), (280, 'pricelist_fixed'))

    # --- Acuerdo de entintado (base y color) del cliente ----------------------------------

    def _tint_agreement(self, partner=None, **values):
        values.setdefault('rule_type', 'discount')
        return self.env['res.partner.discount.rule'].create({
            'partner_id': (partner or self.partner).id, 'applied_on': '0_product',
            'product_id': self.base.id, 'tint_color_id': self.color.id,
            **values,
        })

    def _tint(self, order=None):
        return (order or self._order())._apply_tint(self.formula, self.base, 1)

    def test_fixed_agreement_beats_pricelist_and_range(self):
        self.range.write({'price_min': 150, 'price_max': 260})
        self._rule(percent_price=10)
        self._tint_agreement(rule_type='fixed_price', fixed_price=500)

        details = self._details()
        self.assertEqual((details['price'], details['status']), (500, 'fixed'))
        self.assertFalse(details['pricelist_rule_id'])
        line = self._tint()
        self.assertEqual((line.price_unit, line.discount), (500, 0))
        self.assertEqual((line.price_origin, line.pricing_rule_type), ('tint_fixed_price', 'fixed_price'))
        self.assertEqual(line.price_origin_label, 'Precio fijo de acuerdo del entintado: %s'
                         % format_amount(self.env, 500, line.currency_id))

    def test_discount_agreement_cascades_after_pricelist(self):
        self._rule(percent_price=10)
        agreement = self._tint_agreement(discount=10)

        line = self._tint()

        self.assertEqual((line.price_unit, line.discount), (270, 10))
        self.assertEqual((line.pricing_rule_type, line.pricing_rule_origin, line.pricing_rule_id),
                         ('tint', 'Entintado · 10%', agreement))
        self.assertEqual(line.price_origin, 'tint_pricelist')
        self.assertEqual(line.price_subtotal, 243)

    def test_discount_agreement_not_limited_by_range(self):
        self.range.write({'price_min': 280, 'price_max': 400})
        self._rule(percent_price=10)
        self._tint_agreement(discount=10)

        line = self._tint()
        self.assertEqual((line.price_unit, line.discount), (280, 10))
        line.order_id.action_apply_tint_price_ranges()
        self.assertEqual((line.price_unit, line.discount), (280, 10))

    def _base_fixed_price(self, price=150):
        return self.env['res.partner.discount.rule'].create({
            'partner_id': self.partner.id, 'applied_on': '0_product', 'rule_type': 'fixed_price',
            'product_id': self.base.id, 'fixed_price': price,
        })

    def test_base_fixed_price_enters_tint_list_price(self):
        """Lista del entintado: precio fijo de la base 150 + colorantes 100 = 250."""
        self.partner.discount = 0.05
        self.env['res.partner.discount.rule'].create({
            'partner_id': self.partner.id, 'applied_on': '2_scheme', 'rule_type': 'discount',
            'scheme_id': self.scheme.id, 'discount': 8,
        })
        rule = self._base_fixed_price()

        details = self._details()
        self.assertEqual((details['price'], details['status'], details['base_fixed_price']), (250, 'normal', 150))
        line = self._tint()
        self.assertEqual((line.price_unit, line.discount), (250, 0))
        self.assertEqual((line.pricing_rule_type, line.pricing_rule_origin, line.pricing_rule_id),
                         ('base_fixed_price', 'Precio fijo base', rule))
        self.assertEqual(line.price_origin, 'tint')
        money = lambda amount: format_amount(self.env, amount, line.currency_id)
        self.assertEqual(line.price_origin_label, 'Base %s (precio fijo de acuerdo) + colorantes %s = %s'
                         % (money(150), money(100), money(250)))
        self.assertEqual(line.tint_snapshot['base_list_price'], 200)
        self.assertEqual(line.tint_snapshot['base_fixed_price'], 150)

    def test_base_fixed_price_follows_pricelist_and_range(self):
        self._base_fixed_price()
        self._rule(percent_price=10)
        self.assertEqual(self._price(), 225)

        self.range.write({'price_min': 280, 'price_max': 400})
        order = self._order()
        line = self._tint(order)
        self.assertEqual(line.price_unit, 280)
        order.action_apply_tint_price_ranges()
        self.assertEqual(line.price_unit, 280)

    def test_pricelist_fixed_rule_beats_base_fixed_price(self):
        self._base_fixed_price()
        self._rule(compute_price='fixed', fixed_price=250)

        details = self._details()
        self.assertEqual((details['price'], details['status']), (250, 'pricelist_fixed'))

    def test_base_fixed_price_in_pricelist_currency(self):
        company = self.env.company
        currency = self.env['res.currency'].with_context(active_test=False).search(
            [('id', '!=', company.currency_id.id)], limit=1)
        currency.active = True
        currency.rate_ids.unlink()
        self.env['res.currency.rate'].create({
            'currency_id': currency.id, 'company_id': company.id,
            'name': '2000-01-01', 'rate': 0.5,
        })
        foreign = self.env['product.pricelist'].create({
            'name': 'Tarifa en otra moneda base fija', 'currency_id': currency.id,
        })
        self._base_fixed_price()

        self.assertEqual(self._price(order=self._order(foreign)), 125)

    def test_base_fixed_price_blocks_promotions(self):
        self._base_fixed_price()

        line = self._tint()

        self.assertEqual(line._get_line_promotion_block_reason(), 'Precio fijo de acuerdo')
        self.assertFalse(line._admits_line_promotion())

    def test_base_fixed_price_follows_partner_change(self):
        self._base_fixed_price()
        other = self.env['res.partner'].create({
            'name': 'Cliente sin precio fijo base', 'is_customer': True, 'phone': '5512340002',
        })
        order = self._order()
        line = self._tint(order)
        self.assertEqual((line.price_unit, line.pricing_rule_type), (250, 'base_fixed_price'))

        order.write({'partner_id': other.id, 'pricelist_id': self.pricelist.id})

        self.assertEqual((line.price_unit, line.pricing_rule_type), (300, 'none'))
        self.assertFalse(line.tint_snapshot['base_fixed_price'])

    def test_other_color_has_no_agreement(self):
        self.env['tint.color.formula'].create({
            'color_id': self.other_color.id, 'base_type_id': self.deep.id, 'size_id': self.gallon.id,
        })
        self._tint_agreement(discount=10, tint_color_id=self.other_color.id)

        line = self._tint()
        self.assertEqual((line.price_unit, line.discount, line.pricing_rule_type), (300, 0, 'none'))

    def _stock_tint_components(self, order):
        location = order.warehouse_id.lot_stock_id
        for product in (self.base, self.colorant):
            self.env['stock.quant']._update_available_quantity(product, location, 1000)

    def test_range_adjustment_keeps_fixed_agreement(self):
        self.range.write({'price_min': 150, 'price_max': 260})
        self._tint_agreement(rule_type='fixed_price', fixed_price=500)
        order = self._order()
        line = self._tint(order)

        self.assertFalse(order.has_tints_outside_range)
        order.action_apply_tint_price_ranges()
        self.assertEqual(line.price_unit, 500)
        self._stock_tint_components(order)
        order.action_confirm()
        self.assertEqual(line.price_unit, 500)

    def test_partner_change_reprices_price_and_discount(self):
        self.env.user.group_ids |= self.env.ref('product.group_product_pricelist')
        self._rule(percent_price=10)
        other = self.env['res.partner'].create({
            'name': 'Cliente acuerdo entintado', 'is_customer': True, 'phone': '5512340001',
        })
        self._tint_agreement(partner=other, discount=10)
        order = self._order()
        line = self._tint(order)
        self.assertEqual((line.price_unit, line.discount), (270, 0))

        order.write({'partner_id': other.id, 'pricelist_id': self.pricelist.id})
        self.assertEqual((line.price_unit, line.discount, line.pricing_rule_type), (270, 10, 'tint'))

        with Form(order) as order_form:
            order_form.partner_id = self.partner
            order_form.pricelist_id = self.pricelist
        self.assertEqual((line.price_unit, line.discount, line.pricing_rule_type), (270, 0, 'none'))

    def test_new_agreement_taken_by_update_prices_not_by_confirmed_order(self):
        order = self._order()
        line = self._tint(order)
        confirmed = self._order()
        confirmed_line = self._tint(confirmed)
        self._stock_tint_components(confirmed)
        confirmed.action_confirm()
        self._tint_agreement(discount=10)

        (order | confirmed)._recompute_prices()

        self.assertEqual((line.discount, line.pricing_rule_type), (10, 'tint'))
        self.assertEqual((confirmed_line.discount, confirmed_line.pricing_rule_type), (0, 'none'))

    # --- Moneda -----------------------------------------------------------

    def test_pricelist_currency_converts_list_price_and_range(self):
        company = self.env.company
        currency = self.env['res.currency'].with_context(active_test=False).search(
            [('id', '!=', company.currency_id.id)], limit=1)
        currency.active = True
        currency.rate_ids.unlink()
        self.env['res.currency.rate'].create({
            'currency_id': currency.id, 'company_id': company.id,
            'name': '2000-01-01', 'rate': 0.5,
        })
        foreign = self.env['product.pricelist'].create({
            'name': 'Tarifa en otra moneda', 'currency_id': currency.id,
        })
        order = self._order(foreign)
        self.assertEqual(order.currency_id, currency)
        self.assertEqual(self._price(order=order), 150)

        self._rule(pricelist=foreign, percent_price=10)
        self.assertEqual(self._price(order=order), 135)

        self.range.write({'price_max': 260})
        self.assertEqual(self._price(order=order), 130)

        # El snapshot guarda los precios de lista crudos en moneda de la compañía.
        snapshot = order._apply_tint(self.formula, self.base, 1).tint_snapshot
        self.assertEqual(snapshot['list_price'], 150)
        self.assertEqual(snapshot['base_list_price'], 200)
        self.assertEqual(snapshot['colorants_list_price'], 100)

    # --- Paridad con la caja ----------------------------------------------

    def test_same_price_as_pos(self):
        """Mismos datos que `static/tests/unit/tint_order.test.js`: base 200, colorantes
        25 puntos a 2 y 20 puntos a 1.5 (lista 280), regla -10 % de la base y el color,
        rango 150-260. Ventas y caja cobran 252."""
        second = self.env['product.product'].create({
            'name': 'Colorante tarifa 2', 'default_code': 'TINT-PL-COL2',
            'tint_role': 'colorant', 'uom_id': self.point.id, 'list_price': 1.5,
            'taxes_id': [Command.clear()], 'is_storable': True,
        })
        self.formula.line_ids = [Command.clear(),
                                 Command.create({'colorant_id': self.colorant.id, 'points': 25, 'sequence': 1}),
                                 Command.create({'colorant_id': second.id, 'points': 20, 'sequence': 2})]
        self.range.write({'price_min': 150, 'price_max': 260})
        self._rule(percent_price=10)

        details = self._details()
        self.assertEqual(details['list_price'], 280)
        self.assertEqual((details['price'], details['status']), (252, 'normal'))

    def test_ounce_colorant_same_price_as_pos(self):
        """Mismos datos que «paridad con Ventas: el colorante en onzas se cobra por punto» en
        `static/tests/unit/tint_order.test.js`: base 200, 24 puntos de un colorante a 96 la onza
        (2 por punto), rango 150-260. Ventas y caja cobran 248."""
        self.colorant.write({'uom_id': self.env.ref('entintados_pdv.uom_tint_ounce').id, 'list_price': 96})
        self.formula.line_ids.points = 24
        self.range.write({'price_min': 150, 'price_max': 260})

        details = self._details()

        self.assertEqual(details['colorants_price'], 48)
        self.assertEqual(details['list_price'], 248)
        self.assertEqual((details['price'], details['status']), (248, 'normal'))

    def test_uom_factor_loaded_in_pos(self):
        """La caja convierte el precio del colorante con el factor de su unidad."""
        self.assertIn('factor', self.env['uom.uom']._load_pos_data_fields(self.env['pos.config']))

    def test_same_agreement_as_pos(self):
        """Mismos datos que «paridad con Ventas: acuerdo de entintado» en
        `static/tests/unit/tint_order.test.js`: base 200, colorantes 50 puntos a 2 (lista 300),
        regla «Entintado» -10 % (270), rango 150-260 y acuerdo de entintado del 5 %. Ventas y
        caja cobran 260 con 5 % de descuento."""
        self.range.write({'price_min': 150, 'price_max': 260})
        self._rule(percent_price=10)
        self._tint_agreement(discount=5)

        line = self._tint()

        self.assertEqual(line.tint_snapshot['list_price'], 300)
        self.assertEqual((line.price_unit, line.discount), (260, 5))
        self.assertEqual((line.pricing_rule_type, line.pricing_rule_origin), ('tint', 'Entintado · 5%'))
        self.assertEqual(line.price_subtotal, 247)

    def test_same_price_origin_as_pos(self):
        """Mismos datos y misma leyenda que «paridad con Ventas» en
        `static/tests/unit/tint_order.test.js`; se comparan sin espacios porque cada lado
        formatea la moneda con su propia utilería."""
        second = self.env['product.product'].create({
            'name': 'Colorante tarifa 4', 'default_code': 'TINT-PL-COL4',
            'tint_role': 'colorant', 'uom_id': self.point.id, 'list_price': 1.5,
            'taxes_id': [Command.clear()], 'is_storable': True,
        })
        self.formula.line_ids = [Command.clear(),
                                 Command.create({'colorant_id': self.colorant.id, 'points': 25, 'sequence': 1}),
                                 Command.create({'colorant_id': second.id, 'points': 20, 'sequence': 2})]
        self.range.write({'price_min': 150, 'price_max': 260})
        rule = self._rule(percent_price=10)

        line = self._order()._apply_tint(self.formula, self.base, 1)
        self.assertEqual(rule.name, 'Entintado: [TINT-PL-BASE] Base Deep Galón tarifa + [AZ-PL] Azul tarifa')
        self.assertEqual((line.price_unit, line.price_origin), (252, 'tint_pricelist'))
        self.assertEqual(
            _without_spaces(line.price_origin_label),
            _without_spaces('Base $ 200.00 + colorantes $ 80.00 = $ 280.00 → Tarifa «Sucursal tarifa entintado», '
                            'regla «Entintado: [TINT-PL-BASE] Base Deep Galón tarifa + [AZ-PL] Azul tarifa»: '
                            '$ 252.00'),
        )

    def test_same_reprice_as_pos(self):
        """Mismos datos que «la base entintada del ticket sigue a la tarifa del pedido» en
        `static/tests/unit/tint_order.test.js`: el entintado de lista 280 se agrega sin regla
        (260 por el rango) y, al cambiar a una tarifa con -10 % de la base y el color,
        Ventas y caja cobran 252."""
        second = self.env['product.product'].create({
            'name': 'Colorante tarifa 3', 'default_code': 'TINT-PL-COL3',
            'tint_role': 'colorant', 'uom_id': self.point.id, 'list_price': 1.5,
            'taxes_id': [Command.clear()], 'is_storable': True,
        })
        self.formula.line_ids = [Command.clear(),
                                 Command.create({'colorant_id': self.colorant.id, 'points': 25, 'sequence': 1}),
                                 Command.create({'colorant_id': second.id, 'points': 20, 'sequence': 2})]
        self.range.write({'price_min': 150, 'price_max': 260})
        order = self._order(self.env['product.pricelist'].create({'name': 'Tarifa sin regla'}))
        line = order._apply_tint(self.formula, self.base, 1)
        self.assertEqual(line.price_unit, 260)

        self._rule(percent_price=10)
        order.pricelist_id = self.pricelist
        self.assertEqual(line.price_unit, 252)
