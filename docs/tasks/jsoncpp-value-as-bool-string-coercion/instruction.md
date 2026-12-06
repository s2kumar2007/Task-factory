# Strict String Coercion for Value::asBool

## Background
In JSONCpp, converting a `Json::Value` to a boolean via `asBool()` historically treated any arbitrary non-empty string as `true`. This task updates `Value::asBool()` when operating on string values to enforce strict, standardized boolean representations.

## Requirements
1. When `Value::asBool()` is invoked on a value of type `stringValue`, the string content is converted to lowercase for comparison.
2. The method returns `true` for lowercased strings equal to: `"true"`, `"1"`, `"yes"`, `"on"`.
3. The method returns `false` for lowercased strings equal to: `"false"`, `"0"`, `"no"`, `"off"`, or `""` (empty string).
4. For any other string value (e.g., `"hello"`, `"2"`, `"maybe"`), `asBool()` throws a `Json::LogicError` with the message `"Cannot convert string to bool"`.
5. Conversion behavior for all other value types (booleans, nulls, integers, reals) remains unchanged.

## API
- `bool Json::Value::asBool() const`
- `Json::LogicError`

## Examples
```cpp
Json::Value vTrue("Yes");
bool b1 = vTrue.asBool(); // returns true

Json::Value vFalse("0");
bool b2 = vFalse.asBool(); // returns false

Json::Value vInvalid("hello");
// vInvalid.asBool(); throws Json::LogicError("Cannot convert string to bool")
```

## Edge cases and errors
- Case insensitivity: strings such as `"TrUe"`, `"OFF"`, or `"YeS"` are properly recognized.
- Empty string `""` evaluates to `false` without throwing.
- Unrecognized strings throw `Json::LogicError` with message `"Cannot convert string to bool"`.
