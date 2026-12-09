from odoo.tests.common import TransactionCase, tagged


@tagged('post_install', '-at_install')
class TestFieldLabels(TransactionCase):
    def test_module_fields_have_unique_labels(self):
        """Odoo advierte al cargar el registro si dos campos de un modelo comparten etiqueta."""
        duplicates = []
        for model_name in self.registry:
            model = self.env[model_name]
            by_label = {}
            for field in model._fields.values():
                other = by_label.setdefault(field.string, field)
                if other is not field and 'entintados_pdv' in (field._module, other._module):
                    duplicates.append(f'{model_name}: {other.name}, {field.name} -> {field.string}')
        self.assertFalse(duplicates, '\n'.join(duplicates))
