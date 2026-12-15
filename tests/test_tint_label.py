# -*- coding: utf-8 -*-

from odoo.tests.common import TransactionCase, tagged

from ..utils.tint_label import color_label, tint_label


@tagged('post_install', '-at_install')
class TestTintLabel(TransactionCase):
    """Los mismos casos se prueban para el Punto de Venta en `tint_order.test.js`."""

    def test_labels(self):
        base = '[1261G] GALON DE VINILICA MATE'
        for code, name, color, label in (
            ('B0827', 'AGUAMARINA', '[B0827] AGUAMARINA', base + ' + [B0827] AGUAMARINA'),
            ('B0827', False, '[B0827]', base + ' + [B0827]'),
            (False, 'AGUAMARINA', 'AGUAMARINA', base + ' + AGUAMARINA'),
            (False, False, '', base),
        ):
            self.assertEqual(color_label(code, name), color)
            self.assertEqual(tint_label(base, color), label)
        self.assertEqual(tint_label(base, '[B0827] AGUAMARINA', '\n'), base + '\n+ [B0827] AGUAMARINA')
