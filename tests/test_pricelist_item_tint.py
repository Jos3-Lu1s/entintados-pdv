# -*- coding: utf-8 -*-

from odoo.exceptions import ValidationError
from odoo.tests import Form
from odoo.tests.common import TransactionCase, tagged


@tagged('post_install', '-at_install')
class TestPricelistItemTint(TransactionCase):
    """Una regla «Aplicar en = Entintado» es global, filtra por esquema, línea, presentación,
    tipo de base, galería, producto base y color, y nunca fija el precio de un producto vendido solo.
    """

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.items = cls.env['product.pricelist.item']
        cls.scheme = cls.env['tint.schema'].create({'name': 'Esquema Entintado TRF'})
        cls.line = cls.env['lines.product'].create({'name': 'Vinílica TRF', 'scheme': cls.scheme.id})
        cls.other_line = cls.env['lines.product'].create({'name': 'Esmalte TRF', 'scheme': cls.scheme.id})
        cls.gallon = cls.env.ref('entintados_pdv.tint_size_gallon')
        cls.liter = cls.env.ref('entintados_pdv.tint_size_liter')
        cls.deep = cls.env.ref('entintados_pdv.tint_base_type_d')
        cls.white = cls.env.ref('entintados_pdv.tint_base_type_w')
        cls.gallery = cls.env['tint.gallery'].create({'name': 'Galería TRF', 'code': 'TRF'})
        cls.other_gallery = cls.env['tint.gallery'].create({'name': 'Galería TRF2', 'code': 'TRF2'})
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
            'compute_price': 'percentage',
            'percent_price': 10.0,
            **extra,
        })

    # --- Guardado como regla global ---------------------------------------

    def test_create_tint_rule_is_global(self):
        rule = self._tint_rule(product_tmpl_id=self.base.product_tmpl_id.id, tint_size_id=self.gallon.id)

        self.assertEqual(rule.display_applied_on, '4_entintado')
        self.assertEqual(rule.applied_on, '3_global')
        self.assertFalse(rule.product_tmpl_id)
        self.assertFalse(rule.product_id)
        self.assertFalse(rule.categ_id)
        self.assertEqual(rule.tint_size_id, self.gallon)

    def test_write_product_on_tint_rule_ignored(self):
        rule = self._tint_rule()

        rule.write({'applied_on': '1_product', 'product_tmpl_id': self.base.product_tmpl_id.id})

        self.assertEqual(rule.applied_on, '3_global')
        self.assertFalse(rule.product_tmpl_id)

    def test_name_lists_filled_filters(self):
        self.assertEqual(self._tint_rule().name, 'Entintado')
        rule = self._tint_rule(
            esquema_id=self.scheme.id, linea_id=self.line.id, tint_size_id=self.gallon.id,
            tint_base_type_id=self.deep.id, tint_gallery_id=self.gallery.id,
        )
        self.assertEqual(rule.name, 'Entintado: %s' % ' · '.join([
            self.scheme.name, self.line.name, self.gallon.name, self.deep.name, self.gallery.name,
        ]))

    def test_name_shows_base_and_color(self):
        rule = self._tint_rule(
            linea_id=self.line.id, tint_base_product_id=self.base.id, tint_color_id=self.color.id)
        self.assertEqual(rule.name, 'Entintado: %s + %s' % (self.base.display_name, self.color.display_name))
        self.assertEqual(rule.name, 'Entintado: [TRF-BASE-DG] Base Deep Galón TRF + [AZ-TRF] Azul TRF')

        self.assertEqual(self._tint_rule(tint_color_id=self.color.id).name,
                         'Entintado: %s' % self.color.display_name)

    def test_leaving_tint_clears_tint_filters(self):
        rule = self.items.new({
            'pricelist_id': self.pricelist.id,
            'display_applied_on': '4_entintado',
            'esquema_id': self.scheme.id,
            'tint_size_id': self.gallon.id,
            'tint_base_type_id': self.deep.id,
            'tint_gallery_id': self.gallery.id,
            'tint_base_product_id': self.base.id,
            'tint_color_id': self.color.id,
        })
        rule.display_applied_on = '1_product'
        rule._onchange_applied_on_esquema()

        self.assertFalse(rule.esquema_id)
        self.assertFalse(rule.tint_size_id)
        self.assertFalse(rule.tint_base_type_id)
        self.assertFalse(rule.tint_gallery_id)
        self.assertFalse(rule.tint_base_product_id)
        self.assertFalse(rule.tint_color_id)

    def test_form_product_to_tint_saves_global(self):
        # compute_price solo es editable con product.group_product_pricelist.
        form = Form(self.items.with_context(
            default_pricelist_id=self.pricelist.id, default_compute_price='percentage'))
        form.display_applied_on = '1_product'
        form.product_tmpl_id = self.base.product_tmpl_id
        form.display_applied_on = '4_entintado'
        form.linea_id = self.line
        form.tint_size_id = self.gallon
        form.tint_base_type_id = self.deep
        form.tint_gallery_id = self.gallery
        form.percent_price = 10.0
        rule = form.save()

        self.assertEqual(rule.applied_on, '3_global')
        self.assertFalse(rule.product_tmpl_id)
        self.assertFalse(rule.esquema_id)
        self.assertEqual(rule.linea_id, self.line)
        self.assertEqual(rule._tint_specificity(), (0, 4))

    def test_form_base_and_color_fill_filters(self):
        form = Form(self.items.with_context(
            default_pricelist_id=self.pricelist.id, default_compute_price='percentage'))
        form.display_applied_on = '4_entintado'
        form.tint_base_product_id = self.base
        form.tint_color_id = self.color
        form.percent_price = 10.0
        rule = form.save()

        self.assertEqual(rule.esquema_id, self.scheme)
        self.assertEqual(rule.linea_id, self.line)
        self.assertEqual(rule.tint_size_id, self.gallon)
        self.assertEqual(rule.tint_base_type_id, self.deep)
        self.assertEqual(rule.tint_gallery_id, self.gallery)
        self.assertEqual(rule.tint_base_product_id, self.base)
        self.assertEqual(rule.tint_color_id, self.color)
        self.assertEqual(rule.name, 'Entintado: %s + %s' % (self.base.display_name, self.color.display_name))

    def test_form_changed_filter_clears_base(self):
        form = Form(self.items.with_context(
            default_pricelist_id=self.pricelist.id, default_compute_price='percentage'))
        form.display_applied_on = '4_entintado'
        form.tint_base_product_id = self.base
        form.tint_size_id = self.liter

        self.assertFalse(form.tint_base_product_id)

    def test_tint_to_scheme_keeps_scheme_only(self):
        rule = self.items.new({
            'pricelist_id': self.pricelist.id,
            'display_applied_on': '4_entintado',
            'esquema_id': self.scheme.id,
            'tint_size_id': self.gallon.id,
        })
        rule.display_applied_on = '3_esquema'
        rule._onchange_applied_on_esquema()

        self.assertEqual(rule.esquema_id, self.scheme)
        self.assertFalse(rule.tint_size_id)

    # --- Filtros que se llenan y se delimitan -----------------------------

    def _applies(self, rule, base=None, formula=None, containers=1):
        formula = self.formula if formula is None else formula
        return rule._is_applicable_for_tint(
            base or self.base, containers, formula.gallery_id, formula.color_id)

    def _new_tint_rule(self, **values):
        return self.items.new({
            'pricelist_id': self.pricelist.id,
            'display_applied_on': '4_entintado',
            **values,
        })

    def test_base_fills_its_filters(self):
        rule = self._new_tint_rule(tint_base_product_id=self.base.id)
        rule._onchange_tint_base_product_id()

        self.assertEqual(rule.esquema_id, self.scheme)
        self.assertEqual(rule.linea_id, self.line)
        self.assertEqual(rule.tint_size_id, self.gallon)
        self.assertEqual(rule.tint_base_type_id, self.deep)

    def test_color_fills_gallery(self):
        rule = self._new_tint_rule(tint_color_id=self.color.id)
        rule._onchange_tint_color_id()

        self.assertEqual(rule.tint_gallery_id, self.gallery)

    def test_matching_filters_keep_base_and_color(self):
        rule = self._new_tint_rule(
            esquema_id=self.scheme.id, linea_id=self.line.id, tint_size_id=self.gallon.id,
            tint_base_type_id=self.deep.id, tint_gallery_id=self.gallery.id,
            tint_base_product_id=self.base.id, tint_color_id=self.color.id,
        )
        rule._onchange_tint_filters()

        self.assertEqual(rule.tint_base_product_id, self.base)
        self.assertEqual(rule.tint_color_id, self.color)

    def test_changed_filter_clears_base(self):
        for field_name, value in (
            ('linea_id', self.other_line), ('tint_size_id', self.liter), ('tint_base_type_id', self.white),
        ):
            rule = self._new_tint_rule(tint_base_product_id=self.base.id, **{field_name: value.id})
            rule._onchange_tint_filters()
            self.assertFalse(rule.tint_base_product_id, field_name)

    def test_changed_filter_clears_color(self):
        rule = self._new_tint_rule(tint_color_id=self.color.id, tint_gallery_id=self.other_gallery.id)
        rule._onchange_tint_filters()
        self.assertFalse(rule.tint_color_id)

        # El color no tiene fórmula para base blanca.
        rule = self._new_tint_rule(tint_color_id=self.color.id, tint_base_type_id=self.white.id)
        rule._onchange_tint_filters()
        self.assertFalse(rule.tint_color_id)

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

    def test_rule_without_filters_applies(self):
        self.assertTrue(self._applies(self._tint_rule()))

    def test_each_filter_must_match(self):
        matching = self._tint_rule(
            esquema_id=self.scheme.id, linea_id=self.line.id, tint_size_id=self.gallon.id,
            tint_base_type_id=self.deep.id, tint_gallery_id=self.gallery.id,
        )
        self.assertTrue(self._applies(matching))

        for field_name, value in (
            ('linea_id', self.other_line), ('tint_size_id', self.liter),
            ('tint_base_type_id', self.white), ('tint_gallery_id', self.other_gallery),
        ):
            rule = self._tint_rule(**{field_name: value.id})
            self.assertFalse(self._applies(rule), field_name)

    def test_base_and_color_must_match(self):
        rule = self._tint_rule(tint_base_product_id=self.base.id, tint_color_id=self.color.id)

        self.assertTrue(self._applies(rule))
        self.assertFalse(self._applies(rule, base=self.other_base))
        self.assertFalse(self._applies(rule, formula=self.other_formula))

    def test_unknown_color_or_gallery_never_matches(self):
        no_gallery = self.env['tint.gallery']
        no_color = self.env['tint.color']
        rule = self._tint_rule(tint_color_id=self.color.id)

        self.assertTrue(rule._is_applicable_for_tint(self.base, 1, no_gallery, self.color))
        self.assertFalse(rule._is_applicable_for_tint(self.base, 1, no_gallery, self.other_color))
        self.assertFalse(rule._is_applicable_for_tint(self.base, 1, no_gallery, no_color))

    def test_gallery_filter_needs_formula_gallery(self):
        rule = self._tint_rule(tint_gallery_id=self.gallery.id)

        self.assertFalse(rule._is_applicable_for_tint(self.base, 1, self.env['tint.gallery'], self.color))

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

    def test_specificity_counts_filters(self):
        self.assertEqual(self._tint_rule()._tint_specificity(), (0, 0))
        rule = self._tint_rule(linea_id=self.line.id, tint_size_id=self.gallon.id, tint_base_type_id=self.deep.id)
        self.assertEqual(rule._tint_specificity(), (0, 3))

    def test_specificity_puts_base_and_color_first(self):
        general = self._tint_rule(
            esquema_id=self.scheme.id, linea_id=self.line.id, tint_size_id=self.gallon.id,
            tint_base_type_id=self.deep.id, tint_gallery_id=self.gallery.id)
        color_only = self._tint_rule(tint_color_id=self.color.id)
        base_only = self._tint_rule(tint_base_product_id=self.base.id)
        both = self._tint_rule(tint_base_product_id=self.base.id, tint_color_id=self.color.id)

        ranked = (general | color_only | base_only | both).sorted(
            lambda rule: rule._tint_specificity(), reverse=True)
        self.assertEqual(ranked.ids, [both.id, base_only.id, color_only.id, general.id])

    # --- Carga en la caja -------------------------------------------------

    def test_pos_loads_tint_rule_fields(self):
        fields_loaded = self.items._load_pos_data_fields(False)
        for field_name in ('display_applied_on', 'esquema_id', 'linea_id', 'tint_size_id', 'tint_base_type_id',
                           'tint_gallery_id', 'tint_base_product_id', 'tint_color_id',
                           'compute_price', 'fixed_price', 'percent_price', 'base',
                           'base_pricelist_id', 'date_start', 'date_end', 'min_quantity'):
            self.assertIn(field_name, fields_loaded)
        self.assertIn('tint_container_qty', self.env['sale.order.line']._load_pos_data_fields(False))
        self.assertIn('tint_color_id', self.env['pos.order.line']._load_pos_data_fields(False))
