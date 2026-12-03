from unittest import IsolatedAsyncioTestCase
from unittest.mock import AsyncMock

from nicegui import ui
from nicegui.client import Client
from activity_info_api_client.models.query_rows_request import QueryRowsRequest

from activity_manager.applier import Applier
from activity_manager.command_creator import CommandCreatorRenderer
from activity_manager.command_parser import parse_command_text
from activity_manager.commands.set_variable import SET_VARIABLE, query_variable
from activity_manager.commands.with_variable import WITH_VARIABLE
from test.test_multi_form import MemoryService, form


LOOKUP = 'WithVariable(method="data lookup", referencedForm="Settings", returnFormula="CODE")'


class WithVariableTests(IsolatedAsyncioTestCase):
    async def evaluate(self, text, rows, schemas=(), initial=None, service=None):
        lookup = rows if isinstance(rows, AsyncMock) else AsyncMock(return_value=rows)
        engine = Applier(initial, parse_command_text(text), initial_database_id='db',
                         form_service=service or MemoryService(schemas), lookup_variable=lookup)
        await engine.evaluate()
        return engine, lookup

    def assert_statuses(self, engine, *statuses):
        self.assertEqual([execution.status for execution in engine.executions], list(statuses),
                         [execution.message for execution in engine.executions])

    async def test_branch_bindings_order_reset_and_staged_changes(self):
        initial = form('f', 'Form')
        engine, lookup = await self.evaluate(f'''
SetVariable(name="local", method="literal", value="parent")
{LOOKUP}
SetVariable(name="local", method="literal", value="${{item.id}}")
AddField(fieldCode="${{item.value}}_${{item.index}}", label="${{vars.local}}")
WithVariable()
AddField(fieldCode="OUTSIDE", label="${{vars.local}}")
''', [{'_id': 'r1', 'value': 'BASE'}, {'_id': 'r2', 'value': 'BASE'}], initial=initial)
        self.assert_statuses(engine, *(['applied'] * 6))
        self.assertEqual([(field['code'], field['label']) for field in engine.workspace.active_schema['elements']],
                         [('BASE_1', 'r1'), ('BASE_2', 'r2'), ('OUTSIDE', 'parent')])
        self.assertEqual(len(engine.candidate_plan.actions), 1)
        self.assertEqual(len(engine.executions[3].iterations), 2)
        lookup.assert_awaited_once()

    async def test_lookup_inside_form_pattern_and_clear_back_to_forms(self):
        async def rows(command, schema):
            self.assertEqual(command.filter, f'FORM == "{schema["label"]}"')
            return [{'_id': schema['id'], 'value': 'BASE'}] if schema['label'] == 'First' else []

        engine, lookup = await self.evaluate('''
WithForm(formPattern="First|Second")
WithVariable(method="data lookup", referencedForm="Settings",
             filter='FORM == "${form.name}"', returnFormula="CODE")
AddModifyField(fieldCode="${item.value}_A", fieldType="FREE_TEXT", label="${item.id}")
WithVariable()
AddField(fieldCode="AFTER", label="${form.name}")
''', AsyncMock(side_effect=rows), [form('f', 'First'), form('s', 'Second')])
        self.assert_statuses(engine, 'applied', 'warning', 'applied', 'applied', 'applied')
        self.assertEqual(lookup.await_count, 2)
        self.assertEqual([field['code'] for field in engine.workspace.latest['f']['elements']], ['BASE_A', 'AFTER'])
        self.assertEqual([field['code'] for field in engine.workspace.latest['s']['elements']], ['AFTER'])

    async def test_form_patterns_inside_item_scope_and_replacement_discards_descendants(self):
        initial, one, two = form('i', 'Initial'), form('f', 'First'), form('s', 'Second')
        engine, lookup = await self.evaluate(f'''
{LOOKUP}
WithForm(formPattern="${{item.value}}")
AddField(fieldCode="BEFORE", label="${{item.id}}")
{LOOKUP}
AddField(fieldCode="${{item.value}}", label="${{item.index}}")
WithVariable()
''', AsyncMock(side_effect=[
            [{'_id': 'r1', 'value': 'First'}, {'_id': 'r2', 'value': 'Second'}],
            [{'_id': 'r3', 'value': 'REPLACED'}],
        ]), [initial, one, two], initial)
        self.assert_statuses(engine, *(['applied'] * 6))
        self.assertEqual([call.args[1]['id'] for call in lookup.await_args_list], ['i', 'i'])
        self.assertEqual([field['code'] for field in engine.workspace.active_schema['elements']], ['REPLACED'])
        self.assertEqual(engine.workspace.latest['f']['elements'][0]['label'], 'r1')
        self.assertEqual(engine.workspace.latest['s']['elements'][0]['label'], 'r2')

    async def test_database_can_be_inside_item_scope(self):
        one, two = form('f', 'Target'), form('s', 'Target', 'remote')
        service = MemoryService([one, two])
        engine, _ = await self.evaluate(f'''
{LOOKUP}
WithDatabase(databasePattern="${{item.value}}")
WithForm(form="Target")
AddField(fieldCode="NEW", label="${{item.id}}-${{database.name}}")
WithVariable()
''', [{'_id': 'r1', 'value': 'Local'}, {'_id': 'r2', 'value': 'Remote'}], service=service)
        self.assert_statuses(engine, *(['applied'] * 5))
        self.assertEqual(engine.active_database_ids, ('db',))
        self.assertEqual(engine.active_form_schemas, ())
        self.assertEqual(engine.workspace.latest['f']['elements'][0]['label'], 'r1-Local')
        self.assertEqual(engine.workspace.latest['s']['elements'][0]['label'], 'r2-Remote')

    async def test_replacing_form_above_item_ends_item_scope(self):
        one, two = form('f', 'First'), form('s', 'Second')
        engine, _ = await self.evaluate(f'''
WithForm(form="First")
{LOOKUP}
WithForm(form="Second")
AddField(fieldCode="ONCE", label="Once")
''', [{'_id': 'r1', 'value': 'A'}, {'_id': 'r2', 'value': 'B'}], [one, two])
        self.assert_statuses(engine, *(['applied'] * 4))
        self.assertEqual(engine.workspace.active_schema['id'], 's')
        self.assertEqual(len(engine.workspace.active_schema['elements']), 1)

    async def test_database_above_item_and_field_pattern_below_it(self):
        schema = form('f', 'First', elements=[
            {'id': 'a', 'code': 'A_ONE', 'type': 'FREE_TEXT', 'label': 'One'},
            {'id': 'b', 'code': 'B_ONE', 'type': 'FREE_TEXT', 'label': 'Two'},
        ])
        engine, _ = await self.evaluate(f'''
WithDatabase(databasePattern="Local")
{LOOKUP}
WithForm(form="First")
ModifyField(fieldPattern="${{item.value}}_.*", fieldType="FREE_TEXT", fieldVariant="text", label="${{item.id}}")
WithDatabase(database="Local")
WithForm(form="First")
AddField(fieldCode="AFTER", label="After")
''', [{'_id': 'r1', 'value': 'A'}, {'_id': 'r2', 'value': 'B'}], [schema])
        self.assert_statuses(engine, *(['applied'] * 7))
        self.assertEqual([field['label'] for field in engine.workspace.active_schema['elements']],
                         ['r1', 'r2', 'After'])
        self.assertEqual(len(engine.executions[3].iterations), 2)

    async def test_invalid_lookup_stops_and_empty_top_level_can_reset(self):
        initial = form('f', 'Form')
        text = f'{LOOKUP}\nAddField(fieldCode="SKIP", label="Skip")\nWithVariable()\nAddField(fieldCode="ONCE", label="Once")'
        engine, _ = await self.evaluate(text, [], initial=initial)
        self.assert_statuses(engine, 'warning', 'warning', 'applied', 'applied')
        self.assertEqual([field['code'] for field in engine.workspace.active_schema['elements']], ['ONCE'])
        engine, _ = await self.evaluate(text, [{'value': 'A'}], initial=initial)
        self.assert_statuses(engine, 'error', 'not_executed', 'not_executed', 'not_executed')
        self.assertIn('record ID', engine.executions[0].message)

    async def test_record_id_column_and_optional_filter(self):
        service = AsyncMock()
        service.get_form_names.return_value = {'s': 'Settings'}
        command, = parse_command_text(LOOKUP)
        await query_variable(service, command, {'databaseId': 'db'})
        service.query_rows.assert_awaited_once_with({
            'rowSources': [{'rootFormId': 's'}],
            'columns': [{'id': 'value', 'formula': 'CODE'}, {'id': '_id', 'formula': '_id'}],
        })
        reset, = parse_command_text('WithVariable()')
        self.assertEqual(reset.to_syntax(), 'WithVariable()')
        self.assertIsNone(reset.method)

    async def test_large_lookup_reuses_preview_and_keeps_each_forms_selected_tab(self):
        schemas = [form('f', 'First'), form('s', 'Second')]
        rows = [{'_id': f'r{i}', 'value': f'CODE{i}'} for i in range(128)]
        lookup = AsyncMock(side_effect=[[{'value': 'First'}, {'value': 'Second'}], rows, rows])
        engine, _ = await self.evaluate('''
SetVariable(name="forms", method="data lookup", mode="unique",
            referencedForm="0.3.3", returnFormula="DFORM.SYSNAME")
WithForm(formPattern="(?:${vars.forms})")
WithVariable(method="data lookup", referencedForm="0.3.3",
             filter='DFORM.SYSNAME == "${form.name}"',
             returnFormula="REFCODE", sortFormula="REFCODE")
''', lookup, schemas)
        self.assert_statuses(engine, 'applied', 'applied', 'applied')
        leaves = engine.executions[-1].iterations
        self.assertEqual(len(leaves), 256)
        for start, form_id in ((0, 'f'), (128, 's')):
            parent_leaves = leaves[start:start + 128]
            display = parent_leaves[0].display_state
            self.assertEqual(display.preferred_key.identity, form_id)
            self.assertTrue(all(leaf.display_state is display for leaf in parent_leaves))
            self.assertTrue(all(leaf.form_snapshots is parent_leaves[0].form_snapshots for leaf in parent_leaves))
            self.assertEqual(parent_leaves[-1].message, 'Item r127: CODE127')

    async def test_creator_adds_lookup_and_reset(self):
        added = []
        with Client(ui.page('/')), ui.column():
            creator = CommandCreatorRenderer((WITH_VARIABLE,), on_add=added.append)
            creator.command_select.set_value('with_variable')
            creator.controls['referenced_form'].set_value('Settings')
            creator.controls['return_formula'].set_value('CODE')
            creator._add_command()
            creator.controls['method'].set_value('clear')
            creator._add_command()
        self.assertEqual([command.to_syntax() for command in added], [LOOKUP, 'WithVariable()'])

    async def test_both_lookups_send_sort_to_generated_client(self):
        set_variable = LOOKUP.replace('WithVariable(', 'SetVariable(name="x", ')
        for syntax in (LOOKUP, set_variable):
            for suffix, direction in (('', 'ASC'), (', sortDirection="desc"', 'DESC')):
                with self.subTest(syntax=syntax, direction=direction):
                    command, = parse_command_text(syntax[:-1] + ', sortFormula="REFCODE"' + suffix + ')')
                    self.assertEqual(parse_command_text(command.to_syntax()), [command])
                    service = AsyncMock()
                    service.get_form_names.return_value = {'s': 'Settings'}
                    await query_variable(service, command, {'databaseId': 'db'})
                    payload = service.query_rows.await_args.args[0]
                    self.assertEqual(QueryRowsRequest.from_dict(payload).to_dict()['sort'],
                                     [{'formula': 'REFCODE', 'dir': direction}])
            for suffix in (', sortDirection="DESC"', ', sortFormula=" "',
                           ', sortFormula="REFCODE", sortDirection="SIDEWAYS"'):
                with self.subTest(syntax=syntax, invalid=suffix), self.assertRaises(ValueError):
                    parse_command_text(syntax[:-1] + suffix + ')')
        with self.assertRaises(ValueError):
            parse_command_text('SetVariable(name="x", method="literal", value="X", sortFormula="REFCODE")')

    async def test_creators_show_direction_when_sort_formula_is_entered(self):
        for definition in (WITH_VARIABLE, SET_VARIABLE):
            with self.subTest(command=definition.key), Client(ui.page('/')), ui.column():
                added = []
                creator = CommandCreatorRenderer((definition,), on_add=added.append)
                creator.command_select.set_value(definition.key)
                if definition is SET_VARIABLE:
                    creator.controls['name'].set_value('x')
                    creator.controls['method'].set_value('data lookup')
                creator.controls['referenced_form'].set_value('Settings')
                creator.controls['return_formula'].set_value('CODE')
                self.assertNotIn('sort_direction', creator.values())
                creator.controls['sort_formula'].set_value('REFCODE')
                self.assertEqual(creator.values()['sort_direction'], 'ASC')
                creator.controls['sort_direction'].set_value('DESC')
                creator._add_command()
                self.assertEqual([(command.sort_formula, command.sort_direction) for command in added],
                                 [('REFCODE', 'DESC')])
