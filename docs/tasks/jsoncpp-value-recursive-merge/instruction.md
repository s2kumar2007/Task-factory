# Add Value::merge method for recursive object merging

## Background
`Json::Value` in JsonCpp represents JSON nodes (objects, arrays, primitives, null). Merging JSON structures is a common operation when combining configuration objects or applying updates to JSON documents.

## Requirements
1. Add a public member function `void merge(const Value& other)` to `Json::Value`.
2. If both `*this` and `other` are objects (`isObject() == true`):
   - Iterate over all member keys present in `other`.
   - If a key in `other` does not exist in `*this`, insert the key and value into `*this`.
   - If a key exists in both `*this` and `other`:
     - If both `(*this)[key]` and `other[key]` are objects, call `merge` recursively on the child object: `(*this)[key].merge(other[key])`.
     - If either `(*this)[key]` or `other[key]` is not an object (e.g., scalar, array, or null), overwrite `(*this)[key]` with `other[key]`.
3. If `*this` is not an object or `other` is not an object, perform assignment: `*this = other`.

## API
- `void Json::Value::merge(const Value& other);`

## Examples
```cpp
Json::Value base(Json::objectValue);
base["a"] = 1;
base["b"]["x"] = 10;

Json::Value patch(Json::objectValue);
patch["b"]["y"] = 20;
patch["c"] = 3;

base.merge(patch);
// base is now {"a": 1, "b": {"x": 10, "y": 20}, "c": 3}
```

## Edge Cases
- If `*this` is null, an array, or a primitive, `v.merge(other)` replaces `*this` with `other`.
- If `other` is null, an array, or a primitive, `v.merge(other)` replaces `*this` with `other`.
- Arrays are not objects (`isObject()` returns `false`), so an array value in `other` overwrites the corresponding key in `*this` even if `*this` holds an array under that key.
