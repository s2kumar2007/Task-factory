# Add Value::take method

Add a method `Value Value::take(const String& key, const Value& defaultValue = Value())` to `Json::Value` to extract and remove a member from an object.

## Background

Currently, to remove a member and get its value, one must either call `get()` then `removeMember()`, which involves two lookups, or use the `removeMember(key, &removed)` overload. The `take` method provides a more convenient and idiomatic API for this common operation.

## Requirements

1.  **Signature**: `Value take(const String& key, const Value& defaultValue = Value())`. Note that `String` is JsonCpp's alias for `std::string`.
2.  **Behavior**:
    *   If `this` is an object (`type() == objectValue`) and contains the specified `key`, remove the key-value pair from the object and return the removed value.
    *   If `this` is not an object, or if the `key` is not found in the object, return `defaultValue` and leave `this` unmodified.
3.  **Efficiency**: The implementation should avoid redundant lookups by leveraging existing removal logic.
4.  **Type Safety**: The method is a non-const member of `Json::Value`.

## Examples

```cpp
Json::Value root;
root["key"] = "value";

// Extracting an existing key
Json::Value taken = root.take("key");
// taken is "value", root is now {}

// Extracting a non-existent key
Json::Value missing = root.take("missing", "default");
// missing is "default", root remains {}
```

## Edge Cases and Errors

*   If called on a `nullValue`, `arrayValue`, or any other non-object type, it must return `defaultValue`.
*   If the key exists but its value is `null`, it should still remove the key and return a `null` Value.
*   The `defaultValue` is returned by value.
