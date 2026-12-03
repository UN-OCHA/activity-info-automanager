from copy import deepcopy
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, patch

from activity_info_api_client.models.form_schema import FormSchema

from activity_manager.schema_change import _as_form_schema, compare_schemas
from test.execution_fixtures import execute_schema_fixture
from test.test_add_field import schema


def with_default(value, field_type='reference', form_id='people'):
    result = schema()
    result['elements'].append({
        'id': 'defaultfield', 'code': 'DEFAULT', 'label': 'Default', 'required': False,
        'type': field_type, 'defaultValue': value,
        'typeParameters': {'values': [{'id': 'yesId', 'label': 'Yes'}, {'id': 'noId', 'label': 'No'}]}
        if field_type == 'enumerated' else {'range': [{'formId': form_id}]},
    })
    return result


class DefaultComparisonTests(unittest.TestCase):
    def test_disabled_translation_configs_match_but_incomplete_configs_are_invalid(self):
        baseline = schema()
        expected = _as_form_schema(baseline, 'expected')
        for config in (None, {}, {'fieldId': 'target', 'languages': ['fr']}):
            candidate = deepcopy(baseline)
            candidate['elements'][0]['typeParameters'] = {'translationConfig': config}
            observed = _as_form_schema(candidate, 'observed')
            comparison = compare_schemas(expected, observed)
            self.assertEqual(comparison.matches, not config, comparison.summary)
        for config in ({'languages': ['fr']}, {'fieldId': 'target', 'languages': []}):
            candidate['elements'][0]['typeParameters'] = {'translationConfig': config}
            with self.assertRaisesRegex(ValueError, 'form schema is invalid'):
                _as_form_schema(candidate, 'observed')

    def test_empty_lookup_configs_match_missing_and_null(self):
        expected = with_default(None)
        params = expected['elements'][-1]['typeParameters']
        params['lookupConfigs'] = []
        for lookup in ({}, {'lookupConfigs': None},
                       {'lookupConfigs': [{'id': 'lookup', 'lookupLabel': 'Value', 'formula': '_id'}]}):
            actual = deepcopy(expected)
            actual['elements'][-1]['typeParameters'] = {'range': params['range'], **lookup}
            for left, right in ((expected, actual), (actual, expected)):
                comparison = compare_schemas(_as_form_schema(left, 'expected'), _as_form_schema(right, 'observed'))
                self.assertEqual(comparison.matches, not lookup.get('lookupConfigs'), comparison.summary)

    def test_blank_optional_text_and_formula_match_missing_and_null(self):
        for name, nested in (('description', False), ('validationMessage', False),
                             ('defaultValueFormula', False), ('inputMask', True)):
            with self.subTest(name=name):
                def with_property(value):
                    result = schema()
                    field = result['elements'][0]
                    container = field.setdefault('typeParameters', {}) if nested else field
                    container[name] = value
                    return FormSchema.from_dict(result)

                blank = with_property('  ')
                self.assertTrue(compare_schemas(blank, with_property(None)).matches)
                self.assertTrue(compare_schemas(blank, FormSchema.from_dict(schema())).matches)
                self.assertFalse(compare_schemas(blank, with_property('nonblank')).matches)

    def test_reference_defaults_ignore_stale_prefixes_but_compare_record_ids(self):
        expected = FormSchema.from_dict(with_default(['old:first', 'people:second'], 'multiselectreference'))
        for actual, matches in ((['people:first', 'other:second'], True),
                                (['people:second', 'people:first'], False)):
            comparison = compare_schemas(expected, FormSchema.from_dict(with_default(actual, 'multiselectreference')))
            self.assertEqual(comparison.matches, matches, comparison.summary)

    def test_empty_defaults_match_unset_and_formulas_preserve_meaning(self):
        expected = schema()
        expected['elements'][0].update(defaultValue='', validationCondition='(1 + 2 * 3) == 7')
        for default in (None, [], {}, '  '):
            actual = deepcopy(expected)
            actual['elements'][0].update(defaultValue=default, validationCondition='1+((2*3))==7')
            self.assertTrue(compare_schemas(FormSchema.from_dict(expected), FormSchema.from_dict(actual)).matches)
        actual['elements'][0]['validationCondition'] = '(1+2)*3==7'
        self.assertFalse(compare_schemas(FormSchema.from_dict(expected), FormSchema.from_dict(actual)).matches)
        actual['elements'][0]['validationCondition'] = expected['elements'][0]['validationCondition']
        del actual['elements'][0]['defaultValue']
        self.assertTrue(compare_schemas(FormSchema.from_dict(expected), FormSchema.from_dict(actual)).matches)
        actual['elements'][0]['defaultValue'] = 'text'
        self.assertFalse(compare_schemas(FormSchema.from_dict(expected), FormSchema.from_dict(actual)).matches)

    def test_true_default_flags_match_missing_and_null(self):
        explicit = schema()
        explicit['elements'][0].update(type='geopoint', dataEntryVisible=True, tableVisible=True,
                                       typeParameters={'manualEntryAllowed': True})
        for unset in ({}, {'dataEntryVisible': None, 'tableVisible': None,
                           'typeParameters': {'manualEntryAllowed': None}}):
            actual = deepcopy(explicit)
            for key in ('dataEntryVisible', 'tableVisible', 'typeParameters'):
                del actual['elements'][0][key]
            actual['elements'][0].update(unset)
            for expected, observed in ((explicit, actual), (actual, explicit)):
                comparison = compare_schemas(FormSchema.from_dict(expected), FormSchema.from_dict(observed))
                self.assertTrue(comparison.matches, comparison.summary)
        actual['elements'][0]['typeParameters']['manualEntryAllowed'] = False
        self.assertFalse(compare_schemas(FormSchema.from_dict(explicit), FormSchema.from_dict(actual)).matches)

    def test_only_known_false_default_flags_match_unset_values(self):
        for flags, match in (
            ({'key': False, 'required': False, 'readOnly': False, 'unique': False,
              'typeParameters': {'barcode': False}}, True),
            ({'dataEntryVisible': False}, False),
            ({'tableVisible': False}, False),
            ({'typeParameters': {'manualEntryAllowed': False}}, False),
            ({'typeParameters': {'key': False}}, False),
            ({'unknownFlag': False}, False),
        ):
            with self.subTest(flags=flags):
                unset = schema()
                for name in flags:
                    if name == 'required':
                        unset['elements'][0][name] = None
                    else:
                        unset['elements'][0].pop(name, None)
                explicit = deepcopy(unset)
                explicit['elements'][0].update(flags)
                for expected, actual in ((unset, explicit), (explicit, unset)):
                    comparison = compare_schemas(FormSchema.from_dict(expected), FormSchema.from_dict(actual))
                    self.assertEqual(comparison.matches, match, comparison.summary)

    def test_empty_conditions_match_missing_and_null(self):
        for name in ('relevanceCondition', 'requiredCondition', 'validationCondition'):
            with self.subTest(name=name):
                expected = schema()
                expected['elements'][0][name] = ''
                actual = deepcopy(expected)
                del actual['elements'][0][name]
                for condition in ({}, {name: None}, {name: '  '}):
                    variant = deepcopy(actual)
                    variant['elements'][0].update(condition)
                    self.assertTrue(compare_schemas(FormSchema.from_dict(expected), FormSchema.from_dict(variant)).matches)
                actual['elements'][0][name] = 'TRUE'
                comparison = compare_schemas(FormSchema.from_dict(expected), FormSchema.from_dict(actual))
                self.assertFalse(comparison.matches)
                self.assertIn(name, comparison.summary)

    def test_enumerated_scalar_and_array_labels_match_ids_without_mutation(self):
        for ids, labels in [('yesId', 'Yes'), (['yesId', 'noId'], ['Yes', 'No'])]:
            expected, actual = with_default(ids, 'enumerated'), with_default(labels, 'enumerated')
            before = deepcopy(actual)
            comparison = compare_schemas(FormSchema.from_dict(expected), FormSchema.from_dict(actual))
            self.assertTrue(comparison.matches, comparison.summary)
            self.assertEqual(actual, before)
        wrong_order = with_default(['No', 'Yes'], 'enumerated')
        self.assertFalse(compare_schemas(FormSchema.from_dict(expected), FormSchema.from_dict(wrong_order)).matches)

    def test_reference_aliases_are_scoped_typed_and_only_equate_resolved_ids(self):
        aliases = {('people', 'str', 'Alice'): 'people:first', ('people', 'int', '12'): 'people:number'}
        canonical = FormSchema.from_dict(with_default('people:first'))
        self.assertTrue(compare_schemas(canonical, FormSchema.from_dict(with_default('Alice')),
                                        reference_defaults=aliases).matches)
        for value, form_id in [('people:second', 'people'), ('Unknown', 'people'), ('Alice', 'other')]:
            self.assertFalse(compare_schemas(canonical, FormSchema.from_dict(with_default(value, form_id=form_id)),
                                             reference_defaults=aliases).matches)
        numeric = FormSchema.from_dict(with_default('people:number'))
        self.assertFalse(compare_schemas(numeric, FormSchema.from_dict(with_default('12')),
                                         reference_defaults=aliases).matches)
        self.assertFalse(compare_schemas(canonical, FormSchema.from_dict(with_default('Alice'))).matches)


