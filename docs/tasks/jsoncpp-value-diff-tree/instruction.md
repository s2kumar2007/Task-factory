# Add Value::diff method to generate structural differences

## Background
Json::Value needs a method to compute structural differences between two JSON values, supporting comparison and diff generation for objects, primitives, and other types.

## Requirements
1. Add `Value Value::diff(const Value& other) const` method to `Json::Value`.
2. If `*this == other`, `diff` returns `Value::null` (or `Value::nullSingleton()`).
3. If both `*this` and `other` are objects (`objectValue`), `diff` returns an object containing only differing fields:
   - Keys present in `other` but missing in `this` take `other[key]`.
   - Keys present in `this` but absent in `other` take `Value::null`.
   - Keys present in both take `this[key].diff(other[key])` (omitted entirely if that diff is `Value::null`).
4. For non-equal primitives or non-object types (e.g. arrays, strings, numbers, booleans, nulls when not equal), `diff` returns `other`.

## API
- `Value Json::Value::diff(const Value& other) const`

## Examples
- `Value(123).diff(Value(123))` returns `Value::null`.
- `Value(123).diff(Value(456))` returns `Value(456)`.

## Edge cases and errors
- Empty objects compared against each other return `Value::null`.
- Nested objects correctly compute recursive diffs and omit unchanged fields.
