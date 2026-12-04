from odoo import SUPERUSER_ID, api


def migrate(cr, version):
    env = api.Environment(cr, SUPERUSER_ID, {})
    lines = env['sale.order.line']
    last_id = 0
    while tinted := lines.search(
        [('id', '>', last_id), ('tint_snapshot', '!=', False)], order='id', limit=1000,
    ):
        last_id = tinted[-1].id
        env.add_to_compute(lines._fields['margin'], tinted)
        env.add_to_compute(lines._fields['margin_percent'], tinted)
        env.flush_all()
        env.invalidate_all()
