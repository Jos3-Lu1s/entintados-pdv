# -*- coding: utf-8 -*-

from odoo.exceptions import ValidationError
from odoo.tests import Form
from odoo.tests.common import TransactionCase, tagged


@tagged('post_install', '-at_install')
class TestPricelistItemTint(TransactionCase):
    """Una regla «Aplicar en = Entintado» es global, apunta a un producto base y un color
    opcionales (vacío es «todos»), y nunca fija el precio de un producto vendido solo.
    """

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.items = cls.env['product.pricelist.item']
        cls.scheme = cls.env['tint.schema'].create({'name': 'Esquema Entintado TRF'})
        cls.line = cls.env['lines.product'].create({'name': 'Vinílica TRF', 'scheme': cls.scheme.id})
        cls.gallon = cls.env.ref('entintados_pdv.tint_size_gallon')
        cls.deep = cls.env.ref('entintados_pdv.tint_base_type_d')
        cls.white = cls.env.ref('entintados_pdv.tint_base_type_w')
        cls.gallery = cls.env['tint.gallery'].create({'name': 'Galería TRF', 'code': 'TRF'})
        cls.color = cls.env['tint.color'].create({
            'name': 'Azul TRF', 'code': 'AZ-TRF', 'gallery_id': cls.gallery.id,
        })
        cls.base = cls.env['product.template'].create({
            'name': 'Base Deep Galón TRF',
            'default_code': 'TRF-BASE-DG',
            'tint_role': 'base',
            'tint_base_type_id': cls.deep.id,
            'tint_size_id': cls.gallon.id,
            'lines_product_id': cls.line.id,
            'list_price': 300.0,
            'is_storable': True,
        }).product_variant_id
        cls.other_color = cls.env['tint.color'].create({
            'name': 'Rojo TRF', 'code': 'RJ-TRF', 'gallery_id': cls.gallery.id,
        })
        cls.other_base = cls.env['product.template'].create({
            'name': 'Base Deep Galón TRF 2',
            'default_code': 'TRF-BASE-DG2',
            'tint_role': 'base',
            'tint_base_type_id': cls.deep.id,
            'tint_size_id': cls.gallon.id,
            'lines_product_id': cls.line.id,
            'list_price': 300.0,
            'is_storable': True,
        }).product_variant_id
        cls.white_base = cls.env['product.template'].create({
            'name': 'Base Blanca Galón TRF',
            'default_code': 'TRF-BASE-WG',
            'tint_role': 'base',
            'tint_base_type_id': cls.white.id,
            'tint_size_id': cls.gallon.id,
            'lines_product_id': cls.line.id,
            'list_price': 280.0,
            'is_storable': True,
        }).product_variant_id
        cls.plain_product = cls.env['product.template'].create({
            'name': 'Brocha TRF',
            'default_code': 'TRF-BROCHA',
            'list_price': 50.0,
        }).product_variant_id
        cls.formula = cls.env['tint.color.formula'].create({
            'color_id': cls.color.id,
            'base_type_id': cls.deep.id,
            'size_id': cls.gallon.id,
        })
        cls.other_formula = cls.env['tint.color.formula'].create({
            'color_id': cls.other_color.id,
            'base_type_id': cls.deep.id,
            'size_id': cls.gallon.id,
        })
        cls.pricelist = cls.env['product.pricelist'].create({'name': 'Sucursal TRF'})

    def _tint_rule(self, **extra):
        return self.items.create({
            'pricelist_id': self.pricelist.id,
            'display_applied_on': '4_entintado',
            'tint_base_product_id': self.base.id,
            'tint_color_id': self.color.id,
            'compute_price': 'percentage',
            'percent_price': 10.0,
            **extra,
        })

    def _form(self):
        # compute_price solo es editable con product.group_product_pricelist.
        return Form(self.items.with_context(
            default_pricelist_id=self.pricelist.id, default_compute_price='percentage'))

    # --- Guardado como regla global ---------------------------------------

    def test_create_tint_rule_is_global(self):
        rule = self._tint_rule(product_tmpl_id=self.base.product_tmpl_id.id)

        self.assertEqual(rule.display_applied_on, '4_entintado')
        self.assertEqual(rule.applied_on, '3_global')
        self.assertFalse(rule.product_tmpl_id)
        self.assertFalse(rule.product_id)
        self.assertFalse(rule.categ_id)

    def test_write_product_on_tint_rule_ignored(self):
        rule = self._tint_rule()

        rule.write({'applied_on': '1_product', 'product_tmpl_id': self.base.product_tmpl_id.id})

        self.assertEqual(rule.applied_on, '3_global')
        self.assertFalse(rule.product_tmpl_id)

    def test_tint_filter_fields_removed(self):
        for field_name in ('tint_size_id', 'tint_base_type_id', 'tint_gallery_id'):
            self.assertNotIn(field_name, self.items._fields)

    # --- Producto base y color opcionales ---------------------------------

    def test_base_and_color_optional(self):
        self.assertFalse(self._tint_rule(tint_color_id=False).tint_color_id)
        self.assertFalse(self._tint_rule(tint_base_product_id=False).tint_base_product_id)
        general = self._tint_rule(tint_base_product_id=False, tint_color_id=False)
        self.assertFalse(general.tint_base_product_id or general.tint_color_id)

        rule = self._tint_rule()
        rule.tint_color_id = False
        self.assertFalse(rule.tint_color_id)

    def test_color_needs_formula(self):
        no_formula = self.env['tint.color'].create({
            'name': 'Verde TRF', 'code': 'VD-TRF', 'gallery_id': self.gallery.id,
        })
        with self.assertRaisesRegex(ValidationError, 'no tiene una fórmula vigente'):
            self._tint_rule(tint_base_product_id=False, tint_color_id=no_formula.id)

    def test_product_must_be_a_base(self):
        with self.assertRaisesRegex(ValidationError, 'no es una base de entintado'):
            self._tint_rule(tint_base_product_id=self.plain_product.id)

    def test_color_must_fit_base_type(self):
        # El color solo tiene fórmula para base Deep.
        with self.assertRaisesRegex(ValidationError, 'no tiene una fórmula vigente'):
            self._tint_rule(tint_base_product_id=self.white_base.id)

    def test_other_rule_types_skip_tint_check(self):
        rule = self.items.create({
            'pricelist_id': self.pricelist.id,
            'compute_price': 'percentage',
            'percent_price': 10.0,
        })
        self.assertFalse(rule.tint_base_product_id)

    # --- Nombre -----------------------------------------------------------

    def test_name_shows_base_and_color(self):
        rule = self._tint_rule()

        self.assertEqual(rule.name, 'Entintado: %s + %s' % (self.base.display_name, self.color.display_name))
        self.assertEqual(rule.name, 'Entintado: [TRF-BASE-DG] Base Deep Galón TRF + [AZ-TRF] Azul TRF')

    def test_name_without_base_or_color(self):
        self.assertEqual(self._tint_rule(tint_color_id=False).name, 'Entintado: %s' % self.base.display_name)
        self.assertEqual(self._tint_rule(tint_base_product_id=False).name, 'Entintado: [AZ-TRF] Azul TRF')
        self.assertEqual(self._tint_rule(tint_base_product_id=False, tint_color_id=False).name, 'Entintado: Todos')

    # --- Captura en el formulario -----------------------------------------

    def test_form_saves_base_and_color(self):
        form = self._form()
        form.display_applied_on = '1_product'
        form.product_tmpl_id = self.base.product_tmpl_id
        form.display_applied_on = '4_entintado'
        form.tint_base_product_id = self.base
        form.tint_color_id = self.color
        form.percent_price = 10.0
        rule = form.save()

        self.assertEqual(rule.applied_on, '3_global')
        self.assertFalse(rule.product_tmpl_id)
        self.assertFalse(rule.esquema_id)
        self.assertFalse(rule.linea_id)
        self.assertEqual(rule.tint_base_product_id, self.base)
        self.assertEqual(rule.tint_color_id, self.color)
        self.assertEqual(rule.name, 'Entintado: %s + %s' % (self.base.display_name, self.color.display_name))

    def test_form_saves_without_base_and_color(self):
        form = self._form()
        form.display_applied_on = '4_entintado'
        form.percent_price = 5.0
        rule = form.save()

        self.assertEqual(rule.applied_on, '3_global')
        self.assertFalse(rule.tint_base_product_id)
        self.assertFalse(rule.tint_color_id)
        self.assertEqual(rule.name, 'Entintado: Todos')

    def test_form_clearing_base_keeps_color(self):
        form = self._form()
        form.display_applied_on = '4_entintado'
        form.tint_base_product_id = self.base
        form.tint_color_id = self.color

        form.tint_base_product_id = self.env['product.product']
        self.assertEqual(form.tint_color_id, self.color)

    def test_form_base_of_other_type_clears_color(self):
        form = self._form()
        form.display_applied_on = '4_entintado'
        form.tint_base_product_id = self.base
        form.tint_color_id = self.color

        form.tint_base_product_id = self.other_base
        self.assertEqual(form.tint_color_id, self.color)

        form.tint_base_product_id = self.white_base
        self.assertFalse(form.tint_color_id)

    def test_form_leaving_tint_clears_base_and_color(self):
        form = self._form()
        form.display_applied_on = '4_entintado'
        form.tint_base_product_id = self.base
        form.tint_color_id = self.color

        form.display_applied_on = '1_product'
        self.assertFalse(form.tint_base_product_id)
        self.assertFalse(form.tint_color_id)

    def test_form_scheme_to_tint_clears_scheme_and_line(self):
        form = self._form()
        form.display_applied_on = '3_esquema'
        form.esquema_id = self.scheme
        form.linea_id = self.line

        form.display_applied_on = '4_entintado'
        self.assertFalse(form.esquema_id)
        self.assertFalse(form.linea_id)

    def test_tint_to_scheme_clears_base_and_color(self):
        rule = self.items.new({
            'pricelist_id': self.pricelist.id,
            'display_applied_on': '4_entintado',
            'tint_base_product_id': self.base.id,
            'tint_color_id': self.color.id,
        })
        rule.display_applied_on = '3_esquema'
        rule._onchange_applied_on_esquema()

        self.assertFalse(rule.tint_base_product_id)
        self.assertFalse(rule.tint_color_id)
        self.assertEqual(rule.applied_on, '3_global')

    # --- Separación de reglas ---------------------------------------------

    def test_tint_rule_does_not_price_products(self):
        self._tint_rule()

        self.assertEqual(self.pricelist._get_product_price(self.base, 1.0), 300.0)

    def test_cost_base_is_rejected(self):
        with self.assertRaises(ValidationError):
            self._tint_rule(base='standard_price')
        with self.assertRaises(ValidationError):
            self._tint_rule(compute_price='formula', base='standard_price')

        rule = self._tint_rule(compute_price='fixed', fixed_price=250.0)
        with self.assertRaises(ValidationError):
            rule.write({'compute_price': 'formula', 'base': 'standard_price'})

    def test_cost_base_allowed_outside_tint(self):
        rule = self.items.create({
            'pricelist_id': self.pricelist.id,
            'compute_price': 'formula',
            'base': 'standard_price',
        })
        self.assertEqual(rule.base, 'standard_price')

    # --- Aplicabilidad a un entintado -------------------------------------

    def _applies(self, rule, base=None, formula=None, containers=1):
        formula = self.formula if formula is None else formula
        return rule._is_applicable_for_tint(
            base or self.base, containers, formula.color_id)

    def test_base_and_color_must_match(self):
        rule = self._tint_rule()

        self.assertTrue(self._applies(rule))
        self.assertFalse(self._applies(rule, base=self.other_base))
        self.assertFalse(self._applies(rule, formula=self.other_formula))

    def test_unknown_color_matches_only_rules_without_color(self):
        no_color = self.env['tint.color']

        self.assertFalse(self._tint_rule()._is_applicable_for_tint(self.base, 1, no_color))
        self.assertTrue(self._tint_rule(tint_color_id=False)._is_applicable_for_tint(self.base, 1, no_color))

    def test_empty_fields_match_any(self):
        base_only = self._tint_rule(tint_color_id=False)
        color_only = self._tint_rule(tint_base_product_id=False)
        general = self._tint_rule(tint_base_product_id=False, tint_color_id=False)

        self.assertTrue(self._applies(base_only, formula=self.other_formula))
        self.assertFalse(self._applies(base_only, base=self.other_base))
        self.assertTrue(self._applies(color_only, base=self.other_base))
        self.assertFalse(self._applies(color_only, formula=self.other_formula))
        for base in (self.base, self.other_base):
            for formula in (self.formula, self.other_formula):
                self.assertTrue(self._applies(general, base=base, formula=formula))

    def test_specificity_order(self):
        general = self._tint_rule(tint_base_product_id=False, tint_color_id=False)
        color_only = self._tint_rule(tint_base_product_id=False)
        base_only = self._tint_rule(tint_color_id=False)
        both = self._tint_rule()

        ranked = (general | color_only | both | base_only).sorted(
            lambda rule: rule._tint_specificity(), reverse=True)
        self.assertEqual(ranked.ids, [both.id, base_only.id, color_only.id, general.id])

    def test_min_quantity_counts_containers(self):
        rule = self._tint_rule(min_quantity=4)

        self.assertFalse(self._applies(rule, containers=3))
        self.assertTrue(self._applies(rule, containers=4))

    def test_product_rules_never_apply_to_tint(self):
        rule = self.items.create({
            'pricelist_id': self.pricelist.id,
            'compute_price': 'percentage',
            'percent_price': 10.0,
        })
        self.assertFalse(self._applies(rule))

    # --- Carga en la caja -------------------------------------------------

    def test_pos_loads_tint_rule_fields(self):
        fields_loaded = self.items._load_pos_data_fields(False)
        for field_name in ('display_applied_on', 'esquema_id', 'linea_id', 'tint_base_product_id', 'tint_color_id',
                           'compute_price', 'fixed_price', 'percent_price', 'base',
                           'base_pricelist_id', 'date_start', 'date_end', 'min_quantity'):
            self.assertIn(field_name, fields_loaded)
        for field_name in ('tint_size_id', 'tint_base_type_id', 'tint_gallery_id'):
            self.assertNotIn(field_name, fields_loaded)
        self.assertIn('tint_container_qty', self.env['sale.order.line']._load_pos_data_fields(False))
        self.assertIn('tint_color_id', self.env['pos.order.line']._load_pos_data_fields(False))
