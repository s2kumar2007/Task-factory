# Add abortEarly option to parse configurations

## Background
Zod v4 validates objects and arrays by checking all properties or elements and aggregating all validation issues. In performance-sensitive or user-facing contexts, it is often desirable to abort validation immediately upon encountering the first validation issue.

## Requirements
1. Support an `abortEarly?: boolean` flag in `ParseContext` options passed to validation methods (`parse`, `safeParse`, `parseAsync`, `safeParseAsync`, etc.).
2. When `abortEarly` is enabled (`true`), object validation must short-circuit and stop validating subsequent properties as soon as a validation issue is encountered and recorded in payload issues.
3. When `abortEarly` is enabled (`true`), array validation must short-circuit and stop validating subsequent elements as soon as a validation issue is encountered and recorded in payload issues.
4. When `abortEarly` is not set or false, validation continues across all properties and elements as usual.

## API
- `ParseContext`: includes `abortEarly?: boolean`
- Passed via context options parameter to `parse(schema, value, ctx)`, `safeParse(schema, value, ctx)`, etc.

## Examples
```ts
const schema = z.object({
  a: z.string(),
  b: z.string(),
});

const result = schema.safeParse({ a: 123, b: 456 }, { abortEarly: true });
// result.success is false, and error.issues contains only 1 issue for key 'a'
```

## Edge cases and errors
- Non-object and non-array inputs or other schema types naturally return their single error issue immediately.
- Async validation and JIT-compiled object paths respect or gracefully fall back when `abortEarly` is specified.
