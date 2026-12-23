"""Branch numbering and report references; transactional rollback."""
import logging
import sys
from odoo import api, Command, SUPERUSER_ID
from odoo.modules.registry import Registry
from odoo.tools import config

if len(sys.argv) < 2:
    raise SystemExit('Indica la base de datos como primer argumento.')
database = sys.argv[1]
config.parse_config(['-c', '/etc/odoo/odoo.conf', '-d', database, '--no-http'])
logging.getLogger('odoo.tools.translate').setLevel(logging.ERROR)
with Registry(database).cursor() as cr:
    env = api.Environment(cr, SUPERUSER_ID, {})
    company = env['res.company'].create({
        'name': 'Sucursal prueba referencias', 'country_id': env.ref('base.mx').id,
        'currency_id': env.ref('base.MXN').id,
    })
    env['account.chart.template'].try_loading('mx', company=company, install_demo=False)
    env = env(context=dict(env.context, allowed_company_ids=company.ids))
    Order = env['pos.order']
    bank = env['account.journal'].search([('company_id', '=', company.id), ('type', '=', 'bank')], limit=1)
    method = env['pos.payment.method'].create({
        'name': 'Transferencia prueba referencias', 'journal_id': bank.id, 'company_id': company.id})
    pos = env['pos.config'].create({
        'name': 'Caja prueba referencias', 'company_id': company.id, 'cash_control': False,
        'payment_method_ids': [Command.set(method.ids)]})
    session = env['pos.session'].create({'config_id': pos.id})
    session.action_pos_session_open()
    product = env['product.product'].create({'name': 'Producto prueba referencias', 'type': 'service'})
    partner = env['res.partner'].create({
        'name': 'Cliente prueba referencias', 'phone': '5551234567', 'is_customer': True})
    tickets = Order.create([{
        'session_id': session.id, 'partner_id': partner.id, 'amount_tax': 0, 'amount_total': amount,
        'amount_paid': amount, 'amount_return': 0,
        'lines': [Command.create({
            'product_id': product.id, 'full_product_name': product.name, 'qty': 1, 'price_unit': amount,
            'price_subtotal': amount, 'price_subtotal_incl': amount, 'tax_ids': [Command.clear()]})],
        'payment_ids': [Command.create({'payment_method_id': method.id, 'amount': amount})],
    } for amount in (100, 250)])
    for ticket in tickets:
        ticket.action_pos_order_paid()
    assert tickets.mapped('name') == ['PDV-0001', 'PDV-0002']
    existing = Order.search([])
    assert existing and all(order.branch_order_number for order in existing)
    assert len({(o.company_id.id, o.branch_order_number) for o in existing}) == len(existing)
    for order in existing:
        assert order.name == f'PDV-{order.branch_order_number:04d}'
        assert order.company_id == order.session_id.company_id
    maximum = max(existing.filtered(lambda o: o.company_id == session.company_id).mapped('branch_order_number'), default=0)
    first, second = Order.create([
        {'session_id': session.id, 'name': 'Stale client reference',
         'amount_tax': 0, 'amount_total': 0, 'amount_paid': 0, 'amount_return': 0},
        {'session_id': session.id, 'amount_tax': 0, 'amount_total': 0,
         'amount_paid': 0, 'amount_return': 0},
    ])
    assert first.branch_order_number == maximum + 1
    assert second.branch_order_number == maximum + 2
    before = first.name
    first.write({'name': '/', 'branch_order_number': 0})
    assert first.name == before
    assert first.branch_order_number == maximum + 1
    other = env['res.company'].create({'name': 'Sucursal prueba consecutivo'})
    assert Order._next_branch_order_reference(other) == (1, 'PDV-0001')
    assert Order._next_branch_order_reference(other) == (2, 'PDV-0002')
    result = env['report.point_of_sale.report_saledetails'].get_sale_details(session_ids=session.ids)
    rows = [row for group in result['invoice_payment_groups'] for row in group['rows']]
    assert {row['order_reference']: row['amount'] for row in rows} == {'PDV-0001': 100, 'PDV-0002': 250}
    html, _ = env['ir.actions.report']._render_qweb_html('point_of_sale.report_saledetails', session.ids)
    assert b'PDV-0001' in html and b'PDV-0002' in html
    print(f'OK: {len(existing)} referencias; consecutivo por sucursal, continuidad y sincronización; referencia en reporte. Pruebas nuevas revertidas.')
    cr.rollback()