class ExecutionDefaultComparisonTests(unittest.IsolatedAsyncioTestCase):
    def service(self, reads, rows):
        return SimpleNamespace(get_form_schema=AsyncMock(side_effect=[reads[0], *reads]),
            get_form_tree=AsyncMock(return_value={'people': {'recordLabelFieldId': 'name', 'elements': []}}),
            query_rows=AsyncMock(return_value=rows), put_form_schema=AsyncMock())

    async def test_label_only_change_skips_put_and_id_allocation(self):
        loaded = with_default('people:first')
        target = with_default('Alice')
        service = self.service([loaded], [{'_id': 'first'}, {'_id': 'second'}])
        with patch('activity_manager.schema_identity.secrets.token_hex') as allocate:
            outcome = await execute_schema_fixture(service, 'form1', loaded, target, AsyncMock())
        self.assertEqual(outcome.status, 'success', outcome.messages)
        service.put_form_schema.assert_not_awaited()
        service.query_rows.assert_awaited_once()
        allocate.assert_not_called()

    async def test_stale_check_ignores_default_representation(self):
        loaded, latest = with_default('Alice'), with_default('people:first')
        service = self.service([latest], [{'_id': 'first'}])
        outcome = await execute_schema_fixture(service, 'form1', loaded, latest, AsyncMock())
        self.assertEqual(outcome.status, 'success', outcome.messages)
        service.query_rows.assert_awaited_once()

    async def test_verification_accepts_label_response_for_written_id(self):
        loaded = with_default('people:old')
        target, actual = with_default('Alice'), with_default('Alice')
        service = self.service([loaded, actual], [{'_id': 'first'}])
        outcome = await execute_schema_fixture(service, 'form1', loaded, target, AsyncMock())
        self.assertEqual(outcome.status, 'success', outcome.messages)
        written = service.put_form_schema.await_args.args[1]
        self.assertEqual(written['elements'][-1]['defaultValue'], 'people:first')
        service.query_rows.assert_awaited_once()

    async def test_enum_label_only_change_is_unchanged(self):
        loaded, target = with_default('yesId', 'enumerated'), with_default('Yes', 'enumerated')
        service = self.service([loaded], [])
        outcome = await execute_schema_fixture(service, 'form1', loaded, target, AsyncMock())
        self.assertEqual(outcome.status, 'success', outcome.messages)
        service.query_rows.assert_not_awaited()
        service.put_form_schema.assert_not_awaited()

    async def test_no_match_stops_before_put(self):
        loaded = with_default('people:old')
        service = self.service([loaded, with_default('Alice')], [])
        outcome = await execute_schema_fixture(service, 'form1', loaded, with_default('Alice'), AsyncMock())
        self.assertEqual(outcome.status, 'preparation_failed', outcome.messages)
        service.put_form_schema.assert_not_awaited()
        service.query_rows.assert_awaited_once()

    async def test_query_failure_stops_before_put(self):
        loaded = with_default('people:old')
        service = self.service([loaded], [])
        service.query_rows.side_effect = ValueError('HTTP 403')
        outcome = await execute_schema_fixture(service, 'form1', loaded, with_default('Alice'), AsyncMock())
        self.assertEqual(outcome.status, 'preparation_failed', outcome.messages)
        service.put_form_schema.assert_not_awaited()

    async def test_numeric_multiple_reference_defaults_match_ids(self):
        loaded = with_default(['people:number', 'people:existing'], 'multiselectreference')
        target = with_default([123, 'people:existing'], 'multiselectreference')
        service = self.service([loaded], [{'_id': 'number'}])
        outcome = await execute_schema_fixture(service, 'form1', loaded, target, AsyncMock())
        self.assertEqual(outcome.status, 'success', outcome.messages)
        service.put_form_schema.assert_not_awaited()
        service.query_rows.assert_awaited_once()

    async def test_divergent_reference_label_outcome_blocks_recovery_without_queries(self):
        loaded, target = with_default('people:original'), with_default('Alice')
        partial, restored = with_default('Alice'), with_default('Original')
        partial['description'] = 'Unexpected change'
        service = self.service([loaded, partial, restored], [])

        async def query(body):
            return [{'_id': 'first' if body['filter'] == 'name == "Alice"' else 'original'}]

        service.query_rows.side_effect = query
        outcome = await execute_schema_fixture(
            service, 'form1', loaded, target, AsyncMock(return_value='rollback'))
        self.assertEqual(outcome.status, 'recovery_blocked', outcome.messages)
        self.assertEqual(service.put_form_schema.await_count, 1)
        self.assertEqual(service.query_rows.await_count, 1)
