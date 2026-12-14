# -*- coding: utf-8 -*-

import psycopg2

from odoo.exceptions import ValidationError
from odoo.tests import Form
from odoo.tests.common import TransactionCase, tagged
from odoo.tools import mute_logger


@tagged('post_install', '-at_install')
class TestPartnerTintAgreements(TransactionCase):
    """El acuerdo de un entintado es un acuerdo de producto con una base y un color: es único
    por cliente, base y color, y no aplica a la base vendida sola."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.Rule = cls.env['res.partner.discount.rule']
        cls.deep = cls.env.ref('entintados_pdv.tint_base_type_d')
        cls.white = cls.env.ref('entintados_pdv.tint_base_type_w')
        cls.gallon = cls.env.ref('entintados_pdv.tint_size_gallon')
        cls.gallery = cls.env['tint.gallery'].create({'name': 'Galería ACE', 'code': 'ACE'})
        cls.color = cls.env['tint.color'].create({
            'name': 'Aguamarina ACE', 'code': 'AG-ACE', 'gallery_id': cls.gallery.id,
        })
        cls.other_color = cls.env['tint.color'].create({
            'name': 'Coral ACE', 'code': 'CO-ACE', 'gallery_id': cls.gallery.id,
        })
        cls.white_color = cls.env['tint.color'].create({
            'name': 'Hueso ACE', 'code': 'HU-ACE', 'gallery_id': cls.gallery.id,
        })
        for color, base_type in ((cls.color, cls.deep), (cls.other_color, cls.deep), (cls.white_color, cls.white)):
            cls.env['tint.color.formula'].create({
                'color_id': color.id, 'base_type_id': base_type.id, 'size_id': cls.gallon.id,
            })
        cls.base = cls.env['product.template'].create({
            'name': 'Base Deep Galón ACE',
            'default_code': 'ACE-BASE-DG',
            'tint_role': 'base',
            'tint_base_type_id': cls.deep.id,
            'tint_size_id': cls.gallon.id,
            'list_price': 300.0,
            'is_storable': True,
        }).product_variant_id
        cls.white_base = cls.env['product.template'].create({
            'name': 'Base White Galón ACE',
            'default_code': 'ACE-BASE-WG',
            'tint_role': 'base',
            'tint_base_type_id': cls.white.id,
            'tint_size_id': cls.gallon.id,
            'list_price': 280.0,
            'is_storable': True,
        }).product_variant_id
        cls.product = cls.env['product.template'].create({
            'name': 'Brocha ACE', 'list_price': 50.0,
        }).product_variant_id

    def _partner(self, name):
        return self.env['res.partner'].create({'name': name, 'is_customer': True, 'phone': '1234567890'})

    def _tint_rule(self, partner, color=None, base=None, **extra):
        values = {
            'partner_id': partner.id,
            'applied_on': '0_product',
            'rule_type': 'discount',
            'product_id': (base or self.base).id,
            'tint_color_id': (color or self.color).id,
            'discount': 10.0,
        }
        values.update(extra)
        return self.Rule.create(values)

    # --- Captura ---------------------------------------------------------

    def test_discount_and_fixed_price_names(self):
        partner = self._partner('Cliente Nombre ACE')
        discount = self._tint_rule(partner)
        fixed = self._tint_rule(partner, color=self.other_color, rule_type='fixed_price', discount=0.0,
                                fixed_price=500.0)

        self.assertEqual(discount.name, '[ACE-BASE-DG] Base Deep Galón ACE + [AG-ACE] Aguamarina ACE: 10.00%')
        currency = fixed.company_id.currency_id or self.env.company.currency_id
        self.assertEqual(
            fixed.name,
            '[ACE-BASE-DG] Base Deep Galón ACE + [CO-ACE] Coral ACE: 500.00 %s / %s'
            % (currency.name, self.base.uom_id.name))

    def test_tint_applied_on_removed(self):
        values = dict(self.Rule._fields['applied_on'].selection)
        self.assertEqual(set(values), {'0_product', '1_line', '2_scheme'})

    def test_color_only_on_product_rule(self):
        scheme = self.env['tint.schema'].create({'name': 'Esquema Color ACE'})
        line = self.env['lines.product'].create({'name': 'Línea Color ACE', 'scheme': scheme.id})
        partner = self._partner('Cliente Color Línea ACE')
        with self.assertRaisesRegex(ValidationError, 'El color solo se puede capturar en un acuerdo de un producto base'):
            self.Rule.create({
                'partner_id': partner.id, 'applied_on': '1_line', 'rule_type': 'discount',
                'line_id': line.id, 'tint_color_id': self.color.id, 'discount': 10.0,
            })

    def test_fixed_price_only_on_product(self):
        scheme = self.env['tint.schema'].create({'name': 'Esquema Precio ACE'})
        line = self.env['lines.product'].create({'name': 'Línea Precio ACE', 'scheme': scheme.id})
        partner = self._partner('Cliente Precio Línea ACE')
        with self.assertRaisesRegex(ValidationError, 'El precio fijo solo puede ser configurado a nivel de Producto.$'):
            self.Rule.create({
                'partner_id': partner.id, 'applied_on': '1_line', 'rule_type': 'fixed_price',
                'line_id': line.id, 'fixed_price': 40.0,
            })

    def test_product_must_be_tint_base(self):
        partner = self._partner('Cliente No Base ACE')
        with self.assertRaisesRegex(ValidationError, 'no es una base de entintado'):
            self._tint_rule(partner, base=self.product)

    def test_color_must_match_base_type(self):
        partner = self._partner('Cliente Color ACE')
        with self.assertRaisesRegex(ValidationError, 'no tiene una fórmula vigente'):
            self._tint_rule(partner, color=self.white_color)

    def test_archived_color_rejected(self):
        partner = self._partner('Cliente Archivado ACE')
        archived = self.env['tint.color'].create({
            'name': 'Gris ACE', 'code': 'GR-ACE', 'gallery_id': self.gallery.id,
        })
        self.env['tint.color.formula'].create({
            'color_id': archived.id, 'base_type_id': self.deep.id, 'size_id': self.gallon.id,
        })
        archived.active = False
        with self.assertRaisesRegex(ValidationError, 'no tiene una fórmula vigente'):
            self._tint_rule(partner, color=archived)

    def test_fixed_price_allowed_with_color(self):
        partner = self._partner('Cliente Fijo ACE')
        rule = self._tint_rule(partner, rule_type='fixed_price', discount=0.0, fixed_price=500.0)
        self.assertEqual(rule.rule_type, 'fixed_price')

    # --- Captura en la ficha del cliente -----------------------------------

    def test_form_captures_tint_fixed_price(self):
        partner = self._partner('Cliente Form ACE')
        with Form(partner) as partner_form:
            with partner_form.discount_rule_ids.new() as rule_form:
                rule_form.product_id = self.base
                rule_form.tint_color_id = self.color
                rule_form.rule_type = 'fixed_price'
                self.assertEqual(rule_form.applied_on, '0_product')
                self.assertEqual(rule_form.product_id, self.base)
                rule_form.fixed_price = 500.0

        rule = partner.discount_rule_ids
        self.assertEqual((rule.applied_on, rule.rule_type, rule.fixed_price), ('0_product', 'fixed_price', 500.0))
        self.assertEqual(rule.tint_color_id, self.color)

    def test_form_base_change_clears_incompatible_color(self):
        partner = self._partner('Cliente Cambio Base ACE')
        with Form(partner) as partner_form:
            with partner_form.discount_rule_ids.new() as rule_form:
                rule_form.product_id = self.base
                rule_form.tint_color_id = self.color
                rule_form.product_id = self.white_base
                self.assertFalse(rule_form.tint_color_id)
                rule_form.tint_color_id = self.white_color
                rule_form.discount = 4.0

        self.assertEqual(partner.discount_rule_ids.tint_color_id, self.white_color)

    def test_form_leaving_product_clears_base_and_color(self):
        scheme = self.env['tint.schema'].create({'name': 'Esquema ACE'})
        line = self.env['lines.product'].create({'name': 'Línea ACE', 'scheme': scheme.id})
        partner = self._partner('Cliente Salida ACE')
        with Form(partner) as partner_form:
            with partner_form.discount_rule_ids.new() as rule_form:
                rule_form.product_id = self.base
                rule_form.tint_color_id = self.color
                rule_form.applied_on = '1_line'
                self.assertFalse(rule_form.product_id)
                self.assertFalse(rule_form.tint_color_id)
                rule_form.line_id = line
                rule_form.discount = 6.0

        rule = partner.discount_rule_ids
        self.assertEqual((rule.applied_on, rule.line_id), ('1_line', line))
        self.assertFalse(rule.tint_color_id)

    def test_form_non_base_product_clears_color(self):
        partner = self._partner('Cliente Producto ACE')
        with Form(partner) as partner_form:
            with partner_form.discount_rule_ids.new() as rule_form:
                rule_form.product_id = self.base
                rule_form.tint_color_id = self.color
                rule_form.product_id = self.product
                self.assertFalse(rule_form.tint_color_id)
                rule_form.discount = 2.0

        rule = partner.discount_rule_ids
        self.assertEqual((rule.product_id, rule.tint_color_id), (self.product, self.env['tint.color']))

    def test_form_fixed_price_on_line_moves_to_product(self):
        scheme = self.env['tint.schema'].create({'name': 'Esquema Fijo ACE'})
        line = self.env['lines.product'].create({'name': 'Línea Fijo ACE', 'scheme': scheme.id})
        partner = self._partner('Cliente Línea Fijo ACE')
        with Form(partner) as partner_form:
            with partner_form.discount_rule_ids.new() as rule_form:
                rule_form.applied_on = '1_line'
                rule_form.line_id = line
                rule_form.rule_type = 'fixed_price'
                self.assertEqual(rule_form.applied_on, '0_product')
                self.assertFalse(rule_form.line_id)
                rule_form.product_id = self.product
                rule_form.fixed_price = 40.0

        self.assertEqual(partner.discount_rule_ids.applied_on, '0_product')

    def test_form_fixed_price_on_scheme_moves_to_product(self):
        scheme = self.env['tint.schema'].create({'name': 'Esquema Fijo Esquema ACE'})
        partner = self._partner('Cliente Esquema Fijo ACE')
        with Form(partner) as partner_form:
            with partner_form.discount_rule_ids.new() as rule_form:
                rule_form.applied_on = '2_scheme'
                rule_form.scheme_id = scheme
                rule_form.rule_type = 'fixed_price'
                self.assertEqual(rule_form.applied_on, '0_product')
                self.assertFalse(rule_form.scheme_id)
                rule_form.product_id = self.product
                rule_form.fixed_price = 40.0

        self.assertEqual(partner.discount_rule_ids.applied_on, '0_product')

    def test_form_color_hidden_unless_product_is_base(self):
        partner = self._partner('Cliente Color Oculto ACE')
        with Form(partner) as partner_form:
            with partner_form.discount_rule_ids.new() as rule_form:
                rule_form.product_id = self.product
                with self.assertRaises(AssertionError):
                    rule_form.tint_color_id = self.color
                rule_form.product_id = self.base
                rule_form.tint_color_id = self.color
                rule_form.discount = 1.0

        self.assertEqual(partner.discount_rule_ids.tint_color_id, self.color)

    def test_form_base_without_color_is_product_rule(self):
        partner = self._partner('Cliente Base Sin Color ACE')
        with Form(partner) as partner_form:
            with partner_form.discount_rule_ids.new() as rule_form:
                rule_form.product_id = self.base
                rule_form.discount = 5.0

        rule = partner.discount_rule_ids
        self.assertEqual((rule.applied_on, rule.product_id, rule.tint_color_id),
                         ('0_product', self.base, self.env['tint.color']))
        self.assertEqual(partner._get_partner_pricing_rule(self.base)['rule'], rule)

    # --- Unicidad --------------------------------------------------------

    def test_duplicate_tint_rule_rejected(self):
        partner = self._partner('Cliente Duplicado ACE')
        self._tint_rule(partner)
        message = ('Ya existe un acuerdo comercial para el entintado '
                   '"\\[ACE-BASE-DG\\] Base Deep Galón ACE \\+ \\[AG-ACE\\] Aguamarina ACE" '
                   'en el cliente "Cliente Duplicado ACE"')
        with self.assertRaisesRegex(ValidationError, message):
            self._tint_rule(partner, discount=5.0)
        # Dos acuerdos iguales en el mismo lote también se rechazan.
        with self.assertRaisesRegex(ValidationError, '\\[CO-ACE\\] Coral ACE'):
            self.Rule.create([
                {'partner_id': partner.id, 'applied_on': '0_product', 'rule_type': 'discount',
                 'product_id': self.base.id, 'tint_color_id': self.other_color.id, 'discount': 1.0},
                {'partner_id': partner.id, 'applied_on': '0_product', 'rule_type': 'discount',
                 'product_id': self.base.id, 'tint_color_id': self.other_color.id, 'discount': 2.0},
            ])

    def test_write_to_existing_color_rejected(self):
        partner = self._partner('Cliente Write ACE')
        self._tint_rule(partner)
        other = self._tint_rule(partner, color=self.other_color)
        with self.assertRaisesRegex(ValidationError, 'Ya existe un acuerdo comercial para el entintado'):
            other.tint_color_id = self.color

    def test_same_base_other_color_and_product_rule_coexist(self):
        partner = self._partner('Cliente Convivencia ACE')
        first = self._tint_rule(partner)
        second = self._tint_rule(partner, color=self.other_color)
        product_rule = self.Rule.create({
            'partner_id': partner.id, 'applied_on': '0_product', 'rule_type': 'discount',
            'product_id': self.base.id, 'discount': 3.0,
        })
        self.assertEqual(partner.discount_rule_ids, first | second | product_rule)

    def test_duplicate_product_rule_without_color_rejected(self):
        partner = self._partner('Cliente Base Duplicada ACE')
        self._tint_rule(partner)
        self.Rule.create({
            'partner_id': partner.id, 'applied_on': '0_product', 'rule_type': 'discount',
            'product_id': self.base.id, 'discount': 3.0,
        })
        message = ('Ya existe una regla comercial para el producto '
                   '"\\[ACE-BASE-DG\\] Base Deep Galón ACE" en el cliente "Cliente Base Duplicada ACE"')
        with self.assertRaisesRegex(ValidationError, message):
            self.Rule.create({
                'partner_id': partner.id, 'applied_on': '0_product', 'rule_type': 'discount',
                'product_id': self.base.id, 'discount': 4.0,
            })

    def test_write_removing_color_onto_existing_product_rule_rejected(self):
        partner = self._partner('Cliente Quitar Color ACE')
        tint_rule = self._tint_rule(partner)
        self.Rule.create({
            'partner_id': partner.id, 'applied_on': '0_product', 'rule_type': 'discount',
            'product_id': self.base.id, 'discount': 3.0,
        })
        with self.assertRaisesRegex(ValidationError, 'Ya existe una regla comercial para el producto'):
            tint_rule.tint_color_id = False

    def _sql_insert(self, partner, color):
        self.env.cr.execute(
            """INSERT INTO res_partner_discount_rule
                   (partner_id, applied_on, rule_type, product_id, tint_color_id, discount)
               VALUES (%s, '0_product', 'discount', %s, %s, 5.0)""",
            (partner.id, self.base.id, color.id or None),
        )

    def test_sql_duplicate_tint_rule_rejected(self):
        partner = self._partner('Cliente Índice ACE')
        self._sql_insert(partner, self.color)
        # Otro color y la base sin color sí caben.
        self._sql_insert(partner, self.other_color)
        self._sql_insert(partner, self.env['tint.color'])
        with mute_logger('odoo.sql_db'), self.assertRaises(psycopg2.errors.UniqueViolation), \
                self.env.cr.savepoint():
            self._sql_insert(partner, self.color)

    def test_sql_duplicate_product_rule_without_color_rejected(self):
        partner = self._partner('Cliente Índice Producto ACE')
        self._sql_insert(partner, self.env['tint.color'])
        with mute_logger('odoo.sql_db'), self.assertRaises(psycopg2.errors.UniqueViolation), \
                self.env.cr.savepoint():
            self._sql_insert(partner, self.env['tint.color'])

    # --- Alcance ---------------------------------------------------------

    def test_tint_rule_does_not_apply_to_base_sold_alone(self):
        partner = self._partner('Cliente Base Sola ACE')
        self._tint_rule(partner, rule_type='fixed_price', discount=0.0, fixed_price=500.0)
        self.assertEqual(partner._get_partner_pricing_rule(self.base)['type'], 'none')

    def test_product_and_tint_rules_resolve_separately(self):
        partner = self._partner('Cliente Base y Entintado ACE')
        tint_rule = self._tint_rule(partner, discount=10.0)
        product_rule = self.Rule.create({
            'partner_id': partner.id, 'applied_on': '0_product', 'rule_type': 'discount',
            'product_id': self.base.id, 'discount': 5.0,
        })

        product_result = partner._get_partner_pricing_rule(self.base)
        tint_result = partner._get_partner_tint_rule(self.base, self.color)

        self.assertEqual((product_result['origin_type'], product_result['rule']), ('product', product_rule))
        self.assertEqual((tint_result['origin_type'], tint_result['rule']), ('tint', tint_rule))
        other = partner._get_partner_tint_rule(self.base, self.other_color)
        self.assertEqual((other['origin_type'], other['rule'], other['scope']), ('product', product_rule, 'base'))

    # --- Resolución del acuerdo ------------------------------------------

    def test_tint_rule_fixed_price(self):
        partner = self._partner('Cliente Resolución Fijo ACE')
        rule = self._tint_rule(partner, rule_type='fixed_price', discount=0.0, fixed_price=500.0)

        result = partner._get_partner_tint_rule(self.base, self.color)

        self.assertEqual(
            (result['type'], result['origin_type'], result['origin_label'], result['price'], result['rule']),
            ('fixed_price', 'fixed_price', 'Precio fijo', 500.0, rule))

    def test_tint_rule_discount(self):
        partner = self._partner('Cliente Resolución Descuento ACE')
        rule = self._tint_rule(partner, discount=10.0)

        result = partner._get_partner_tint_rule(self.base, self.color)

        self.assertEqual(
            (result['type'], result['origin_type'], result['origin_label'], result['discount'], result['rule']),
            ('discount', 'tint', 'Entintado · 10%', 10.0, rule))

    def test_tint_rule_with_color_excludes_base_agreements(self):
        scheme = self.env['tint.schema'].create({'name': 'Esquema Exclusión ACE'})
        self.base.product_tmpl_id.scheme_id = scheme
        partner = self._partner('Cliente Color Gana ACE')
        partner.discount = 0.05
        tint_rule = self._tint_rule(partner, discount=5.0)
        self.Rule.create([
            {'partner_id': partner.id, 'applied_on': '0_product', 'rule_type': 'fixed_price',
             'product_id': self.base.id, 'fixed_price': 250.0},
            {'partner_id': partner.id, 'applied_on': '2_scheme', 'rule_type': 'discount',
             'scheme_id': scheme.id, 'discount': 8.0},
        ])

        result = partner._get_partner_tint_rule(self.base, self.color)

        self.assertEqual((result['type'], result['scope'], result['rule']), ('discount', 'tint', tint_rule))

    def test_tint_rule_base_fixed_price(self):
        partner = self._partner('Cliente Fijo Base ACE')
        rule = self.Rule.create({
            'partner_id': partner.id, 'applied_on': '0_product', 'rule_type': 'fixed_price',
            'product_id': self.base.id, 'fixed_price': 250.0,
        })

        result = partner._get_partner_tint_rule(self.base, self.color)

        self.assertEqual(
            (result['type'], result['origin_type'], result['origin_label'], result['price'],
             result['rule'], result['scope']),
            ('base_fixed_price', 'base_fixed_price', 'Precio fijo base', 250.0, rule, 'base'))

    def test_tint_rule_base_discounts(self):
        """Producto, línea y esquema de la base llegan con su % sin ajustar y ``scope`` 'base'."""
        scheme = self.env['tint.schema'].create({'name': 'Esquema Resolución ACE'})
        line = self.env['lines.product'].create({'name': 'Línea Resolución ACE', 'scheme': scheme.id})
        self.base.product_tmpl_id.lines_product_id = line
        cases = [
            ({'applied_on': '0_product', 'product_id': self.base.id}, 'product'),
            ({'applied_on': '1_line', 'line_id': line.id}, 'line'),
            ({'applied_on': '2_scheme', 'scheme_id': scheme.id}, 'scheme'),
        ]
        for values, origin_type in cases:
            with self.subTest(origin_type=origin_type):
                partner = self._partner(f'Cliente Base {origin_type} ACE')
                rule = self.Rule.create(dict(
                    values, partner_id=partner.id, rule_type='discount', discount=10.0))

                result = partner._get_partner_tint_rule(self.base, self.color)

                self.assertEqual(
                    (result['type'], result['origin_type'], result['discount'], result['rule'],
                     result['scope']),
                    ('discount', origin_type, 10.0, rule, 'base'))

    def test_tint_rule_global_discount(self):
        partner = self._partner('Cliente Global ACE')
        partner.discount = 0.1

        result = partner._get_partner_tint_rule(self.base, self.color)

        self.assertEqual(
            (result['type'], result['origin_type'], result['discount'], result['scope']),
            ('discount', 'global', 10.0, 'order'))

    def test_tint_rule_none_without_agreement(self):
        partner = self._partner('Cliente Sin Acuerdo ACE')

        result = partner._get_partner_tint_rule(self.base, self.color)

        self.assertEqual(
            (result['type'], result['origin_type'], result['rule'], result['scope']),
            ('none', 'none', False, False))

    def test_tint_rule_without_color_takes_base_agreement(self):
        partner = self._partner('Cliente Color Desconocido ACE')
        self._tint_rule(partner, discount=5.0)
        rule = self.Rule.create({
            'partner_id': partner.id, 'applied_on': '0_product', 'rule_type': 'discount',
            'product_id': self.base.id, 'discount': 10.0,
        })

        result = partner._get_partner_tint_rule(self.base, self.env['tint.color'])

        self.assertEqual((result['rule'], result['scope']), (rule, 'base'))

    def test_tint_rule_none_for_other_color_or_base(self):
        partner = self._partner('Cliente Otro Color ACE')
        self._tint_rule(partner, discount=10.0)

        self.assertEqual(partner._get_partner_tint_rule(self.base, self.other_color)['type'], 'none')
        self.assertEqual(partner._get_partner_tint_rule(self.white_base, self.color)['type'], 'none')
        self.assertEqual(partner._get_partner_tint_rule(self.base, self.env['tint.color'])['type'], 'none')

    def test_color_loaded_in_pos(self):
        partner = self._partner('Cliente Caja ACE')
        rule = self._tint_rule(partner)
        config = self.env['pos.config'].search([], limit=1)
        fields = self.Rule._load_pos_data_fields(config)
        self.assertIn('tint_color_id', fields)
        self.assertEqual(rule.read(fields)[0]['tint_color_id'][0], self.color.id)

    # --- Fusión de contactos ---------------------------------------------

    def _merge(self, partners, dst_partner):
        self.env['base.partner.merge.automatic.wizard']._merge(partners.ids, dst_partner)
        self.env.invalidate_all()

    def test_merge_keeps_other_color_and_discards_same_color(self):
        partner_a = self._partner('Cliente A ACE')
        partner_b = self._partner('Cliente B ACE')
        self._tint_rule(partner_a, discount=5.0)
        rule_a_other = self._tint_rule(partner_a, color=self.other_color, discount=7.0)
        rule_b = self._tint_rule(partner_b, discount=20.0)

        self._merge(partner_a | partner_b, partner_b)

        self.assertFalse(partner_a.exists())
        self.assertEqual(partner_b.discount_rule_ids, rule_b | rule_a_other)
        self.assertEqual(rule_b.discount, 20.0)

    def test_merge_keeps_base_without_color_and_with_color(self):
        partner_a = self._partner('Cliente C ACE')
        partner_b = self._partner('Cliente D ACE')
        product_rule_a = self.Rule.create({
            'partner_id': partner_a.id, 'applied_on': '0_product', 'rule_type': 'discount',
            'product_id': self.base.id, 'discount': 3.0,
        })
        tint_rule_b = self._tint_rule(partner_b, discount=12.0)

        self._merge(partner_a | partner_b, partner_b)

        self.assertEqual(partner_b.discount_rule_ids, product_rule_a | tint_rule_b)

    def test_merge_discards_same_base_without_color(self):
        partner_a = self._partner('Cliente E ACE')
        partner_b = self._partner('Cliente F ACE')
        self.Rule.create({
            'partner_id': partner_a.id, 'applied_on': '0_product', 'rule_type': 'discount',
            'product_id': self.base.id, 'discount': 3.0,
        })
        tint_rule_a = self._tint_rule(partner_a, discount=12.0)
        product_rule_b = self.Rule.create({
            'partner_id': partner_b.id, 'applied_on': '0_product', 'rule_type': 'discount',
            'product_id': self.base.id, 'discount': 8.0,
        })

        self._merge(partner_a | partner_b, partner_b)

        self.assertEqual(partner_b.discount_rule_ids, product_rule_b | tint_rule_a)
        self.assertEqual(product_rule_b.discount, 8.0)
