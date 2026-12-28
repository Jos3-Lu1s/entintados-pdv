"""Run credit/advance accounting regressions with transactional rollback."""
import os
import sys
import unittest

from odoo.tools import config
from odoo.modules.registry import Registry


if __name__ == '__main__':
    if len(sys.argv) < 2:
        raise SystemExit('Indica la base de datos como primer argumento.')
    database = sys.argv[1]
    config.parse_config(['-c', '/etc/odoo/odoo.conf', '-d', database, '--no-http'])
    for variable, key in [('HOST', 'db_host'), ('USER', 'db_user'), ('PASSWORD', 'db_password')]:
        if not config[key] and os.environ.get(variable):
            config[key] = os.environ[variable]
    Registry(database)
    from odoo.tests import common
    from odoo.addons.entintados_pdv.tests.test_advance_accounting import TestAdvanceAccounting

    common.get_db_name = lambda: database
    names = [
        'test_customer_advance_only_reduces_debt_when_explicitly_applied',
        'test_unused_advance_does_not_offset_credit_debt_or_financing',
        'test_supplier_advance_does_not_increase_customer_credit',
    ]
    result = unittest.TextTestRunner(verbosity=2).run(unittest.TestSuite(
        TestAdvanceAccounting(name) for name in names))
    raise SystemExit(0 if result.wasSuccessful() else 1)
