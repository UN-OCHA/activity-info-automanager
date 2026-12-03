"""Generate authored commands from saved form schemas; never perform writes."""

from copy import deepcopy
from dataclasses import dataclass

from .command_parser import parse_command_text
from .commands.add_field import AddFieldCommand, literal_syntax
from .commands.add_form import AddFormCommand
from .commands.delete_field import DeleteFieldCommand
from .commands.modify_field import (
    DIRECT_PROPERTIES, TYPE_PROPERTIES, EDIT_ARGUMENTS, normalize_blank_edit, schema_variant,
)
from .commands.modify_field_parameters import MODIFY_FIELD_PARAMETERS
from .commands.modify_form import ModifyFormCommand
from .commands.move_field import MoveFieldCommand
from .field_parameters import has_file_capture, parameter_applies
from .schema_change import (
    BLANK_FIELD_PROPERTIES, BLANK_TYPE_PROPERTIES, formulas_match,
    normalize_blank_text, normalize_default, normalize_field_flag, normalize_lookup_configs,
    normalize_translation_config,
)
from .schema_names import FORMULA_KEYS, readable_schema, reference_default_target


VISIBILITY_PROPERTIES = {'hide_from_entry': 'dataEntryVisible', 'hide_in_table': 'tableVisible'}


@dataclass(frozen=True)
class ComparisonOptions:
    create_new: bool = False
    delete_unmatched: bool = True
    preserve_order: bool = False
    overwrite_missing: bool = True
    use_add_modify: bool = False


def comparison_fields(schema):
    return [field for field in (schema or {}).get('elements', [])
            if isinstance(field, dict) and field.get('type', '').casefold() != 'subform']


def field_selector(field):
    return field.get('code') or field.get('label') or ''


def field_caption(field):
    code, label = field.get('code'), field.get('label')
    return f'{code} ({label})' if code and label else code or label or '(Unnamed field)'


def reference_ids(field):
    params = field.get('typeParameters') or {}
    return tuple(entry.get('formId') for entry in params.get('range') or []) or (
        (params['formId'],) if params.get('formId') else ())


def compatible(model_field, initial_field, model, initial, related):
    if (model_field.get('type', '').casefold(), schema_variant(model_field)) != (
            initial_field.get('type', '').casefold(), schema_variant(initial_field)):
        return False
    left, right = reference_ids(model_field), reference_ids(initial_field)
    if len(left) != len(right):
        return False
    for model_id, initial_id in zip(left, right):
        m, f = related.get(model_id, {}), related.get(initial_id, {})
        model_local = m.get('databaseId') == model.get('databaseId') if m else False
        initial_local = f.get('databaseId') == initial.get('databaseId') if f else False
        if model_local and initial_local:
            if not m.get('label') or m.get('label') != f.get('label'):
                return False
        elif model_local != initial_local or model_id != initial_id:
            return False
    return True


def mapping_choices(model, initial, related):
    """Return compatible initial-field indexes and case-insensitive code defaults."""
    related = {**related, model.get('id'): model, initial.get('id'): initial}
    choices, mapping, used = [], [], set()
    source = comparison_fields(initial)
    for field in comparison_fields(model):
        candidates = [i for i, other in enumerate(source)
                      if compatible(field, other, model, initial, related)]
        choices.append(candidates)
        code = field.get('code')
        match = next((i for i in candidates if i not in used and code and
                      str(source[i].get('code') or '').casefold() == code.casefold()), None)
        mapping.append(match)
        if match is not None:
            used.add(match)
    return choices, mapping


