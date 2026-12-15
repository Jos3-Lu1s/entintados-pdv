# -*- coding: utf-8 -*-
"""Texto con el que se muestran un color y un entintado.

Son Python puro, sin dependencias de Odoo. ``colorLabel`` y ``tintLabel`` del Punto de
Venta deben dar el mismo resultado.
"""


def color_label(code, name):
    """``[B0827] AGUAMARINA``; sin código o sin nombre, solo la parte que haya."""
    code = (code or '').strip()
    name = (name or '').strip()
    return ' '.join(filter(None, ['[%s]' % code if code else '', name]))


def tint_label(base_name, color, separator=' '):
    """``Base + [B0827] AGUAMARINA``; sin color, solo la base."""
    return separator.join(filter(None, [base_name, '+ ' + color if color else '']))
