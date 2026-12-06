# Add maxStringLength validation limit to CharReaderBuilder

## Background
JsonCpp provides customizable JSON parsing configuration through `CharReaderBuilder`. To enhance security and prevent excessive memory usage or denial-of-service vectors caused by unexpectedly large string tokens or object keys, parsing needs a configurable limit on string byte lengths.

## Requirements
1. Add an integer configuration setting named `"maxStringLength"` to `CharReaderBuilder`.
2. The default value for `"maxStringLength"` must be `0`, which represents unlimited string length.
3. During parsing, if any JSON string token (whether an object key or a string scalar value) has a byte length greater than `maxStringLength` (when `maxStringLength > 0`), parsing must immediately stop and register a parse error with the exact message: `"String length exceeds maximum allowed limit"`.
4. `CharReaderBuilder::validate()` must recognize `"maxStringLength"` as a valid configuration setting.
5. `CharReaderBuilder::setDefaults()`, `strictMode()`, and `ecma404Mode()` should initialize `"maxStringLength"` appropriately (defaulting to `0`).

## API
- `builder["maxStringLength"] = integer_value;`
- Error message generated upon violation: `"String length exceeds maximum allowed limit"`

## Examples
```cpp
Json::CharReaderBuilder builder;
builder["maxStringLength"] = 10;
// Strings or keys with length > 10 will cause parse() to return false with the specified error.
```

## Edge Cases and errors
- When `maxStringLength` is `0`, strings of arbitrary length are permitted.
- Both object keys and string scalar values are subject to this limit.
- The length checked is the byte length of the decoded string value.