def field_properties(field):
    """Project wire properties into the existing Add/ModifyField parameter vocabulary."""
    params = field.get('typeParameters') or {}
    values = {key: deepcopy(field[wire]) for key, wire in DIRECT_PROPERTIES.items()
              if key != 'new_code' and field.get(wire) is not None}
    values.update({key: deepcopy(params[wire]) for key, wire in TYPE_PROPERTIES.items()
                   if params.get(wire) is not None})
    for key, wire in VISIBILITY_PROPERTIES.items():
        if field.get(wire) is not None:
            values[key] = not field[wire]
    if field.get('metadata') is not None:
        values['metadata'] = field['metadata']
    if field.get('type', '').casefold() == 'enumerated':
        options = {}
        for key in ('cardinality', 'presentation'):
            if params.get(key) is not None:
                options[key] = params[key]
        if params.get('values') is not None:
            options['values'] = [{'label': row['label']} for row in params['values']]
        values['option_list'] = options
    if params.get('lookupConfigs') is not None:
        values['lookup_fields'] = [{'label': row['lookupLabel'], 'formula': row['formula']}
                                  for row in params['lookupConfigs']]
    config = normalize_translation_config(params.get('translationConfig'))
    if config is not None:
        values['translation'] = True
        values['translation_field'] = config['fieldId']
        values['translation_language'] = ', '.join(config['languages'])
    references = reference_ids(field)
    if references:
        values['referenced_form'] = references[0]
    if field.get('type', '').casefold() == 'reversereference' and params.get('fieldId') is not None:
        values['reverse_reference_field'] = params['fieldId']
    return values


def modify_syntax(field, changes):
    arguments = {'fieldCode': field_selector(field), 'fieldType': field['type']}
    variant = schema_variant(field)
    if variant is not None:
        arguments['fieldVariant'] = variant
    arguments.update({EDIT_ARGUMENTS[key]: value for key, value in changes.items()})
    return 'ModifyField(' + ', '.join(f'{key}={literal_syntax(value)}' for key, value in arguments.items()) + ')'


def reference_defaults_match(model, initial, value, old_value, labels):
    if isinstance(value, list) != isinstance(old_value, list):
        return False
    values = value if isinstance(value, list) else [value]
    old_values = old_value if isinstance(old_value, list) else [old_value]
    if len(values) != len(old_values):
        return False
    for left, right in zip(values, old_values):
        if left == right and isinstance(left, bool) == isinstance(right, bool):
            continue
        model_target = reference_default_target(model, left)
        initial_target = reference_default_target(initial, right)
        if model_target is None or initial_target is None:
            return False
        if model_target == initial_target or (
            len(reference_ids(model)) == len(reference_ids(initial)) == 1
            and model_target[1] == initial_target[1]
        ):
            continue
        model_label, initial_label = labels.get(model_target), labels.get(initial_target)
        if not model_label or model_label != initial_label or model_label in (model_target[1], initial_target[1]):
            return False
    return True


