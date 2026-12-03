"""Iterate the rows of a variable lookup."""

import json
from dataclasses import dataclass

from ..command_creator import CommandCreatorDefinition, ParameterDefinition as P
from ..command_execution import ExecutionResult
from ..command_parser import parse_literal_parameters
from .models import CommandDefinition
from .set_variable import DATA_LOOKUP, SET_VARIABLE, lookup_filter, lookup_sort, variable_text


@dataclass(frozen=True)
class WithVariableCommand:
    method: str | None = None
    referenced_form: str | None = None
    filter: str | None = None
    return_formula: str | None = None
    sort_formula: str | None = None
    sort_direction: str | None = None

    include_record_id = True

    def __post_init__(self):
        parameters = (self.referenced_form, self.filter, self.return_formula, self.sort_formula, self.sort_direction)
        if self.method is None and all(value is None for value in parameters):
            return
        if not isinstance(self.method, str) or self.method.casefold() != DATA_LOOKUP:
            raise ValueError('WithVariable requires method="data lookup" or no arguments to clear the scope.')
        object.__setattr__(self, 'method', DATA_LOOKUP)
        object.__setattr__(self, 'filter', lookup_filter(self.referenced_form, self.return_formula, self.filter))
        object.__setattr__(self, 'sort_direction', lookup_sort(self.sort_formula, self.sort_direction))

    def to_syntax(self):
        values = {'method': self.method, 'referencedForm': self.referenced_form,
                  'filter': self.filter, 'returnFormula': self.return_formula,
                  'sortFormula': self.sort_formula, 'sortDirection': self.sort_direction}
        args = (f'{key}={json.dumps(value, ensure_ascii=False)}'
                for key, value in values.items() if value is not None)
        return f'WithVariable({", ".join(args)})'

    def execute(self, schema, *, context=None):
        if self.method is None:
            return ExecutionResult(schema, success_message='Variable scope cleared.')
        return ExecutionResult.error(schema, 'WithVariable requires a connected query service.', 'lookup_unavailable')

    @staticmethod
    def bindings(rows):
        if not isinstance(rows, list):
            raise ValueError('WithVariable lookup returned an invalid row response.')
        matches = []
        for index, row in enumerate(rows, 1):
            identity = row.get('_id') if isinstance(row, dict) else None
            if not isinstance(identity, str) or not identity.strip():
                raise ValueError(f'WithVariable match {index} has no valid record ID.')
            try:
                value = variable_text(row.get('value'))
            except ValueError as exc:
                raise ValueError(f'WithVariable record {identity!r}: {exc}') from exc
            matches.append({'item.value': value, 'item.id': identity, 'item.index': index})
        return matches


def parse_with_variable(text, call):
    values = parse_literal_parameters(text, call, 'WithVariable', types={
        'method': str, 'referencedForm': str, 'filter': str, 'returnFormula': str,
        'sortFormula': str, 'sortDirection': str,
    }, required=(), allow_empty={'filter'})
    return WithVariableCommand(method=values.get('method'), referenced_form=values.get('referencedForm'),
                               filter=values.get('filter'), return_formula=values.get('returnFormula'),
                               sort_formula=values.get('sortFormula'), sort_direction=values.get('sortDirection'))


def create_with_variable(values):
    if values['method'] == 'clear':
        return WithVariableCommand()
    return WithVariableCommand(**values)


WITH_VARIABLE = CommandCreatorDefinition(
    key='with_variable', label='With Variable', create_command=create_with_variable,
    parameters=(
        P('method', 'Method', 'select', required=True, options=(DATA_LOOKUP, 'clear'),
          option_labels={DATA_LOOKUP: 'Data lookup', 'clear': 'Clear scope'}, default=DATA_LOOKUP),
        *(parameter for parameter in SET_VARIABLE.parameters
          if parameter.key in ('referenced_form', 'filter', 'return_formula', 'sort_formula', 'sort_direction')),
    ),
)
COMMAND = CommandDefinition('WithVariable', parse_with_variable, WITH_VARIABLE)
