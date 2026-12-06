# Automatic string trimming option

## Background
When validating user input strings, leading and trailing whitespace are frequently unwanted. While Zod provides a `.trim()` method on string schemas, developers often prefer passing configuration options directly when instantiating the schema (e.g., `z.string({ trim: true })`).

## Requirements
1. Add support for a `trim: true` property in string schema parameter objects (`$ZodStringParams`).
2. When `trim: true` is enabled, input strings must have their leading and trailing whitespace automatically stripped prior to validation and downstream checks (such as length or format checks).
3. Ensure compatibility with both standard string schemas (`z.string({ trim: true })`) and coerced string schemas (`z.coerce.string({ trim: true })`).

## API
- `z.string(params?: string | $ZodStringParams)`: Accepts `{ trim: true }` in `params` to automatically trim input strings.
- `z.coerce.string(params?: string | $ZodStringParams)`: Accepts `{ trim: true }` in `params` to coerce and trim inputs.

## Examples
```ts
import * as z from "zod/v4";

const schema = z.string({ trim: true });
schema.parse("  hello world  "); // returns "hello world"

const constrained = z.string({ trim: true }).min(5);
constrained.parse("  hello  "); // returns "hello"
```

## Edge cases and errors
- If trimming results in a string that violates subsequent length or format validation rules (e.g. minimum length requirements), validation must fail accordingly based on the trimmed value.