def generate_commands(model, initial=None, *, mapping=None, options=ComparisonOptions(),
                      related=None, database_names=None, folder='/', record_labels=None):
    """Build and parse the complete replacement before returning any commands."""
    initial = None if options.create_new else initial
    related = {**(related or {}), model.get('id'): model}
    if initial:
        related[initial.get('id')] = initial
    if initial and model.get('id') == initial.get('id'):
        raise ValueError('Choose a model different from the initial form.')
    model_fields, initial_fields = comparison_fields(model), comparison_fields(initial)
    if initial:
        choices, defaults = mapping_choices(model, initial, related)
        mapping = defaults if mapping is None else list(mapping)
        if len(mapping) != len(model_fields):
            raise ValueError('Every model field needs a mapping selection.')
        selected = [i for i in mapping if i is not None]
        if len(set(selected)) != len(selected) or any(i is not None and i not in choices[n]
                                                    for n, i in enumerate(mapping)):
            raise ValueError('Field mappings must be compatible and one-to-one.')
    else:
        mapping = [None] * len(model_fields)
    readable = readable_schema(model, related, database_names, record_labels=record_labels)
    # readable_schema converts range references; formId references need the same qualification.
    for field in readable.get('elements', []):
        params = field.get('typeParameters') or {}
        target = related.get(params.get('formId'))
        if target and target.get('label'):
            db = target.get('databaseId')
            params['formId'] = (f'{(database_names or {}).get(db, db)}/' if db != model.get('databaseId') else '') + target['label']
    readable_fields = comparison_fields(readable)
    readable_initial_fields = comparison_fields(
        readable_schema(initial, related, database_names, record_labels=record_labels) if initial else None)
    syntax = []
    if initial is None:
        syntax.append(AddFormCommand(model['label'], folder).to_syntax())
    used = {i for i in mapping if i is not None}
    # Order only the fields managed by this comparison, excluding pending deletions.
    projected_order = [i for i in range(len(initial_fields)) if i in used or not options.delete_unmatched]
    unmatched_codes = {str(field.get('code')).casefold() for field, match in zip(model_fields, mapping)
                       if match is None and field.get('code')}
    renamed = {}
    for i, field in enumerate(initial_fields):
        if i not in used and field.get('code') and field['code'].casefold() in unmatched_codes:
            renamed[i] = field['code'] + '_OLD'
            syntax.append(modify_syntax(field, {'new_code': renamed[i]}))
    previous = None
    for position_index, (field, readable_field, match) in enumerate(zip(model_fields, readable_fields, mapping)):
        properties = field_properties(readable_field)
        kind, variant = field['type'], schema_variant(field)
        if kind == 'attachment' and not properties.get('upload_type'):
            properties.pop('upload_type', None)
        reference_field = kind in ('reference', 'multiselectreference')
        if reference_field and 'default_value' in properties:
            properties['default_value'] = field['defaultValue']
        context = {'field_type': kind, 'field_variant': variant, 'required': True, 'translation': True}
        position = 'Beginning' if previous is None else 'After field'
        if match is None:
            if kind == 'attachment' and 'FILE' not in properties.get('upload_type', ['FILE']):
                properties.pop('allowed_file_types', None)
            properties = {key: value for key, value in properties.items() if parameter_applies(key, context)}
            syntax.append(AddFieldCommand(field_code=field.get('code'), field_type=kind,
                field_variant=variant, position=position, before_after_field=previous, **properties).to_syntax())
            if not options.preserve_order:
                # Negative indexes identify added fields without colliding with initial indexes.
                projected_order.insert(position_index, -position_index - 1)
        else:
            source = initial_fields[match]
            source_properties = field_properties(readable_initial_fields[match])
            if reference_field and 'default_value' in source_properties:
                source_properties['default_value'] = source['defaultValue']
            model_code = field.get('code') or ''
            changes = {'new_code': model_code} if (source.get('code') or '') != model_code else {}
            for definition in MODIFY_FIELD_PARAMETERS:
                key = definition.key
                if key not in EDIT_ARGUMENTS or key == 'new_code' or not definition.enabled:
                    continue
                condition = definition.visible_when
                if callable(condition) and not condition(context):
                    continue
                if key in ('translation', 'translation_field', 'translation_language') and 'translation' not in properties:
                    if key == 'translation' and options.overwrite_missing and 'translation' in source_properties:
                        changes[key] = False
                    continue
                if key == 'upload_type' and key not in properties:
                    continue
                if key == 'allowed_file_types':
                    source_params = source.get('typeParameters') or {}
                    source_has_file = has_file_capture(source_params)
                    target_has_file = ('FILE' in properties['upload_type']
                                       if 'upload_type' in properties else source_has_file)
                    if not target_has_file:
                        if 'fileTypes' in source_params and 'upload_type' not in changes:
                            changes[key] = ''
                        continue
                    if not source_has_file:
                        source_properties.pop(key, None)
                    elif source_params.get('fileTypes') is None and not properties.get(key):
                        changes[key] = ''
                        continue
                if key not in properties and not options.overwrite_missing:
                    continue
                value, old_value = properties.get(key), source_properties.get(key)
                if key == 'option_list':
                    value, old_value = (
                        {name: item for name, item in (options_value or {}).items() if name != 'cardinality'}
                        for options_value in (value, old_value)
                    )
                wire_name = TYPE_PROPERTIES.get(key) or DIRECT_PROPERTIES.get(key)
                blank_properties = BLANK_TYPE_PROPERTIES if key in TYPE_PROPERTIES else BLANK_FIELD_PROPERTIES
                if wire_name in blank_properties:
                    value = normalize_blank_text(value)
                    old_value = normalize_blank_text(old_value)
                elif key == 'default_value':
                    value, old_value = normalize_default(value), normalize_default(old_value)
                    if reference_field and reference_defaults_match(field, source, value, old_value, record_labels or {}):
                        continue
                elif key == 'lookup_fields':
                    value = normalize_lookup_configs(value)
                    old_value = normalize_lookup_configs(old_value)
                else:
                    value = normalize_blank_edit(definition, value)
                    old_value = normalize_blank_edit(definition, old_value)
                if wire_name in FORMULA_KEYS and formulas_match(value, old_value):
                    continue
                if key == 'lookup_fields' and isinstance(value, list) and isinstance(old_value, list):
                    if len(value) == len(old_value) and all(
                        row['label'] == old_row['label'] and formulas_match(row['formula'], old_row['formula'])
                        for row, old_row in zip(value, old_value)
                    ):
                        continue
                if key in VISIBILITY_PROPERTIES:
                    # The command's hide flags invert the schema's visibility flags.
                    wire_name = VISIBILITY_PROPERTIES[key]
                    compared_value = normalize_field_flag(None if value is None else not value, wire_name)
                    compared_old_value = normalize_field_flag(None if old_value is None else not old_value, wire_name)
                else:
                    compared_value = normalize_field_flag(value, wire_name, type_parameter=key in TYPE_PROPERTIES)
                    compared_old_value = normalize_field_flag(old_value, wire_name, type_parameter=key in TYPE_PROPERTIES)
                if (compared_value != compared_old_value
                        or isinstance(compared_value, bool) != isinstance(compared_old_value, bool)):
                    if key == 'manual_entry_allowed' and value is None:
                        value = True
                    changes[key] = '' if value is None else value
            if changes:
                syntax.append(modify_syntax(source, changes))
            if not options.preserve_order and projected_order[position_index] != match:
                projected_order.remove(match)
                projected_order.insert(position_index, match)
                syntax.append(MoveFieldCommand(field_selector(field), position, previous).to_syntax())
        previous = field_selector(field)
    if initial and options.delete_unmatched:
        for i, field in enumerate(initial_fields):
            if i not in used:
                syntax.append(DeleteFieldCommand(renamed.get(i, field_selector(field))).to_syntax())
    model_label_id = model.get('recordLabelFieldId')
    initial_label_id = (initial or {}).get('recordLabelFieldId')
    name_change = model['label'] if initial and initial['label'] != model['label'] else None
    record_label_change = None
    if model_label_id:
        for field, match in zip(model_fields, mapping):
            if field.get('id') == model_label_id:
                if match is None or initial_fields[match].get('id') != initial_label_id:
                    record_label_change = field_selector(field)
                break
    elif initial_label_id:
        record_label_change = ''
    if name_change is not None or record_label_change is not None:
        syntax.append(ModifyFormCommand(True, new_name=name_change,
                                        record_label_field_id=record_label_change).to_syntax())
    if options.use_add_modify:
        # Keep the generated add arguments, including their normalized values.
        replacements = {'AddForm': 'AddModifyForm', 'AddField': 'AddModifyField'}
        for index, command in enumerate(syntax):
            name, opening, arguments = command.partition('(')
            syntax[index] = replacements.get(name, name) + opening + arguments
    return parse_command_text('\n'.join(syntax))
