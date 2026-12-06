# Add compactError output formatting helper

## Background
Zod provides several error formatting utilities such as `flattenError`, `formatError`, and `treeifyError`. This task introduces a `compactError` helper function that converts a `ZodError` into a flat key-value record where keys are dot-separated path strings and values are error message strings (or custom mapped values).

## Requirements
1. Implement and export `compactError` in `packages/zod/src/v4/core/errors.ts` (re-exported via `zod/v4/core`).
2. `compactError` must accept a `ZodError` and an optional mapper function `(issue: $ZodIssue) => U` (defaulting to returning `issue.message`).
3. It must return a plain record (`Record<string, U>`) where each key is a dot-separated path string computed using `toDotPath` and each value is the mapped issue representation.
4. It must correctly traverse nested structures, unions (`invalid_union`), record/map keys (`invalid_key`), and collection elements (`invalid_element`).

## API
- `compactError(error)`
- `compactError(error, mapper)`

## Examples
```ts
const schema = z.object({
  profile: z.object({
    username: z.string(),
  }),
});
const result = schema.safeParse({ profile: { username: 123 } });
if (!result.success) {
  const errors = compactError(result.error);
  // { "profile.username": "Invalid input: expected string" }
}
```
