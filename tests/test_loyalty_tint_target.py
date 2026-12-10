# -*- coding: utf-8 -*-

from odoo import Command
from odoo.exceptions import ValidationError
from odoo.tests import Form
from odoo.tests.common import TransactionCase, tagged


@tagged('post_install', '-at_install')
class TestLoyaltyTintTarget(TransactionCase):
    """Reglas y recompensas de promoción con objetivo «Entintado»: producto base y color
    opcionales, sin filtros nativos y sin efecto en el flujo nativo de lealtad."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.scheme = cls.env['tint.schema'].create({'name': 'Esquema Promo TT'})
        cls.line = cls.env['lines.product'].create({'name': 'Vinílica TT', 'scheme': cls.scheme.id})
        cls.gallon = cls.env.ref('entintados_pdv.tint_size_gallon')
        cls.deep = cls.env.ref('entintados_pdv.tint_base_type_d')
        cls.white = cls.env.ref('entintados_pdv.tint_base_type_w')
        cls.gallery = cls.env['tint.gallery'].create({'name': 'Galería TT', 'code': 'GTT'})
        cls.color = cls.env['tint.color'].create({'name': 'Aguamarina TT', 'code': 'AG-TT', 'gallery_id': cls.gallery.id})
        cls.base = cls.env['product.template'].create({
            'name': 'Base Deep Galón TT', 'default_code': 'TT-BASE-DG', 'tint_role': 'base',
            'tint_base_type_id': cls.deep.id, 'tint_size_id': cls.gallon.id,
            'lines_product_id': cls.line.id, 'list_price': 240.0, 'is_storable': True,
        }).product_variant_id
        cls.white_base = cls.env['product.template'].create({
            'name': 'Base Blanca Galón TT', 'default_code': 'TT-BASE-WG', 'tint_role': 'base',
            'tint_base_type_id': cls.white.id, 'tint_size_id': cls.gallon.id,
            'lines_product_id': cls.line.id, 'list_price': 240.0, 'is_storable': True,
        }).product_variant_id
        cls.plain_product = cls.env['product.template'].create({
            'name': 'Brocha TT', 'default_code': 'TT-BROCHA', 'list_price': 50.0,
        }).product_variant_id
        cls.env['tint.color.formula'].create({
            'color_id': cls.color.id, 'base_type_id': cls.deep.id, 'size_id': cls.gallon.id,
        })

    def _program(self, program_type='promotion', rule=None, reward=None):
        return self.env['loyalty.program'].create({
            'name': 'Promo TT',
            'program_type': program_type,
            'trigger': 'auto',
            'applies_on': 'current',
            'rule_ids': [Command.clear(), Command.create({
                'reward_point_mode': 'order', 'reward_point_amount': 1, **(rule or {}),
            })],
            'reward_ids': [Command.clear(), Command.create({
                'reward_type': 'discount', 'discount_mode': 'percent', 'discount': 10.0,
                'discount_applicability': 'specific', 'required_points': 1, **(reward or {}),
            })],
        })

    def test_tint_reward_and_rule_without_base_or_color(self):
        for values in ({}, {'tint_base_product_id': self.base.id}, {'tint_color_id': self.color.id},
                       {'tint_base_product_id': self.base.id, 'tint_color_id': self.color.id}):
            program = self._program(rule={'tint_target': True, **values}, reward={'tint_target': True, **values})
            self.assertTrue(program.reward_ids.tint_target)
            self.assertTrue(program.rule_ids.tint_target)

    def test_invalid_base_or_color_is_rejected(self):
        with self.assertRaises(ValidationError):
            self._program(reward={'tint_target': True, 'tint_base_product_id': self.plain_product.id})
        with self.assertRaises(ValidationError):
            self._program(rule={'tint_target': True, 'tint_base_product_id': self.white_base.id,
                                'tint_color_id': self.color.id})
        inactive = self.env['tint.color'].create({'name': 'Sin fórmula TT', 'code': 'SF-TT', 'gallery_id': self.gallery.id})
        with self.assertRaises(ValidationError):
            self._program(reward={'tint_target': True, 'tint_color_id': inactive.id})

    def test_only_promotion_programs_and_line_promotions(self):
        with self.assertRaises(ValidationError):
            self._program(program_type='coupons', rule={'tint_target': True})
        with self.assertRaises(ValidationError):
            self._program(reward={'tint_target': True, 'discount_mode': 'per_order'})
        with self.assertRaises(ValidationError):
            self._program(reward={'tint_target': True, 'discount_max_amount': 50.0})

    def test_tint_target_clears_native_filters(self):
        program = self._program(
            rule={'product_ids': [Command.set(self.base.ids)]},
            reward={'lines_product_id': self.line.id},
        )
        reward, rule = program.reward_ids, program.rule_ids
        self.assertEqual(reward.scheme_id, self.scheme)
        reward.write({'tint_target': True, 'tint_base_product_id': self.base.id})
        self.assertFalse(reward.lines_product_id)
        self.assertFalse(reward.scheme_id)
        self.assertFalse(reward.discount_product_ids)
        self.assertEqual(reward.discount_product_domain, '[]')
        rule.write({'tint_target': True})
        self.assertFalse(rule.product_ids)

        reward.write({'tint_target': False})
        self.assertFalse(reward.tint_base_product_id)

    def test_form_checkbox_clears_filters(self):
        program = self._program(reward={'discount_product_ids': [Command.set(self.base.ids)]})
        with Form(program.reward_ids) as form:
            form.tint_target = True
            self.assertFalse(form.discount_product_ids)
            form.tint_base_product_id = self.base
            form.tint_color_id = self.color
            form.tint_base_product_id = self.white_base
            self.assertFalse(form.tint_color_id)
            form.tint_target = False
            self.assertFalse(form.tint_base_product_id)

    def test_labels(self):
        program = self._program(
            rule={'tint_target': True, 'tint_base_product_id': self.base.id, 'tint_color_id': self.color.id},
            reward={'tint_target': True, 'tint_base_product_id': self.base.id, 'tint_color_id': self.color.id},
        )
        expected = 'Entintado: %s + %s' % (self.base.display_name, self.color.display_name)
        self.assertEqual(program.reward_ids.reward_target_label, expected)
        self.assertEqual(program.reward_ids.description, '10%% en %s' % expected)
        self.assertEqual(program.rule_ids.tint_target_label, expected)
        program.reward_ids.write({'tint_base_product_id': False})
        self.assertEqual(program.reward_ids.reward_target_label, 'Entintado: %s' % self.color.display_name)
        program.reward_ids.write({'tint_color_id': False})
        self.assertEqual(program.reward_ids.reward_target_label, 'Entintado: Todos')

    def test_native_flow_reaches_no_product(self):
        program = self._program(rule={'tint_target': True}, reward={'tint_target': True})
        self.assertFalse(program.reward_ids.all_discount_product_ids)
        self.assertFalse(program.rule_ids.any_product)
        self.assertFalse(program.rule_ids.valid_product_ids)
        products = self.base | self.plain_product
        self.assertFalse(program._get_valid_products(products)[program.rule_ids])

    def test_matches_tint(self):
        program = self._program(reward={'tint_target': True, 'tint_color_id': self.color.id})
        reward = program.reward_ids
        self.assertTrue(reward._matches_tint(self.base, self.color))
        self.assertTrue(reward._matches_tint(self.white_base, self.color))
        self.assertFalse(reward._matches_tint(self.base, self.env['tint.color']))
        reward.write({'tint_color_id': False, 'tint_base_product_id': self.base.id})
        self.assertTrue(reward._matches_tint(self.base, self.env['tint.color']))
        self.assertFalse(reward._matches_tint(self.white_base, self.color))
        self.assertFalse(reward._matches_tint(self.env['product.product'], self.color))
